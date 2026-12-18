"""Presentation UI for the demo: a local page that chats through the gateway and shows the API.

Run after the demo stack is up:  uv run python scripts/demo/ui.py   (then open the printed URL).
Standard library only. The API key stays on the server; the page only sees a masked copy.
"""

import argparse
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

PAGE = Path(__file__).with_name("ui.html")
MAX_BODY = 8 * 1024
MASK = "•" * 8


class State:
    gateway = "http://127.0.0.1:8000"
    api_key = "replace-me"
    user = f"ui-{int(time.time())}"
    run = uuid.uuid4().hex[:8]
    counter = 0


def shell_quote(text: str) -> str:
    return "'" + text.replace("'", "'\\''") + "'"


def chat(payload: dict) -> dict:
    """Send one chat message to the gateway and describe the exchange for the page."""
    State.counter += 1
    step = State.counter
    body = {
        "channel": "bale",
        "external_user_id": State.user,
        "message_id": f"{State.run}-{step}",
    }
    if payload.get("action_id"):
        body["action_id"] = str(payload["action_id"])
        body["suggestion_id"] = str(payload.get("suggestion_id", ""))
    else:
        body["text"] = str(payload.get("text", ""))
    correlation = f"ui-{State.run}-{step}"
    url = f"{State.gateway}/v1/chat/messages"
    raw = json.dumps(body, ensure_ascii=False)
    headers = {
        "apikey": State.api_key,
        "Content-Type": "application/json; charset=utf-8",
        "X-Correlation-Id": correlation,
    }
    shown = dict(headers, apikey=MASK)
    curl = (
        f"curl -X POST '{url}' \\\n  -H 'apikey: <API_KEY>' \\\n"
        f"  -H 'Content-Type: application/json; charset=utf-8' \\\n"
        f"  -H 'X-Correlation-Id: {correlation}' \\\n"
        f"  --data-binary {shell_quote(raw)}"
    )
    result = {
        "request": {"method": "POST", "url": url, "headers": shown, "body": body, "curl": curl}
    }
    req = urllib.request.Request(url, raw.encode("utf-8"), headers, method="POST")
    started = time.perf_counter()
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            status, data = resp.status, resp.read()
    except urllib.error.HTTPError as exc:
        status, data = exc.code, exc.read()
    except OSError:
        result.update(
            status=0,
            latency_ms=round((time.perf_counter() - started) * 1000),
            response=None,
            error="The gateway is unreachable. Start the demo with: "
            "powershell -File scripts/demo/demo.ps1",
        )
        return result
    result["status"] = status
    result["latency_ms"] = round((time.perf_counter() - started) * 1000)
    try:
        result["response"] = json.loads(data.decode("utf-8"))
    except ValueError:
        result["response"] = {"raw": data.decode("utf-8", "replace")}
    return result


def notifications() -> dict:
    """Last 10 would_notify lines of the notification service container."""
    try:
        ps = subprocess.run(
            ["docker", "ps", "-q", "--filter", "label=com.docker.compose.service=notification-svc"],
            capture_output=True,
            text=True,
            timeout=15,
        )
        found = ps.stdout.split()
        if not found:
            return {"lines": [], "message": "notification-svc container not found"}
        logs = subprocess.run(
            ["docker", "logs", "--tail", "200", found[0]],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=30,
        )
        lines = [ln for ln in (logs.stdout + logs.stderr).splitlines() if "would_notify" in ln]
        return {"lines": lines[-10:], "message": ""}
    except (OSError, subprocess.SubprocessError):
        return {"lines": [], "message": "Docker is unavailable"}


class Handler(BaseHTTPRequestHandler):
    def _send(self, code: int, body: bytes, ctype: str) -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _json(self, code: int, data: dict) -> None:
        self._send(code, json.dumps(data, ensure_ascii=False).encode("utf-8"), "application/json")

    def do_GET(self) -> None:  # noqa: N802
        if self.path in ("/", "/index.html"):
            self._send(200, PAGE.read_bytes(), "text/html; charset=utf-8")
        elif self.path == "/api/notifications":
            self._json(200, notifications())
        else:
            self._json(404, {"error": "not found"})

    def do_POST(self) -> None:  # noqa: N802
        if self.path != "/api/chat":
            self._json(404, {"error": "not found"})
            return
        length = int(self.headers.get("Content-Length") or 0)
        if length > MAX_BODY:
            self._json(413, {"error": "body too large"})
            return
        try:
            payload = json.loads(self.rfile.read(length).decode("utf-8"))
            if not isinstance(payload, dict):
                raise ValueError
        except ValueError:
            self._json(400, {"error": "invalid JSON"})
            return
        self._json(200, chat(payload))

    def log_message(self, fmt: str, *args: object) -> None:
        pass


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8080)
    parser.add_argument("--gateway", default="http://127.0.0.1:8000")
    parser.add_argument(
        "--api-key", default=os.environ.get("GATEWAY_ADAPTER_API_KEY", "replace-me")
    )
    args = parser.parse_args()
    State.gateway = args.gateway.rstrip("/")
    State.api_key = args.api_key
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    server = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    print(f"Demo UI: http://127.0.0.1:{args.port}  (gateway {State.gateway}, Ctrl+C to stop)")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
