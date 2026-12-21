"""Chat turn state machine, driven by a fake Claude client (no real SDK session)."""

import re
import time

import pytest
from fasthtml.common import FastHTML, to_xml
from starlette.testclient import TestClient

import app.chat as chat
import app.data.chat_data as chat_data


class FakeChat:
    """Stand-in for ClaudeChat: events are queued by the test and drained by poll()."""

    built = 0
    fail_build = False

    def __init__(self, resume_session_id=None, chat_history=None):
        if FakeChat.fail_build:
            raise RuntimeError("connect failed (fake)")
        FakeChat.built += 1
        self.resume = resume_session_id
        self.queue: list[dict] = []
        self.streaming = False
        self.closed = False
        self.dead = False
        self.session_id = None

    def submit(self, prompt):
        self.streaming = True
        self.prompt = prompt

    def poll(self):
        events, self.queue = self.queue, []
        return events

    def is_streaming(self):
        return self.streaming

    def is_alive(self):
        return not self.dead

    @property
    def is_closed(self):
        return self.closed

    def close(self):
        self.closed = True


@pytest.fixture
def fake_chat(monkeypatch):
    monkeypatch.setattr(chat, "ClaudeChat", FakeChat)
    FakeChat.built = 0
    FakeChat.fail_build = False
    chat_data.save_chat_history([])
    chat_data.save_chat_session_id(None)
    chat._CHAT = None
    chat._SESSION_ID = None
    chat._CONNECT_ERROR = None
    chat._turn_reset()
    yield
    chat.shutdown()
    chat._CHAT = None
    chat._CONNECT_ERROR = None


@pytest.fixture
def routes(fake_chat):
    app = FastHTML(secret_key="test-secret")  # no .sesskey file in the repo
    chat.register(app.route)
    return TestClient(app)


def _clear_button(html: str) -> str:
    return re.search(r'<button[^>]*hx-post="chat/clear"[^>]*>', html).group(0)


def _history():
    return [m["content"] for m in chat_data.load_chat_history()]


def test_clear_is_refused_while_streaming(routes):
    assert chat._submit("prompt A") is None
    chat._CHAT.queue.append({"type": "text", "text": "partial A"})
    chat._tick()

    assert "disabled" in _clear_button(to_xml(chat.render(None, {})))
    r = routes.post("/chat/clear")
    assert "still streaming" in r.text
    assert _history() == ["prompt A"]
    assert chat._TURN["streaming"]


def test_finished_turn_is_saved_and_clear_works(routes):
    assert chat._submit("prompt A") is None
    c = chat._CHAT
    c.queue.append({"type": "text", "text": "answer A"})
    c.streaming = False
    c.session_id = "sid-1"
    r = routes.get("/chat/stream")

    assert _history() == ["prompt A", "answer A"]
    assert chat_data.load_chat_session_id() == "sid-1"
    assert "disabled" not in _clear_button(r.text)
    routes.post("/chat/clear")
    assert _history() == []


def test_stream_error_drops_client_and_next_prompt_reconnects(routes):
    assert chat._submit("A") is None
    c = chat._CHAT
    c.session_id = "sid-1"
    c.queue.append({"type": "error", "error": "CLI died"})
    c.streaming = False
    chat._tick()

    assert chat._CHAT is None
    time.sleep(0.2)  # client is closed on a background thread
    assert c.closed
    built = FakeChat.built
    assert chat._submit("B") is None
    assert FakeChat.built == built + 1
    assert chat._CHAT.resume == "sid-1"


def test_dead_subprocess_drops_client(routes):
    assert chat._submit("A") is None
    chat._CHAT.dead = True
    chat._tick()
    assert chat._CHAT is None
    assert not chat._TURN["streaming"]


def test_failed_reconnect_shows_retry(routes):
    FakeChat.fail_build = True
    assert chat._submit("A")  # returns an error message
    html = to_xml(chat.render(None, {}))
    assert "Retry connection" in html
    FakeChat.fail_build = False
    routes.post("/chat/retry")
    routes.get("/chat/connect")
    assert chat._CHAT is not None


def test_shutdown_mid_stream_keeps_partial_reply_and_session(fake_chat):
    assert chat._submit("E") is None
    c = chat._CHAT
    c.queue.append({"type": "text", "text": "half of E"})
    chat._tick()
    c.queue.append({"type": "text", "text": " more"})
    c.session_id = "sid-9"

    chat.shutdown()

    assert _history()[-1] == "half of E more\n\n" + chat.INTERRUPTED_NOTE
    assert chat_data.load_chat_session_id() == "sid-9"
    assert c.closed and chat._CHAT is None and not chat._TURN["streaming"]
    chat.shutdown()  # idempotent
    chat.shutdown()


def test_chat_content_is_escaped(fake_chat):
    chat_data.save_chat_history(
        [{"role": "user", "content": "<script>alert(1)</script>"}]
    )
    assert "<script>alert(1)" not in to_xml(chat.render(None, {}))
