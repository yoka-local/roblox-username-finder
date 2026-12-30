import asyncio
import json
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterable, Optional
import aiohttp

BATCH_USERS_URL = "https://users.roblox.com/v1/usernames/users"
VALIDATE_URL = "https://auth.roblox.com/v1/usernames/validate"


@dataclass
class CheckerStats:
    checked: int = 0
    filtered_taken: int = 0
    validated_taken: int = 0
    found: int = 0
    rate: float = 0.0
    last_username: str = ""
    status: str = "Idle"
    rate_limit_remaining: float = 0.0
    rate_limit_stage: str = ""
    s1_delay: float = 0.02
    s2_delay: float = 0.02


class _AdaptiveDelay:
    """AIMD rate controller that finds the fastest safe delay without constant 429s."""

    def __init__(self, initial: float = 0.02, min_delay: float = 0.0, max_delay: float = 2.0):
        self.delay = max(min_delay, initial)
        self.min_delay = min_delay
        self.max_delay = max_delay

    def on_success(self):
        self.delay = max(self.min_delay, self.delay * 0.96 - 0.0005)

    def on_rate_limit(self):
        self.delay = min(self.max_delay, max(0.04, self.delay * 1.5 + 0.02))


class RobloxUsernameChecker:
    """
    Pipelined 2-stage async Roblox username checker:
      - Stage 1 workers batch up to 100 names/req to users.roblox.com/v1/usernames/users
      - Stage 2 workers concurrently validate survivors on auth.roblox.com/v1/usernames/validate
      - Reports every checked username and its exact result via `on_checked(username, result)`
    """

    def __init__(
        self,
        output_file: Path,
        state_file: Path,
        concurrency: int = 12,
        batch_size: int = 100,
        request_delay: float = 0.02,
        on_checked: Optional[Callable[[str, str], None]] = None,
        on_found: Optional[Callable[[str], None]] = None,
        on_progress: Optional[Callable[[CheckerStats], None]] = None,
        on_log: Optional[Callable[[str], None]] = None,
    ):
        self.output_file = output_file
        self.state_file = state_file
        self.concurrency = max(1, concurrency)
        self.batch_size = max(1, min(100, batch_size))
        self.request_delay = max(0.0, request_delay)
        self.on_checked = on_checked
        self.on_found = on_found
        self.on_progress = on_progress
        self.on_log = on_log

        self._stop_event: Optional[asyncio.Event] = None
        self.stats = CheckerStats()
        self._start_time = 0.0
        self._stage1_rate = _AdaptiveDelay(initial=0.0)
        self._stage2_rate = _AdaptiveDelay(initial=self.request_delay)
        self._cooldown_until: float = 0.0
        self._batch_counter: int = 0

    async def _sleep_rate_limit(self, stage: str, retry_after: float):
        """Sleeps while updating a live countdown on stats."""
        duration = min(max(0.5, retry_after), 30.0)
        target = time.monotonic() + duration
        if target > self._cooldown_until:
            self._cooldown_until = target
            self.stats.rate_limit_stage = stage

        while not self._stop_event.is_set():
            remaining = self._cooldown_until - time.monotonic()
            if remaining <= 0:
                self.stats.rate_limit_remaining = 0.0
                self.stats.rate_limit_stage = ""
                if self.stats.status.startswith("Stage"):
                    self.stats.status = "Running"
                break
            self.stats.rate_limit_remaining = remaining
            self.stats.status = f"{self.stats.rate_limit_stage} rate limit ({remaining:.1f}s)"
            await asyncio.sleep(min(0.2, remaining))

    def stop(self):
        if self._stop_event is not None:
            self._stop_event.set()
        self.stats.status = "Stopping..."

    def _load_checkpoint(self, mode_key: str) -> Optional[str]:
        if not self.state_file.exists():
            return None
        try:
            data = json.loads(self.state_file.read_text(encoding="utf-8"))
            if data.get("mode_key") == mode_key:
                return data.get("last_username")
        except (OSError, json.JSONDecodeError):
            return None
        return None

    def _save_checkpoint(self, mode_key: str, username: str):
        try:
            payload = {"mode_key": mode_key, "last_username": username}
            self.state_file.write_text(json.dumps(payload), encoding="utf-8")
        except OSError:
            pass

    def _record_checked(self, username: str, result: str):
        self.stats.checked += 1
        self.stats.last_username = username
        self.stats.s1_delay = self._stage1_rate.delay
        self.stats.s2_delay = self._stage2_rate.delay
        elapsed = time.monotonic() - self._start_time
        self.stats.rate = self.stats.checked / elapsed if elapsed > 0 else 0.0
        if self.on_checked:
            self.on_checked(username, result)

    async def _batch_prefilter(
        self, session: aiohttp.ClientSession, batch: list[str]
    ) -> tuple[set[str], list[str]]:
        """
        Returns (taken_lowercase_set, surviving_candidates).
        Falls back to sending the whole batch to Stage 2 if Stage 1 fails.
        """
        payload = {"usernames": batch, "excludeBannedUsers": False}

        while not self._stop_event.is_set():
            try:
                async with session.post(BATCH_USERS_URL, json=payload, timeout=12) as resp:
                    if resp.status == 429:
                        self._stage1_rate.on_rate_limit()
                        self.stats.s1_delay = self._stage1_rate.delay
                        retry_after = float(resp.headers.get("Retry-After", 3))
                        await self._sleep_rate_limit("Stage 1", retry_after)
                        continue

                    if resp.status != 200:
                        return set(), batch

                    self._stage1_rate.on_success()
                    data = await resp.json()
                    taken = {
                        item.get("requestedUsername", "").lower()
                        for item in data.get("data", [])
                        if item.get("requestedUsername")
                    }
                    survivors = [name for name in batch if name.lower() not in taken]
                    return taken, survivors
            except (aiohttp.ClientError, asyncio.TimeoutError):
                await asyncio.sleep(0.8)
            finally:
                if self._stage1_rate.delay > 0 and not self._stop_event.is_set():
                    await asyncio.sleep(self._stage1_rate.delay)

        return set(), []

    async def _validate_one(
        self, session: aiohttp.ClientSession, username: str
    ) -> tuple[bool, str]:
        """Accurate signup validation against auth.roblox.com/v1/usernames/validate."""
        params = {"request.username": username, "request.birthday": "1999-01-01"}

        while not self._stop_event.is_set():
            try:
                async with session.get(VALIDATE_URL, params=params, timeout=10) as resp:
                    if resp.status == 429:
                        self._stage2_rate.on_rate_limit()
                        self.stats.s2_delay = self._stage2_rate.delay
                        retry_after = float(resp.headers.get("Retry-After", 4))
                        await self._sleep_rate_limit("Stage 2", retry_after)
                        continue

                    if resp.status != 200:
                        return False, f"HTTP {resp.status}"

                    self._stage2_rate.on_success()
                    self.stats.status = "Running"
                    data = await resp.json()
                    code = data.get("code")
                    msg = data.get("message", "")
                    return code == 0, (msg or ("Available" if code == 0 else f"Code {code}"))
            except (aiohttp.ClientError, asyncio.TimeoutError):
                await asyncio.sleep(0.8)
            finally:
                if self._stage2_rate.delay > 0 and not self._stop_event.is_set():
                    await asyncio.sleep(self._stage2_rate.delay)

        return False, "Stopped"

    async def _stage1_worker(
        self,
        batch_queue: asyncio.Queue,
        validate_queue: asyncio.Queue,
        session: aiohttp.ClientSession,
        mode_key: str,
    ):
        while True:
            batch: Optional[list[str]] = await batch_queue.get()
            if batch is None:
                batch_queue.task_done()
                break

            if self._stop_event.is_set():
                batch_queue.task_done()
                continue

            taken, survivors = await self._batch_prefilter(session, batch)
            if self._stop_event.is_set():
                batch_queue.task_done()
                continue

            for name in batch:
                if name.lower() in taken:
                    self.stats.filtered_taken += 1
                    self._record_checked(name, "TAKEN (Batch)")

            for name in survivors:
                await validate_queue.put(name)

            self._batch_counter += 1
            if self._batch_counter % 10 == 0:
                self._save_checkpoint(mode_key, batch[-1])
            batch_queue.task_done()

    async def _stage2_worker(
        self,
        validate_queue: asyncio.Queue,
        session: aiohttp.ClientSession,
        out_handle,
    ):
        while True:
            username: Optional[str] = await validate_queue.get()
            if username is None:
                validate_queue.task_done()
                break

            if self._stop_event.is_set():
                validate_queue.task_done()
                continue

            is_available, msg = await self._validate_one(session, username)
            if self._stop_event.is_set():
                validate_queue.task_done()
                continue

            if is_available:
                self.stats.found += 1
                self._record_checked(username, "AVAILABLE")
                out_handle.write(f"{username}\n")
                out_handle.flush()
                if self.on_found:
                    self.on_found(username)
            else:
                self.stats.validated_taken += 1
                self._record_checked(username, f"UNAVAILABLE ({msg})")

            validate_queue.task_done()

    async def run(
        self,
        candidates: Iterable[str],
        mode_key: str,
        resume: bool = True,
        start_from: Optional[str] = None,
    ):
        self._stop_event = asyncio.Event()
        self.stats = CheckerStats(status="Running")
        self._start_time = time.monotonic()

        clean_start = start_from.strip().lower() if start_from else ""
        resume_from = None
        if not clean_start and resume:
            resume_from = self._load_checkpoint(mode_key)
            if resume_from and self.on_log:
                self.on_log(f"Resuming after: {resume_from}")
        elif clean_start and self.on_log:
            self.on_log(f"Starting from: {clean_start}")

        self._batch_counter = 0
        stage1_count = max(1, round(self.concurrency * 0.7))
        stage2_count = max(1, self.concurrency - stage1_count)

        batch_queue: asyncio.Queue = asyncio.Queue(maxsize=stage1_count * 2)
        validate_queue: asyncio.Queue = asyncio.Queue(maxsize=stage2_count * 20)
        connector = aiohttp.TCPConnector(limit=self.concurrency * 2)

        async with aiohttp.ClientSession(connector=connector) as session:
            with self.output_file.open("a", encoding="utf-8") as out_handle:
                s1_workers = [
                    asyncio.create_task(
                        self._stage1_worker(batch_queue, validate_queue, session, mode_key)
                    )
                    for _ in range(stage1_count)
                ]
                s2_workers = [
                    asyncio.create_task(
                        self._stage2_worker(validate_queue, session, out_handle)
                    )
                    for _ in range(stage2_count)
                ]

                skipping_resume = resume_from is not None
                skipping_start = bool(clean_start)
                batch: list[str] = []
                for name in candidates:
                    if self._stop_event.is_set():
                        break
                    if skipping_start:
                        if not (name == clean_start or name.startswith(clean_start)):
                            continue
                        skipping_start = False
                    elif skipping_resume:
                        if name == resume_from:
                            skipping_resume = False
                        continue

                    batch.append(name)
                    if len(batch) >= self.batch_size:
                        await batch_queue.put(batch)
                        batch = []

                if batch and not self._stop_event.is_set():
                    await batch_queue.put(batch)

                for _ in range(stage1_count):
                    await batch_queue.put(None)

                await batch_queue.join()
                await asyncio.gather(*s1_workers)

                for _ in range(stage2_count):
                    await validate_queue.put(None)

                await validate_queue.join()
                await asyncio.gather(*s2_workers)

        if self.stats.last_username:
            self._save_checkpoint(mode_key, self.stats.last_username)

        self.stats.status = "Stopped" if self._stop_event.is_set() else "Completed"
        if self.on_progress:
            self.on_progress(self.stats)
