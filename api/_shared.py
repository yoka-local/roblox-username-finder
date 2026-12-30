import asyncio
import itertools
import json
import os
import sys
import time
from pathlib import Path
from typing import Optional

import aiohttp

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


class ApiError(Exception):
    def __init__(self, status: int, detail: str):
        super().__init__(detail)
        self.status = status
        self.detail = detail


def _upstash_creds() -> tuple[str, str]:
    url = (os.environ.get("UPSTASH_REDIS_REST_URL") or os.environ.get("KV_REST_API_URL") or "").rstrip("/")
    token = os.environ.get("UPSTASH_REDIS_REST_TOKEN") or os.environ.get("KV_REST_API_TOKEN") or ""
    return url, token


async def _redis_cmd(session: aiohttp.ClientSession, *args) -> object:
    url, token = _upstash_creds()
    if not url or not token:
        return None
    async with session.post(
        url,
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
        json=list(args),
    ) as resp:
        if resp.status != 200:
            return None
        data = await resp.json()
        return data.get("result")


async def load_cloud_state() -> dict:
    url, token = _upstash_creds()
    if not url or not token:
        return {"enabled": False, "offset": 0, "stored": [], "config": {}}
    timeout = aiohttp.ClientTimeout(total=5.0)
    async with aiohttp.ClientSession(timeout=timeout) as session:
        raw_offset, raw_stored, raw_config = await asyncio.gather(
            _redis_cmd(session, "GET", "rblx:offset"),
            _redis_cmd(session, "GET", "rblx:stored"),
            _redis_cmd(session, "GET", "rblx:config"),
        )
    offset = int(raw_offset) if raw_offset and str(raw_offset).isdigit() else 0
    try:
        stored = json.loads(raw_stored) if raw_stored else []
    except Exception:
        stored = []
    try:
        config = json.loads(raw_config) if raw_config else {}
    except Exception:
        config = {}
    return {"enabled": True, "offset": offset, "stored": stored, "config": config}


async def save_cloud_config(config: dict) -> None:
    url, token = _upstash_creds()
    if not url or not token:
        return
    timeout = aiohttp.ClientTimeout(total=5.0)
    async with aiohttp.ClientSession(timeout=timeout) as session:
        await _redis_cmd(session, "SET", "rblx:config", json.dumps(config))


async def save_cloud_offset(offset: int) -> None:
    url, token = _upstash_creds()
    if not url or not token:
        return
    timeout = aiohttp.ClientTimeout(total=5.0)
    async with aiohttp.ClientSession(timeout=timeout) as session:
        await _redis_cmd(session, "SET", "rblx:offset", str(offset))


async def upsert_cloud_stored(updates: list[dict]) -> None:
    url, token = _upstash_creds()
    if not url or not token or not updates:
        return
    timeout = aiohttp.ClientTimeout(total=5.0)
    async with aiohttp.ClientSession(timeout=timeout) as session:
        raw_stored = await _redis_cmd(session, "GET", "rblx:stored")
        try:
            current = json.loads(raw_stored) if raw_stored else []
        except Exception:
            current = []
        by_key = {item["username"].lower(): item for item in current if "username" in item}
        for u in updates:
            by_key[u["username"].lower()] = u
        await _redis_cmd(session, "SET", "rblx:stored", json.dumps(list(by_key.values())))


async def delete_cloud_stored(username: str) -> None:
    url, token = _upstash_creds()
    if not url or not token:
        return
    timeout = aiohttp.ClientTimeout(total=5.0)
    async with aiohttp.ClientSession(timeout=timeout) as session:
        raw_stored = await _redis_cmd(session, "GET", "rblx:stored")
        try:
            current = json.loads(raw_stored) if raw_stored else []
        except Exception:
            current = []
        filtered = [i for i in current if i.get("username", "").lower() != username.lower()]
        await _redis_cmd(session, "SET", "rblx:stored", json.dumps(filtered))


async def _validate_candidate(
    session: aiohttp.ClientSession,
    sem: asyncio.Semaphore,
    username: str,
) -> tuple[str, str, bool]:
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


async def run_recheck_found(body: dict) -> dict:
    raw = body.get("usernames") or []
    candidates = [str(u).strip() for u in raw if str(u).strip()][:100]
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
                raise ApiError(502, f"Roblox batch API returned {resp.status}")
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

    now_ms = int(time.time() * 1000)
    if results and not rate_limited:
        await upsert_cloud_stored(
            [
                {"username": str(r["username"]), "status": str(r["status"]), "lastChecked": now_ms}
                for r in results
            ]
        )

    return {"results": results, "rate_limited": rate_limited, "retry_after": retry_after}


def _split_patterns(pattern_str: str) -> list[str]:
    parts = [p.strip() for p in pattern_str.split(",") if p.strip()]
    if not parts:
        raise ValueError("Pattern cannot be empty.")
    return parts


def _count_multi_pattern(pattern_str: str) -> int:
    return sum(count_pattern(p) for p in _split_patterns(pattern_str))


def _gen_multi_pattern(pattern_str: str):
    for p in _split_patterns(pattern_str):
        yield from gen_pattern(p)


