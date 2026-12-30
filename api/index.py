import asyncio
import itertools
import sys
from pathlib import Path
from typing import Optional

import aiohttp
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from checker import BATCH_USERS_URL, VALIDATE_URL  # noqa: E402
from generator import (  # noqa: E402
    count_bruteforce,
    count_pattern,
    gen_bruteforce,
    gen_pattern,
)

app = FastAPI(title="Roblox Rare Username Finder API")


class RecheckRequest(BaseModel):
    usernames: list[str] = Field(default_factory=list, max_length=100)


class ScanBatchRequest(BaseModel):
    mode: str = Field(default="pattern", pattern="^(pattern|bruteforce)$")
    pattern: str = "CVCV"
    length: int = Field(default=4, ge=3, le=6)
    letters: bool = True
    digits: bool = False
    underscore: bool = False
    offset: int = Field(default=0, ge=0)
    batch_size: int = Field(default=100, ge=1, le=100)
    discord_webhook: Optional[str] = None


async def _validate_candidate(
    session: aiohttp.ClientSession,
    sem: asyncio.Semaphore,
    username: str,
) -> tuple[str, str, bool]:
    """Validate a surviving username against Roblox's auth validate endpoint."""
    params = {
        "username": username,
        "birthday": "2000-01-01T00:00:00.000Z",
        "context": "Signup",
    }
    async with sem:
        try:
            async with session.get(VALIDATE_URL, params=params) as resp:
                if resp.status == 429:
                    return username, "RATE_LIMITED", True
                if resp.status != 200:
                    return username, f"HTTP_{resp.status}", False
                data = await resp.json()
                code = data.get("code")
                msg = data.get("message", "Unavailable")
                if code == 0:
                    return username, "AVAILABLE", False
                return username, f"UNAVAILABLE ({msg})", False
        except Exception as exc:
            return username, f"ERROR ({exc})", False


async def _notify_discord(
    session: aiohttp.ClientSession,
    webhook_url: str,
    usernames: list[str],
) -> None:
    if not webhook_url or not usernames:
        return
    clean_url = webhook_url.strip()
    if not clean_url.startswith("https://discord.com/api/webhooks/") and not clean_url.startswith(
        "https://discordapp.com/api/webhooks/"
    ):
        return
    content = "**Available Roblox Username(s) Found:**\n" + "\n".join(
        f"- `{u}`" for u in usernames
    )
    try:
        async with session.post(clean_url, json={"content": content}) as _:
            pass
    except Exception:
        pass


@app.post("/api/recheck-found")
async def recheck_found(req: RecheckRequest):
    candidates = [u.strip() for u in req.usernames if u and u.strip()][:100]
    if not candidates:
        return {"results": [], "rate_limited": False, "retry_after": 0.0}

    timeout = aiohttp.ClientTimeout(total=8.5)
    connector = aiohttp.TCPConnector(limit=16)
    results: list[dict[str, object]] = []
    rate_limited = False
    retry_after = 0.0

    async with aiohttp.ClientSession(timeout=timeout, connector=connector) as session:
        taken_lower: set[str] = set()
        payload = {"usernames": candidates, "excludeBannedUsers": False}
        async with session.post(BATCH_USERS_URL, json=payload) as resp:
            if resp.status == 429:
                ra = resp.headers.get("Retry-After")
                retry_after = float(ra) if ra and ra.isdigit() else 3.0
                return {"results": [], "rate_limited": True, "retry_after": retry_after}
            if resp.status != 200:
                raise HTTPException(status_code=502, detail=f"Roblox batch API returned {resp.status}")
            data = await resp.json()
            for item in data.get("data", []):
                req_name = item.get("requestedUsername")
                if req_name:
                    taken_lower.add(req_name.lower())

        survivors: list[str] = []
        for name in candidates:
            if name.lower() in taken_lower:
                results.append({"username": name, "status": "TAKEN (Batch)", "available": False})
            else:
                survivors.append(name)

        if survivors:
            sem = asyncio.Semaphore(8)
            val_outcomes = await asyncio.gather(
                *[_validate_candidate(session, sem, name) for name in survivors]
            )
            for name, status, was_rl in val_outcomes:
                if was_rl:
                    rate_limited = True
                    retry_after = max(retry_after, 3.0)
                results.append(
                    {"username": name, "status": status, "available": status == "AVAILABLE"}
                )

    return {"results": results, "rate_limited": rate_limited, "retry_after": retry_after}


@app.post("/api/scan-batch")
async def scan_batch(req: ScanBatchRequest):
    try:
        if req.mode == "pattern":
            total = count_pattern(req.pattern)
            candidates = list(
                itertools.islice(gen_pattern(req.pattern), req.offset, req.offset + req.batch_size)
            )
        else:
            total = count_bruteforce(req.length, req.letters, req.digits, req.underscore)
            candidates = list(
                itertools.islice(
                    gen_bruteforce(req.length, req.letters, req.digits, req.underscore),
                    req.offset,
                    req.offset + req.batch_size,
                )
            )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    if not candidates:
        return {
            "done": True,
            "offset": req.offset,
            "next_offset": req.offset,
            "total": total,
            "results": [],
            "available": [],
            "rate_limited": False,
            "retry_after": 0.0,
        }

    timeout = aiohttp.ClientTimeout(total=8.5)
    connector = aiohttp.TCPConnector(limit=16)
    results: list[dict[str, str]] = []
    available: list[str] = []
    rate_limited = False
    retry_after = 0.0

    async with aiohttp.ClientSession(timeout=timeout, connector=connector) as session:
        taken_lower: set[str] = set()
        payload = {"usernames": candidates, "excludeBannedUsers": False}
        async with session.post(BATCH_USERS_URL, json=payload) as resp:
            if resp.status == 429:
                ra = resp.headers.get("Retry-After")
                retry_after = float(ra) if ra and ra.isdigit() else 3.0
                return {
                    "done": False,
                    "offset": req.offset,
                    "next_offset": req.offset,
                    "total": total,
                    "results": [],
                    "available": [],
                    "rate_limited": True,
                    "retry_after": retry_after,
                }
            if resp.status != 200:
                raise HTTPException(status_code=502, detail=f"Roblox batch API returned {resp.status}")
            data = await resp.json()
            for item in data.get("data", []):
                req_name = item.get("requestedUsername")
                if req_name:
                    taken_lower.add(req_name.lower())

        survivors: list[str] = []
        for name in candidates:
            if name.lower() in taken_lower:
                results.append({"username": name, "status": "TAKEN (Batch)"})
            else:
                survivors.append(name)

        if survivors:
            sem = asyncio.Semaphore(8)
            val_outcomes = await asyncio.gather(
                *[_validate_candidate(session, sem, name) for name in survivors]
            )
            for name, status, was_rl in val_outcomes:
                if was_rl:
                    rate_limited = True
                    retry_after = max(retry_after, 3.0)
                if status == "AVAILABLE":
                    available.append(name)
                results.append({"username": name, "status": status})

        if available and req.discord_webhook:
            await _notify_discord(session, req.discord_webhook, available)

    next_offset = req.offset if rate_limited else req.offset + len(candidates)
    return {
        "done": (not rate_limited) and (next_offset >= total or len(candidates) < req.batch_size),
        "offset": req.offset,
        "next_offset": next_offset,
        "total": total,
        "results": results,
        "available": available,
        "rate_limited": rate_limited,
        "retry_after": retry_after,
    }
