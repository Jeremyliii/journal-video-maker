"""Laptop GPU image worker for the MoneyPrinterTurbo auto pipeline.

Polls the server's remote_jobs/ folders over SSH, renders each job with
Z-Image-Turbo (stable-diffusion.cpp, CUDA) and uploads the PNG to the job's
target path. Touches the heartbeat file on every poll so the server knows the
worker is online; when this script stops, the server falls back to its own
CPU generator after a few minutes.

    python image_worker.py            # run forever
    python image_worker.py --once     # process what is queued, then exit
"""

import json
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from zimage_batch import run as render  # noqa: E402

HOST = "your-server"  # edit: an ssh host (or ~/.ssh/config alias) that logs in without a password
JOB_DIRS = [  # edit: storage/auto_video of every checkout on the server that hands out jobs
    "/home/youruser/apps/journal-video/storage/auto_video",
]
EXTRA = ["--offload-to-cpu", "--diffusion-fa", "--backend", "te=cpu"]
SSH = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=15", HOST]


def ssh(command: str) -> str:
    result = subprocess.run([*SSH, command], capture_output=True, text=True, encoding="utf-8", timeout=120)
    return result.stdout


def poll() -> list[str]:
    """Touch heartbeats and list queued job files (oldest first)."""
    script = "; ".join(
        f"mkdir -p {d}/remote_jobs; touch {d}/remote_worker_heartbeat; ls -1 {d}/remote_jobs/*.json 2>/dev/null"
        for d in JOB_DIRS
    )
    return sorted(line.strip() for line in ssh(script).splitlines() if line.strip().endswith(".json"))


def process(remote_job: str, work: Path, seen: set) -> None:
    if remote_job in seen:  # already rendered, upload still in flight
        return
    raw = ssh(f"cat '{remote_job}'")
    if not raw.strip():
        return
    job = json.loads(raw)
    name = Path(job["target"]).stem
    item = render(
        {"name": name, "prompt": job["prompt"], "width": job.get("width", 720),
         "height": job.get("height", 1280), "steps": job.get("steps", 8), "seed": job.get("seed", 42)},
        work,
        EXTRA,
    )
    print(f"{time.strftime('%H:%M:%S')} {name}: ok={item['ok']} {item['seconds']}s", flush=True)
    if not item["ok"]:
        print(item["error"], flush=True)
        return  # leave the job; the server falls back after its timeout
    seen.add(remote_job)
    # Uploading to the server takes ~30 s per image over this link, so do it in
    # the background and start rendering the next job meanwhile.
    thread = threading.Thread(target=upload, args=(work / f"{name}.png", job["target"], remote_job), daemon=True)
    thread.start()
    UPLOADS.append(thread)


UPLOADS: list = []


FFMPEG = Path.home() / ".agent-reach" / "bin" / "ffmpeg.cmd"


def compact(png: Path) -> Path:
    """High-quality JPEG (~4-5x smaller): the laptop->server link is very slow.

    The server reads images with Pillow, which goes by content, not extension.
    """
    jpg = png.with_suffix(".jpg")
    if FFMPEG.exists():
        result = subprocess.run(
            [str(FFMPEG), "-y", "-loglevel", "error", "-i", str(png), "-q:v", "2", str(jpg)],
            capture_output=True, timeout=120,
        )
        if result.returncode == 0 and jpg.is_file() and jpg.stat().st_size > 0:
            return jpg
    return png


def upload(local: Path, target: str, remote_job: str) -> None:
    local = compact(local)
    partial = f"{target}.upload"
    for attempt in range(3):
        try:
            subprocess.run(["scp", "-o", "BatchMode=yes", "-q", str(local), f"{HOST}:{partial}"], check=True, timeout=300)
            ssh(f"mv '{partial}' '{target}' && rm -f '{remote_job}'")
            print(f"{time.strftime('%H:%M:%S')} uploaded {local.name}", flush=True)
            return
        except Exception as exc:
            print(f"upload retry {attempt + 1}: {exc}", flush=True)
            time.sleep(10)


def main() -> None:
    once = "--once" in sys.argv
    work = Path(tempfile.gettempdir()) / "mpt_image_worker"
    work.mkdir(exist_ok=True)
    print("image worker started", flush=True)
    seen: set = set()
    while True:
        try:
            jobs = poll()
            for remote_job in jobs:
                process(remote_job, work, seen)
            seen &= set(jobs)  # forget jobs the server no longer lists
            if once and not jobs and not any(t.is_alive() for t in UPLOADS):
                return
        except Exception as exc:  # network blips: keep the worker alive
            print(f"{time.strftime('%H:%M:%S')} worker error: {type(exc).__name__}: {exc}", flush=True)
        time.sleep(10)


if __name__ == "__main__":
    main()