async def run_scan_batch(body: dict) -> dict:
    mode = body.get("mode", "pattern")
    pattern = str(body.get("pattern", "CVCV"))
    length = max(3, min(6, int(body.get("length", 4))))
    letters = bool(body.get("letters", True))
    digits = bool(body.get("digits", False))
    underscore = bool(body.get("underscore", False))
    offset = max(0, int(body.get("offset", 0)))
    batch_size = max(1, min(100, int(body.get("batch_size", 100))))
    discord_webhook: Optional[str] = body.get("discord_webhook")

    try:
        if mode == "pattern":
            total = _count_multi_pattern(pattern)
            candidates = list(
                itertools.islice(_gen_multi_pattern(pattern), offset, offset + batch_size)
            )
        elif mode == "bruteforce":
            total = count_bruteforce(length, letters, digits, underscore)
            candidates = list(
                itertools.islice(
                    gen_bruteforce(length, letters, digits, underscore),
                    offset,
                    offset + batch_size,
                )
            )
        else:
            raise ApiError(400, f"Unsupported mode: {mode}")
    except ValueError as exc:
        raise ApiError(400, str(exc))

    if not candidates:
        return {
            "done": True,
            "offset": offset,
            "next_offset": offset,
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
                    "offset": offset,
                    "next_offset": offset,
                    "total": total,
                    "results": [],
                    "available": [],
                    "rate_limited": True,
                    "retry_after": retry_after,
                }
            if resp.status != 200:
                raise ApiError(502, f"Roblox batch API returned {resp.status}")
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

        if available and discord_webhook:
            await _notify_discord(session, discord_webhook, available)

    next_offset = offset if rate_limited else offset + len(candidates)
    if not rate_limited:
        now_ms = int(time.time() * 1000)
        await asyncio.gather(
            save_cloud_offset(next_offset),
            upsert_cloud_stored(
                [{"username": name, "status": "AVAILABLE", "lastChecked": now_ms} for name in available]
            ),
        )
    return {
        "done": (not rate_limited) and (next_offset >= total or len(candidates) < batch_size),
        "offset": offset,
        "next_offset": next_offset,
        "total": total,
        "results": results,
        "available": available,
        "rate_limited": rate_limited,
        "retry_after": retry_after,
    }


async def run_cron_tick() -> dict:
    """Called by an external/Vercel cron every minute to scan & recheck 24/7."""
    state = await load_cloud_state()
    if not state.get("enabled"):
        return {"ok": False, "reason": "Upstash Redis not configured"}

    started = time.monotonic()
    now_ms = int(time.time() * 1000)
    rechecked = 0

    # 1. Recheck any stored usernames older than 60 minutes
    due = [
        item["username"]
        for item in state.get("stored", [])
        if item.get("username") and (now_ms - int(item.get("lastChecked") or 0) >= 60 * 60 * 1000)
    ]
    if due:
        res = await run_recheck_found({"usernames": due[:100]})
        rechecked = len(res.get("results", []))

    # 2. If background scanning is enabled, run batches up to ~6.5s
    config = state.get("config") or {}
    if not config.get("running"):
        return {"ok": True, "scanning": False, "rechecked": rechecked, "offset": state["offset"]}

    targets = config.get("targets")
    if isinstance(targets, list) and targets:
        batches = 0
        found_total: list[str] = []
        cursor = int(config.get("rr_cursor", 0))
        pool = []
        for idx, t in enumerate(targets):
            if not t.get("done"):
                w = max(1, min(100, int(t.get("weight", 50))))
                pool.extend([idx] * max(1, round(w / 10)))

        while pool and (time.monotonic() - started < 6.5):
            t_idx = pool[cursor % len(pool)]
            cursor += 1
            t = targets[t_idx]
            if t.get("done"):
                pool = [i for i in pool if i != t_idx]
                continue
            req_body = dict(t)
            req_body["offset"] = int(t.get("offset", 0))
            req_body["batch_size"] = 100
            req_body["discord_webhook"] = config.get("discord_webhook")
            res = await run_scan_batch(req_body)
            batches += 1
            if res.get("rate_limited"):
                break
            t["offset"] = res["next_offset"]
            t["total"] = res["total"]
            found_total.extend(res.get("available", []))
            if res.get("done"):
                t["done"] = True
                pool = [i for i in pool if i != t_idx]
            await asyncio.sleep(0.25)

        config["rr_cursor"] = cursor
        all_done = all(t.get("done") for t in targets)
        if all_done:
            config["running"] = False
        await save_cloud_config(config)
        return {
            "ok": True,
            "scanning": not all_done,
            "done": all_done,
            "batches": batches,
            "found": found_total,
            "rechecked": rechecked,
        }

    offset = state["offset"]
    batches = 0
    found_total: list[str] = []
    done = False

    while time.monotonic() - started < 6.5:
        req_body = dict(config)
        req_body["offset"] = offset
        req_body["batch_size"] = 100
        res = await run_scan_batch(req_body)
        batches += 1
        if res.get("rate_limited"):
            break
        offset = res["next_offset"]
        found_total.extend(res.get("available", []))
        if res.get("done"):
            done = True
            config["running"] = False
            await save_cloud_config(config)
            break
        await asyncio.sleep(0.25)

    return {
        "ok": True,
        "scanning": not done,
        "done": done,
        "batches": batches,
        "offset": offset,
        "found": found_total,
        "rechecked": rechecked,
    }
