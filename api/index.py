import asyncio
import itertools
import sys
from pathlib import Path
from typing import Optional

import aiohttp
from fastapi import FastAPI, HTTPException
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, Field

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from checker import BATCH_USERS_URL, VALIDATE_URL  # noqa: E402
from generator import (  # noqa: E402
    PATTERN_PRESETS,
    count_bruteforce,
    count_pattern,
    gen_bruteforce,
    gen_pattern,
)

app = FastAPI(title="Roblox Rare Username Finder")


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
            val_tasks = [_validate_candidate(session, sem, name) for name in survivors]
            val_outcomes = await asyncio.gather(*val_tasks)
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


@app.get("/", response_class=HTMLResponse)
async def index():
    preset_options = "".join(
        f'<option value="{val}">{label}</option>' for label, val in PATTERN_PRESETS.items()
    )
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>Roblox Rare Username Finder</title>
  <style>
    :root {{
      --bg: #12151c; --card: #1a1f29; --input: #0f131a; --border: #2b3344;
      --text: #e6edf3; --muted: #8b949e; --green: #2ea043; --red: #da3633; --blue: #388bfd;
    }}
    * {{ box-sizing: border-box; font-family: ui-sans-serif, system-ui, -apple-system, sans-serif; }}
    body {{ margin: 0; background: var(--bg); color: var(--text); padding: 20px; }}
    .wrap {{ max-width: 1000px; margin: 0 auto; display: grid; gap: 16px; }}
    .card {{ background: var(--card); border: 1px solid var(--border); border-radius: 10px; padding: 16px; }}
    h1 {{ margin: 0 0 6px; font-size: 20px; }}
    .muted {{ color: var(--muted); font-size: 13px; }}
    .grid {{ display: grid; grid-template-columns: 1fr 1fr; gap: 12px; }}
    @media (max-width: 720px) {{ .grid {{ grid-template-columns: 1fr; }} }}
    label {{ display: block; font-size: 12px; color: var(--muted); margin-bottom: 4px; }}
    input, select {{ width: 100%; background: var(--input); color: var(--text); border: 1px solid var(--border); border-radius: 6px; padding: 8px 10px; font-size: 14px; }}
    .row {{ display: flex; gap: 10px; flex-wrap: wrap; align-items: center; margin-top: 12px; }}
    button {{ border: 0; border-radius: 6px; padding: 9px 14px; font-weight: 600; cursor: pointer; color: #fff; background: var(--blue); }}
    button.start {{ background: var(--green); }}
    button.stop {{ background: var(--red); }}
    button.sec {{ background: #2b3344; }}
    button:disabled {{ opacity: 0.5; cursor: not-allowed; }}
    .stats {{ display: flex; gap: 18px; flex-wrap: wrap; font-size: 14px; }}
    .stat b {{ color: #fff; }}
    .split {{ display: grid; grid-template-columns: 1.4fr 1fr; gap: 16px; }}
    @media (max-width: 720px) {{ .split {{ grid-template-columns: 1fr; }} }}
    pre {{ margin: 0; height: 320px; overflow-y: auto; background: var(--input); border: 1px solid var(--border); border-radius: 6px; padding: 10px; font-size: 12px; line-height: 1.45; }}
    .ok {{ color: #3fb950; }}
    .warn {{ color: #d29922; }}
    .chk {{ display: flex; gap: 12px; align-items: center; margin-top: 6px; font-size: 13px; }}
    .chk label {{ display: flex; gap: 6px; align-items: center; margin: 0; color: var(--text); }}
    .chk input {{ width: auto; }}
  </style>
</head>
<body>
  <div class="wrap">
    <div class="card">
      <h1>Roblox Rare Username Finder (Web)</h1>
      <div class="muted">Runs in Vercel serverless batches while this tab is open. Progress &amp; found names are saved in your browser.</div>
    </div>

    <div class="card">
      <div class="grid">
        <div>
          <label>Mode</label>
          <select id="mode" onchange="toggleMode()">
            <option value="pattern">Pattern Brute-Force</option>
            <option value="bruteforce">Raw Brute-Force (3-6 chars)</option>
          </select>
        </div>
        <div id="presetBox">
          <label>Pattern Preset</label>
          <select id="preset" onchange="document.getElementById('pattern').value = this.value">
            {preset_options}
          </select>
        </div>
      </div>

      <div id="patternOpts" class="grid" style="margin-top: 12px;">
        <div>
          <label>Pattern (C=consonant, V=vowel, L=letter, D=digit, _=underscore)</label>
          <input id="pattern" value="CVCV" />
        </div>
        <div>
          <label>Start Offset (auto-saved)</label>
          <input id="offset" type="number" value="0" min="0" />
        </div>
      </div>

      <div id="bruteOpts" class="grid" style="margin-top: 12px; display: none;">
        <div>
          <label>Length (3-6)</label>
          <input id="length" type="number" value="4" min="3" max="6" />
        </div>
        <div>
          <label>Characters</label>
          <div class="chk">
            <label><input type="checkbox" id="letters" checked /> a-z</label>
            <label><input type="checkbox" id="digits" /> 0-9</label>
            <label><input type="checkbox" id="underscore" /> _</label>
          </div>
        </div>
      </div>

      <div class="grid" style="margin-top: 12px;">
        <div>
          <label>Discord Webhook URL (optional)</label>
          <input id="webhook" placeholder="https://discord.com/api/webhooks/..." />
        </div>
        <div>
          <label>Delay Between Batches (ms)</label>
          <input id="delayMs" type="number" value="350" min="0" />
        </div>
      </div>

      <div class="row">
        <button id="startBtn" class="start" onclick="startScan()">Start Scan</button>
        <button id="stopBtn" class="stop" onclick="stopScan()" disabled>Stop</button>
        <button class="sec" onclick="recheckStored(true)">Recheck Found Now</button>
        <button class="sec" onclick="resetProgress()">Reset Offset</button>
        <button class="sec" onclick="exportFound()">Download .txt</button>
      </div>
    </div>

    <div class="card stats">
      <div class="stat">Status: <b id="status">Idle</b></div>
      <div class="stat">Offset: <b id="statOffset">0</b> / <b id="statTotal">0</b></div>
      <div class="stat">Stored: <b id="statFound" class="ok">0</b></div>
      <div class="stat">Next 60m Recheck: <b id="statRecheck">-</b></div>
    </div>

    <div class="split">
      <div class="card">
        <label>Live Scan Log</label>
        <pre id="logBox"></pre>
      </div>
      <div class="card">
        <label>Stored Usernames (auto-rechecked every 60 min)</label>
        <pre id="foundBox"></pre>
      </div>
    </div>
  </div>

<script>
let running = false;
const LS_FOUND_V1 = "rblx_found_v1";
const LS_FOUND = "rblx_found_v2";
const LS_OFFSET = "rblx_offset_v1";
const RECHECK_MS = 60 * 60 * 1000;

let storedMap = new Map();
const rawV2 = localStorage.getItem(LS_FOUND);
if (rawV2) {{
  for (const item of JSON.parse(rawV2)) {{
    storedMap.set(item.username.toLowerCase(), item);
  }}
}} else {{
  const rawV1 = JSON.parse(localStorage.getItem(LS_FOUND_V1) || "[]");
  for (const name of rawV1) {{
    storedMap.set(name.toLowerCase(), {{ username: name, status: "AVAILABLE", lastChecked: Date.now() }});
  }}
  if (rawV1.length) saveStored();
}}
renderFound();
const savedOffset = localStorage.getItem(LS_OFFSET);
if (savedOffset) document.getElementById("offset").value = savedOffset;

function saveStored() {{
  localStorage.setItem(LS_FOUND, JSON.stringify(Array.from(storedMap.values())));
}}

function toggleMode() {{
  const isPat = document.getElementById("mode").value === "pattern";
  document.getElementById("presetBox").style.display = isPat ? "block" : "none";
  document.getElementById("patternOpts").style.display = isPat ? "grid" : "none";
  document.getElementById("bruteOpts").style.display = isPat ? "none" : "grid";
}}

function logLine(text) {{
  const box = document.getElementById("logBox");
  const lines = box.textContent ? box.textContent.split("\\n") : [];
  lines.push(text);
  if (lines.length > 250) lines.splice(0, lines.length - 250);
  box.textContent = lines.join("\\n");
  box.scrollTop = box.scrollHeight;
}}

function renderFound() {{
  const items = Array.from(storedMap.values());
  const availCount = items.filter(i => i.status === "AVAILABLE").length;
  document.getElementById("statFound").textContent = availCount + " avail / " + items.length + " total";
  document.getElementById("foundBox").textContent = items
    .map(i => {{
      const t = i.lastChecked ? new Date(i.lastChecked).toLocaleTimeString() : "-";
      return `${{i.username}} | ${{i.status}} | ${{t}}`;
    }})
    .join("\\n");
}}

function resetProgress() {{
  document.getElementById("offset").value = 0;
  localStorage.setItem(LS_OFFSET, "0");
  document.getElementById("statOffset").textContent = "0";
}}

function exportFound() {{
  const avail = Array.from(storedMap.values())
    .filter(i => i.status === "AVAILABLE")
    .map(i => i.username);
  const blob = new Blob([avail.join("\\n") + "\\n"], {{ type: "text/plain" }});
  const a = document.createElement("a");
  a.href = URL.createObjectURL(blob);
  a.download = "available_usernames.txt";
  a.click();
}}

async function recheckStored(force = false) {{
  const now = Date.now();
  const due = Array.from(storedMap.values()).filter(
    i => force || !i.lastChecked || (now - i.lastChecked >= RECHECK_MS)
  );
  if (!due.length) return;
  logLine(`[Recheck] Checking ${{due.length}} stored username(s)...`);
  for (let i = 0; i < due.length; i += 100) {{
    const chunk = due.slice(i, i + 100).map(x => x.username);
    try {{
      const res = await fetch("/api/recheck-found", {{
        method: "POST",
        headers: {{ "Content-Type": "application/json" }},
        body: JSON.stringify({{ usernames: chunk }})
      }});
      const data = await res.json();
      if (data.rate_limited) {{
        logLine("[Recheck] Rate limited, will retry next cycle.");
        break;
      }}
      for (const r of data.results || []) {{
        storedMap.set(r.username.toLowerCase(), {{
          username: r.username,
          status: r.status,
          lastChecked: Date.now()
        }});
        if (!r.available) {{
          logLine(`[Recheck] ${{r.username}} is now ${{r.status}}`);
        }}
      }}
      saveStored();
      renderFound();
    }} catch (err) {{
      logLine("[Recheck] Error: " + err.message);
    }}
  }}
  const nextAt = new Date(Date.now() + RECHECK_MS).toLocaleTimeString();
  document.getElementById("statRecheck").textContent = nextAt;
}}

setInterval(() => recheckStored(false), 60 * 1000);
if (storedMap.size > 0) {{
  recheckStored(false);
  document.getElementById("statRecheck").textContent = new Date(Date.now() + RECHECK_MS).toLocaleTimeString();
}}

function stopScan() {{
  running = false;
  document.getElementById("startBtn").disabled = false;
  document.getElementById("stopBtn").disabled = true;
  document.getElementById("status").textContent = "Stopped";
}}

async function startScan() {{
  running = true;
  document.getElementById("startBtn").disabled = true;
  document.getElementById("stopBtn").disabled = false;
  document.getElementById("status").textContent = "Running";

  let offset = parseInt(document.getElementById("offset").value || "0", 10);
  while (running) {{
    const body = {{
      mode: document.getElementById("mode").value,
      pattern: document.getElementById("pattern").value,
      length: parseInt(document.getElementById("length").value || "4", 10),
      letters: document.getElementById("letters").checked,
      digits: document.getElementById("digits").checked,
      underscore: document.getElementById("underscore").checked,
      offset: offset,
      batch_size: 100,
      discord_webhook: document.getElementById("webhook").value || null
    }};
    try {{
      const res = await fetch("/api/scan-batch", {{
        method: "POST",
        headers: {{ "Content-Type": "application/json" }},
        body: JSON.stringify(body)
      }});
      const data = await res.json();
      if (!res.ok) {{
        logLine("ERROR: " + (data.detail || res.statusText));
        stopScan();
        break;
      }}
      document.getElementById("statTotal").textContent = data.total;
      if (data.rate_limited) {{
        const waitMs = Math.max(2000, (data.retry_after || 3) * 1000);
        document.getElementById("status").textContent = "Rate limited (" + (waitMs/1000).toFixed(1) + "s)";
        logLine("[429] Rate limited, waiting " + (waitMs/1000).toFixed(1) + "s...");
        await new Promise(r => setTimeout(r, waitMs));
        continue;
      }}
      document.getElementById("status").textContent = "Running";
      offset = data.next_offset;
      document.getElementById("offset").value = offset;
      document.getElementById("statOffset").textContent = offset;
      localStorage.setItem(LS_OFFSET, String(offset));

      for (const item of data.results) {{
        if (item.status === "AVAILABLE" || !item.status.startsWith("TAKEN")) {{
          logLine(item.username + " -> " + item.status);
        }}
      }}
      if (data.results.length) {{
        logLine("[Batch] Checked " + data.results.length + " names (offset " + offset + "/" + data.total + ")");
      }}
      for (const name of data.available) {{
        const key = name.toLowerCase();
        if (!storedMap.has(key) || storedMap.get(key).status !== "AVAILABLE") {{
          storedMap.set(key, {{ username: name, status: "AVAILABLE", lastChecked: Date.now() }});
          saveStored();
          renderFound();
        }}
      }}
      if (data.done) {{
        document.getElementById("status").textContent = "Completed";
        logLine("Scan complete!");
        stopScan();
        break;
      }}
      const delayMs = parseInt(document.getElementById("delayMs").value || "350", 10);
      if (delayMs > 0) await new Promise(r => setTimeout(r, delayMs));
    }} catch (err) {{
      logLine("Network error: " + err.message);
      await new Promise(r => setTimeout(r, 3000));
    }}
  }}
}}
</script>
</body>
</html>"""
