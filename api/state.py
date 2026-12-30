import asyncio
import json
import sys
from http.server import BaseHTTPRequestHandler
from pathlib import Path

API_DIR = Path(__file__).resolve().parent
if str(API_DIR) not in sys.path:
    sys.path.insert(0, str(API_DIR))

from _shared import (  # noqa: E402
    delete_cloud_stored,
    load_cloud_state,
    save_cloud_config,
    save_cloud_offset,
)


class handler(BaseHTTPRequestHandler):
    def do_GET(self):
        try:
            state = asyncio.run(load_cloud_state())
            self._send_json(200, state)
        except Exception as exc:
            self._send_json(500, {"detail": str(exc)})

    def do_POST(self):
        try:
            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(length) if length > 0 else b"{}"
            body = json.loads(raw.decode("utf-8"))
            action = body.get("action")
            if action == "reset_offset":
                asyncio.run(save_cloud_offset(0))
            elif action == "delete_stored" and body.get("username"):
                asyncio.run(delete_cloud_stored(str(body["username"])))
            elif action == "save_config" and isinstance(body.get("config"), dict):
                asyncio.run(save_cloud_config(body["config"]))
            self._send_json(200, {"ok": True})
        except Exception as exc:
            self._send_json(500, {"detail": str(exc)})

    def _send_json(self, status: int, data: dict):
        payload = json.dumps(data).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)
