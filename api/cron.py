import asyncio
import json
import sys
from http.server import BaseHTTPRequestHandler
from pathlib import Path

API_DIR = Path(__file__).resolve().parent
if str(API_DIR) not in sys.path:
    sys.path.insert(0, str(API_DIR))

from _shared import ApiError, run_cron_tick  # noqa: E402


class handler(BaseHTTPRequestHandler):
    def do_GET(self):
        self._handle()

    def do_POST(self):
        self._handle()

    def _handle(self):
        try:
            result = asyncio.run(run_cron_tick())
            self._send_json(200, result)
        except ApiError as exc:
            self._send_json(exc.status, {"detail": exc.detail})
        except Exception as exc:
            self._send_json(500, {"detail": str(exc)})

    def _send_json(self, status: int, data: dict):
        payload = json.dumps(data).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)
