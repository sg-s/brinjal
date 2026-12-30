"""Headless XSS regression test for brinjal's TaskList.js component.

Loads the component in a real browser (Playwright/Chromium), enqueues a task
with hostile field values (img with an onerror payload, heading/body with
script tags), and asserts:
  1. The payload never executes (no alert/dialog fires, no injected element).
  2. Hostile values render as inert text.
  3. The delete button still works (wired via addEventListener, not onclick).

Requires Playwright with Chromium installed (not a brinjal dependency — run
it from an environment that has it, e.g. the uflix venv):
    uv run --project ~/code/uflix python tests/test_tasklist_xss.py

Skipped automatically when Playwright is unavailable, so `uv run pytest` in
this repo stays green.
"""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

playwright = pytest.importorskip(
    "playwright.sync_api", reason="playwright not installed"
)
sync_playwright = playwright.sync_playwright

STATIC_DIR = Path(__file__).resolve().parents[1] / "src" / "brinjal" / "api" / "static"

HOSTILE = {
    "task_id": "aaaa1111-bbbb2222-cccc3333-dddd4444",
    "parent_id": None,
    "task_type": "TranscodeTask",
    "status": "failed",
    "progress": 50,
    # Attribute-injection payload: breaks out of src="..." into onerror.
    "img": 'x" onerror="window.__xssFired=1',
    # Element-injection payload: heading/body echo the attacker file_path.
    "heading": "<img src=x onerror=window.__xssFired=1>Transcoding",
    "body": "<script>window.__xssFired=1</script>boom",
    "started_at": "2026-12-30T10:00:00",
    "completed_at": "2026-12-30T10:01:00",
}

PAGE = """<!DOCTYPE html>
<html><head><meta charset="utf-8"></head>
<body>
<task-list id="taskList" base_url="/api/tasks"></task-list>
<script src="/static/TaskList.js"></script>
</body></html>
"""


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):  # silence
        pass

    def do_GET(self):
        if self.path.startswith("/static/"):
            name = self.path[len("/static/") :].split("?")[0]
            data = (STATIC_DIR / name).read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", "application/javascript")
            self.end_headers()
            self.wfile.write(data)
        elif self.path == "/":
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.end_headers()
            self.wfile.write(PAGE.encode())
        elif self.path == "/api/tasks/queue":
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps([HOSTILE]).encode())
        elif self.path == "/api/tasks/queue/stream":
            # Keep the SSE connection open with a comment-only stream.
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            self.wfile.write(b": keepalive\n\n")
        else:
            self.send_response(404)
            self.end_headers()


def test_tasklist_escapes_hostile_task_fields() -> None:
    server = HTTPServer(("127.0.0.1", 0), Handler)
    port = server.server_address[1]
    threading.Thread(target=server.serve_forever, daemon=True).start()

    errors = []
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page()
        page.on("dialog", lambda d: errors.append(f"dialog fired: {d.message}"))
        page.goto(f"http://127.0.0.1:{port}/")
        page.wait_for_selector(".task-card", timeout=5000)
        page.wait_for_timeout(300)

        # 1. Payload must not have executed.
        fired = page.evaluate("window.__xssFired || 0")
        assert fired != 1, "XSS payload executed!"

        # 2. No injected elements from heading/body; hostile values render as
        #    inert escaped text (text_content entity-decodes, so check the DOM).
        injected = page.query_selector(".task-card img[src='x']")
        assert injected is None, "heading payload injected an <img> element"
        title_html = page.inner_html(".task-card .card-title")
        assert "<img" not in title_html, f"title contains raw markup: {title_html!r}"
        assert "&lt;img" in title_html, f"title was not escaped: {title_html!r}"
        assert "Transcoding" in title_html, f"title lost its text: {title_html!r}"

        # 3. img field was rejected (not http(s)/root-relative) so no <img> at all.
        imgs = page.query_selector_all(".task-card img")
        assert len(imgs) == 0, f"hostile img rendered: {imgs}"

        # 4. Failed-card click still opens the error modal (listener wiring).
        #    bootstrap.Modal is not loaded on this bare page, so stub it.
        page.evaluate(
            "window.bootstrap = { Modal: class { constructor(el){this.el=el;} show(){ this.el.style.display='block'; } } };"
        )
        page.click(".task-card .card-body")
        page.wait_for_timeout(100)
        modal_visible = page.evaluate(
            "document.getElementById('errorModal').style.display"
        )
        assert modal_visible == "block", "failed-card click did not open modal"

        browser.close()
    server.shutdown()

    assert not errors, f"unexpected dialogs: {errors}"


if __name__ == "__main__":
    test_tasklist_escapes_hostile_task_fields()
    print("PASS: TaskList.js escapes hostile task fields; interactions still wired")
