"""UI kit: markdown is HTML-safe by default; section guard logs crashes."""

import json

from fasthtml.common import to_xml

from app import ui


def test_markdown_escapes_raw_html():
    out = ui.md_html('<script>alert(1)</script> <img src=x onerror="x()"> **bold**')
    assert "<script>" not in out
    assert "<img" not in out
    assert "<strong>bold</strong>" in out


def test_inline_markdown_escapes_raw_html():
    out = ui.md_inline_html("<b onclick=x()>hi</b>")
    assert "<b " not in out and "&lt;b" in out


def test_color_markup_still_renders():
    out = ui.md_html(":green[ok] and :red[**bad**]")
    assert "<span" in out and "ok" in out
    assert "<strong>bad</strong>" in out
    assert ":green[" not in out


def test_color_markup_cannot_inject_attributes():
    out = ui.md_html(':red[x" onmouseover="alert(1)]')
    assert 'onmouseover="alert' not in out


def test_guard_passes_through_on_success():
    assert ui.guard("Tab", "Section", lambda: "fine") == "fine"


def test_guard_logs_crash_and_renders_error_box(server_errors):
    def boom():
        raise RuntimeError("kaboom")

    html = to_xml(ui.guard("Tab", "Section", boom))
    assert '<div class="tab-error"' in html
    assert "kaboom" in html
    errors = json.loads(server_errors.read_text())
    assert len(errors) == 1
    assert errors[0]["tab"] == "Tab / Section"
    assert "kaboom" in errors[0]["error"]
    assert "Traceback" in errors[0]["traceback"]
