"""Chat data layer — persisted chat history, system prompt, and the ClaudeChat
SDK adapter (claude-agent-sdk) used by the Chat drawer pane (app/chat.py).

ClaudeChat is a sync adapter with non-blocking streaming: a background daemon
thread owns an asyncio event loop and a persistent ClaudeSDKClient.
"""

import asyncio
import json
import queue
import threading
from pathlib import Path

from claude_agent_sdk import (
    AssistantMessage,
    ClaudeAgentOptions,
    ClaudeSDKClient,
    ResultMessage,
    SystemMessage,
    TextBlock,
    ThinkingBlock,
    ToolUseBlock,
)
from claude_agent_sdk.types import StreamEvent

from app.data._cache import _cache_clear_all, _mfile_cache
from app.shared import (
    AGENT_DIR,
    CHAT_HISTORY_PATH,
    PORTAL_CONFIG_PATH,
    _write_json_atomic,
)

SYSTEM_MD = Path(f"{AGENT_DIR}/system.md")
CONSTITUTION_MD = Path(f"{AGENT_DIR}/constitution.md")
PORTAL_CONFIG = Path(PORTAL_CONFIG_PATH)


def build_system_prompt(chat_history: list[dict] | None = None) -> str:
    """Build system prompt from system.md + constitution.md + public URL + optional chat history."""
    parts: list[str] = []
    if SYSTEM_MD.exists():
        parts.append(SYSTEM_MD.read_text())
    if CONSTITUTION_MD.exists():
        parts.append("## Immutable Rules (Constitution)\n")
        parts.append(CONSTITUTION_MD.read_text())
    # Inject public hostname if configured
    if PORTAL_CONFIG.exists():
        try:
            cfg = json.loads(PORTAL_CONFIG.read_text())
            public_url = cfg.get("public_url", "")
            if public_url:
                parts.append("\n## Public URL\n")
                parts.append(f"This agent is accessible at: {public_url}\n")
                parts.append(
                    "When sharing links with the user (portal, file explorer, workspace files, "
                    "generated reports), use this public URL as the base instead of localhost:8080. "
                    "For example:\n"
                    f"- Portal: {public_url}/app/\n"
                    f"- File Explorer: {public_url}/_/\n"
                    f"- Workspace files: ${public_url}/_/agent/workspace/path/to/<filename>\n"
                )
                parts.append(
                    "Note: For internal operations (curl, health checks, Caddy admin API), "
                    "continue using localhost."
                )
        except (json.JSONDecodeError, OSError):
            pass
    if chat_history:
        parts.append("\n## Previous Chat History\n")
        parts.append(
            "Below is the conversation history from the previous session. Use it for context.\n"
        )
        # Cap injected history to avoid exceeding context window limits
        max_chars = 8000
        recent = chat_history[-20:]
        total = 0
        trimmed: list[dict] = []
        for msg in reversed(recent):
            entry_len = len(msg.get("content", "")) + len(msg.get("role", "")) + 10
            if total + entry_len > max_chars:
                break
            trimmed.append(msg)
            total += entry_len
        trimmed.reverse()
        for msg in trimmed:
            role = msg.get("role", "unknown")
            content = msg.get("content", "")
            parts.append(f"**{role}**: {content}\n")
    return "\n".join(parts)


# ── Chat history helpers ───────────────────────────────────────
MAX_CHAT_HISTORY = 200  # cap persisted messages


@_mfile_cache(lambda: CHAT_HISTORY_PATH, list)
def _load_chat_history_cached(data):
    """chat_history.json — mtime-cached (shared object: never mutate)."""
    return data if isinstance(data, list) else []


def load_chat_history() -> list:
    """Load chat history from disk (a fresh copy, safe to mutate)."""
    return list(_load_chat_history_cached() or [])


def save_chat_history(messages: list) -> None:
    """Persist chat messages to disk (capped at MAX_CHAT_HISTORY)."""
    _write_json_atomic(CHAT_HISTORY_PATH, messages[-MAX_CHAT_HISTORY:], indent=2)
    _cache_clear_all()


def append_chat_message(role: str, content: str) -> list:
    """Append one message to the persisted history and return the new list."""
    msgs = load_chat_history()
    msgs.append({"role": role, "content": content})
    save_chat_history(msgs)
    return msgs


