import sys
from pathlib import Path

from fastapi import FastAPI

API_DIR = Path(__file__).resolve().parent
if str(API_DIR) not in sys.path:
    sys.path.insert(0, str(API_DIR))

from _shared import ScanBatchRequest, run_scan_batch  # noqa: E402

app = FastAPI()


@app.post("/{path:path}")
@app.post("/")
async def handle_scan_batch(req: ScanBatchRequest):
    return await run_scan_batch(req)
