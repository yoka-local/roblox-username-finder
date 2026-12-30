import sys
from pathlib import Path

from fastapi import FastAPI

API_DIR = Path(__file__).resolve().parent
if str(API_DIR) not in sys.path:
    sys.path.insert(0, str(API_DIR))

from _shared import RecheckRequest, run_recheck_found  # noqa: E402

app = FastAPI()


@app.post("/{path:path}")
@app.post("/")
async def handle_recheck_found(req: RecheckRequest):
    return await run_recheck_found(req)