class ClaudeChat:
    """Sync adapter for claude-agent-sdk.

    A background daemon thread runs an asyncio event loop with a persistent
    ClaudeSDKClient.  Public API:

    - send(prompt)   — blocking, returns full response text (for programmatic use)
    - submit(prompt) — non-blocking, starts background streaming
    - poll()         — non-blocking, drains available typed events from the queue
    - is_streaming() — True while a submit() is in progress
    - is_alive()     — True if the background thread is running
    - close()        — disconnect and stop
    """

    def __init__(
        self,
        resume_session_id: str | None = None,
        chat_history: list[dict] | None = None,
    ) -> None:
        self._loop: asyncio.AbstractEventLoop | None = None
        self._sdk: ClaudeSDKClient | None = None
        self._ready = threading.Event()
        self._error: Exception | None = None
        self._lock = threading.Lock()
        self._closed = False
        self._resume_session_id = resume_session_id
        self._chat_history = chat_history or []
        self._session_id: str | None = None

        # Streaming state (for submit/poll pattern)
        self._chunk_q: queue.Queue | None = None
        self._done_event: threading.Event | None = None
        self._stream_future: asyncio.Future | None = None

        self._thread = threading.Thread(target=self._run_loop, daemon=True)
        self._thread.start()

        # Block until SDK is connected (or failed)
        if not self._ready.wait(timeout=30):
            raise TimeoutError("Claude SDK client did not connect within 30s")
        if self._error is not None:
            raise self._error

    # ── background thread ─────────────────────────────────────

    def _run_loop(self) -> None:
        """Entry point for the daemon thread — owns the asyncio event loop."""
        self._loop = asyncio.new_event_loop()
        asyncio.set_event_loop(self._loop)
        try:
            self._loop.run_until_complete(self._connect())
            self._loop.run_forever()
        except Exception as exc:
            self._error = exc
            self._ready.set()  # unblock __init__ on failure
        finally:
            try:
                self._loop.run_until_complete(self._loop.shutdown_asyncgens())
            except Exception:
                pass
            self._loop.close()

    async def _connect(self) -> None:
        """Create and connect the SDK client."""
        options = ClaudeAgentOptions(
            system_prompt=build_system_prompt(self._chat_history),
            permission_mode="bypassPermissions",
            include_partial_messages=True,
            cwd=AGENT_DIR,
            setting_sources=["user", "project"],  # Load Skills from filesystem
            allowed_tools=[
                "Skill",
                "Bash",
                "Glob",
                "Grep",
                "Read",
                "Edit",
                "Write",
                "TodoWrite",
                "WebFetch",
                "WebSearch",
                "BashOutput",
                "KillShell",
                "ListMcpResourcesTool",
                "ReadMcpResourceTool",
            ],  # Enable Skill tool
            disallowed_tools=["AskUserQuestion"],
            resume=self._resume_session_id,
        )
        self._sdk = ClaudeSDKClient(options)
        await self._sdk.connect()
        self._ready.set()

    # ── async helpers (run on background loop) ────────────────

    async def _async_send(self, prompt: str) -> str:
        """Send prompt, collect and return full response text."""
        await self._sdk.query(prompt)
        parts: list[str] = []
        async for msg in self._sdk.receive_response():
            if isinstance(msg, StreamEvent):
                continue  # skip deltas — we want the final AssistantMessage
            if isinstance(msg, AssistantMessage):
                for block in msg.content:
                    if isinstance(block, TextBlock):
                        parts.append(block.text)
            elif isinstance(msg, ResultMessage):
                sid = getattr(msg, "session_id", None)
                if sid:
                    with self._lock:
                        self._session_id = sid
                break
        return "\n".join(parts)

    async def _async_stream(
        self, prompt: str, chunk_q: queue.Queue, done_event: threading.Event
    ) -> None:
        """Send prompt, push typed event dicts to *chunk_q*, set done_event when complete."""
        try:
            await self._sdk.query(prompt)
            streamed_any = False
            async for msg in self._sdk.receive_response():
                if isinstance(msg, StreamEvent):
                    event = msg.event
                    sid = getattr(msg, "session_id", None)
                    if sid:
                        with self._lock:
                            self._session_id = sid
                    if event.get("type") == "content_block_delta":
                        text = (event.get("delta") or {}).get("text", "")
                        if text:
                            streamed_any = True
                            chunk_q.put({"type": "text", "text": text})
                elif isinstance(msg, AssistantMessage):
                    for block in msg.content:
                        if isinstance(block, TextBlock) and block.text:
                            if not streamed_any:
                                chunk_q.put({"type": "text", "text": block.text})
                        elif isinstance(block, ToolUseBlock):
                            chunk_q.put(
                                {
                                    "type": "tool_use",
                                    "name": block.name,
                                    "tool_id": block.id,
                                    "input": block.input,
                                }
                            )
                        elif isinstance(block, ThinkingBlock):
                            chunk_q.put({"type": "thinking", "text": block.thinking})
                    streamed_any = False  # reset for next AssistantMessage round
                elif isinstance(msg, SystemMessage):
                    chunk_q.put(
                        {"type": "system", "subtype": msg.subtype, "data": msg.data}
                    )
                elif isinstance(msg, ResultMessage):
                    sid = getattr(msg, "session_id", None)
                    if sid:
                        with self._lock:
                            self._session_id = sid
                    chunk_q.put(
                        {
                            "type": "result",
                            "cost": msg.total_cost_usd,
                            "duration_ms": msg.duration_ms,
                            "is_error": msg.is_error,
                            "num_turns": msg.num_turns,
                            "session_id": self._session_id,
                        }
                    )
                    break
        except Exception as exc:
            chunk_q.put({"type": "error", "error": str(exc)})
        finally:
            done_event.set()

    # ── public API ────────────────────────────────────────────

    def send(self, prompt: str, timeout: float = 300) -> str:
        """Blocking send. Returns full response text."""
        with self._lock:
            future = asyncio.run_coroutine_threadsafe(
                self._async_send(prompt),
                self._loop,
            )
        return future.result(timeout=timeout)

    def submit(self, prompt: str) -> None:
        """Non-blocking: start processing prompt in background.

        Call poll() afterwards to drain results and is_streaming() to check
        whether the stream has finished.
        """
        with self._lock:
            if self._closed:
                raise RuntimeError("ClaudeChat session is closed")
            # Cancel any existing in-flight stream
            if self._stream_future is not None and not self._stream_future.done():
                self._stream_future.cancel()

            self._chunk_q = queue.Queue()
            self._done_event = threading.Event()
            self._stream_future = asyncio.run_coroutine_threadsafe(
                self._async_stream(prompt, self._chunk_q, self._done_event),
                self._loop,
            )

    def poll(self) -> list[dict]:
        """Non-blocking: drain all available events from the queue right now.

        Returns a list of typed event dicts (may be empty if nothing new).
        Event types: "text", "tool_use", "thinking", "system", "result", "error".
        """
        if self._chunk_q is None:
            return []
        events = []
        while True:
            try:
                events.append(self._chunk_q.get_nowait())
            except queue.Empty:
                break
        return events

    def is_streaming(self) -> bool:
        """True if a submit() stream is in progress (not yet finished)."""
        if self._done_event is None:
            return False
        return not self._done_event.is_set()

    def is_alive(self) -> bool:
        """Return True if the background thread is still running."""
        return self._thread.is_alive()

    @property
    def is_closed(self) -> bool:
        """Return True if close() has been called."""
        return self._closed

    @property
    def session_id(self) -> str | None:
        """Return the current SDK session ID (captured from responses)."""
        with self._lock:
            return self._session_id

    def close(self) -> None:
        """Disconnect the SDK client and stop the background loop."""
        with self._lock:
            if self._closed:
                return
            self._closed = True
        # Cancel any in-flight stream
        if self._stream_future is not None and not self._stream_future.done():
            self._stream_future.cancel()
        if self._loop is not None and self._loop.is_running():

            async def _shutdown():
                if self._sdk is not None:
                    await self._sdk.disconnect()
                self._loop.stop()

            fut = asyncio.run_coroutine_threadsafe(_shutdown(), self._loop)
            try:
                fut.result(timeout=10)
            except Exception:
                pass
        self._thread.join(timeout=10)
