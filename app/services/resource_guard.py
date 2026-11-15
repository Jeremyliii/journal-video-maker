"""Keep heavy jobs from starving the other services on a small shared server.

The server that runs MoneyPrinterTurbo also runs always-on services with fixed
schedules. Heavy steps (local image generation, video encoding) therefore:

1. wait until enough memory is free and no quiet window is active, and
2. run in their own systemd unit with hard CPU/memory caps via the
   ``limited-run`` wrapper, so hitting a cap only kills that job.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import time
from contextlib import contextmanager
from datetime import datetime, time as dtime
from typing import Callable, Iterable, Iterator

from loguru import logger


def read_meminfo_mb(path: str = "/proc/meminfo") -> dict[str, int]:
    values: dict[str, int] = {}
    try:
        with open(path, encoding="utf-8") as handle:
            for line in handle:
                name, _, rest = line.partition(":")
                parts = rest.split()
                if parts and parts[0].isdigit():
                    values[name] = int(parts[0]) // 1024
    except OSError:
        pass
    return values


def parse_window(window: str) -> tuple[dtime, dtime]:
    start_text, end_text = (part.strip() for part in window.split("-", 1))
    start = datetime.strptime(start_text, "%H:%M").time()
    end = datetime.strptime(end_text, "%H:%M").time()
    return start, end


def in_quiet_window(now: datetime, windows: Iterable[str]) -> str | None:
    """Return the matching "HH:MM-HH:MM" window (may cross midnight), else None."""
    current = now.time()
    for window in windows or ():
        try:
            start, end = parse_window(window)
        except ValueError:
            logger.warning(f"ignore invalid quiet window: {window!r}")
            continue
        inside = start <= current < end if start <= end else current >= start or current < end
        if inside:
            return window
    return None


def capacity_problem(
    *,
    min_available_mb: int,
    min_available_with_swap_mb: int,
    quiet_windows: Iterable[str],
    now: datetime | None = None,
    meminfo: dict[str, int] | None = None,
) -> str | None:
    """Describe why a heavy job should not start right now, or None if it can."""
    window = in_quiet_window(now or datetime.now(), quiet_windows)
    if window:
        return f"quiet window {window}"
    info = meminfo if meminfo is not None else read_meminfo_mb()
    if not info:
        return None  # not Linux (local development): nothing to measure
    available = info.get("MemAvailable", 0)
    with_swap = available + info.get("SwapFree", 0)
    if available < min_available_mb:
        return f"only {available} MB RAM available (< {min_available_mb} MB)"
    if with_swap < min_available_with_swap_mb:
        return f"only {with_swap} MB RAM+swap available (< {min_available_with_swap_mb} MB)"
    return None


def wait_for_capacity(
    settings: dict,
    *,
    label: str,
    sleep: Callable[[float], None] = time.sleep,
    now: Callable[[], datetime] = datetime.now,
) -> None:
    """Block until a heavy job may start; give up after ``capacity_max_wait`` seconds."""
    max_wait = float(settings.get("capacity_max_wait", 3 * 3600))
    poll = float(settings.get("capacity_poll_seconds", 30))
    waited = 0.0
    while True:
        problem = capacity_problem(
            min_available_mb=int(settings.get("min_available_mb", 1200)),
            min_available_with_swap_mb=int(settings.get("min_available_with_swap_mb", 2600)),
            quiet_windows=settings.get("quiet_windows", []),
            now=now(),
        )
        if problem is None:
            return
        if waited >= max_wait:
            raise TimeoutError(f"{label}: server stayed busy for {int(waited)} s ({problem})")
        if waited == 0:
            logger.info(f"{label}: waiting before start, {problem}")
        sleep(poll)
        waited += poll


@contextmanager
def heavy_job_lock(settings: dict, *, label: str) -> Iterator[None]:
    """One heavy step at a time across every checkout and process on the server.

    The capacity check alone is racy: two jobs can both see free memory and
    start together. The lock file lives outside the project so the WebUI, the
    order listener and manual CLI runs all share it.
    """
    path = str(settings.get("heavy_lock_file", "") or "").strip()
    try:
        import fcntl
    except ImportError:  # Windows development: nothing to coordinate with
        fcntl = None
    if not path or fcntl is None:
        yield
        return
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "a") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            logger.info(f"{label}: another heavy job is running, waiting for it")
            fcntl.flock(handle, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)


def limited_command(
    command: list[str],
    settings: dict,
    *,
    memory: str,
    unit: str,
) -> tuple[list[str], dict[str, str]]:
    """Wrap ``command`` with the limited-run wrapper when it is configured."""
    env = dict(os.environ)
    wrapper = str(settings.get("limit_wrapper", "") or "").strip()
    if not wrapper or not shutil.which(wrapper):
        if wrapper:
            logger.warning(f"limit wrapper not found, running without caps: {wrapper}")
        return command, env
    env.update(
        LIMIT_MEM=memory,
        LIMIT_SWAP=str(settings.get("limit_swap", "1G")),
        LIMIT_CPU=str(settings.get("limit_cpu", "200%")),
        LIMIT_UNIT=unit,
    )
    return [wrapper, *command], env


def stop_unit(unit: str) -> None:
    """Stop a capped job whose client timed out (the unit outlives its client)."""
    if not shutil.which("systemctl"):
        return
    subprocess.run(
        ["sudo", "-n", "systemctl", "stop", f"{unit}.service"],
        capture_output=True,
        check=False,
        timeout=60,
    )
