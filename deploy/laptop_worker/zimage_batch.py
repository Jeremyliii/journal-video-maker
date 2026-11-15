"""Generate images with Z-Image-Turbo through stable-diffusion.cpp (CUDA) on this laptop.

    python zimage_batch.py jobs.json OUTPUT_DIR [--extra "sd-cli flags"]

jobs.json: [{"name": "scene_001", "prompt": "...", "negative": "...", "width": 720,
             "height": 1280, "steps": 8, "seed": 42}, ...]
Prints one line per image with seconds and peak GPU memory; writes report.json.
"""

import json
import shlex
import subprocess
import sys
import threading
import time
from pathlib import Path

SD = Path(r"C:\ai\sdcpp\sd-cli.exe")  # edit: your stable-diffusion.cpp binary
MODELS = Path(r"C:\ai\models")  # edit: the folder with the Z-Image model files


def gpu_used_mb() -> int:
    out = subprocess.run(
        ["nvidia-smi", "--query-gpu=memory.used", "--format=csv,noheader,nounits"],
        capture_output=True, text=True,
    ).stdout.strip()
    return int(out.splitlines()[0]) if out else 0


def run(job: dict, out_dir: Path, extra: list[str]) -> dict:
    target = out_dir / f"{job['name']}.png"
    command = [
        str(SD),
        "--diffusion-model", str(MODELS / job.get("model", "z_image_turbo-Q4_0.gguf")),
        "--vae", str(MODELS / "ae-f16.gguf"),
        "--llm", str(MODELS / "qwen_3_4b-Q8_0.gguf"),
        "-p", job["prompt"],
        "--cfg-scale", str(job.get("cfg", 1.0)),
        "--steps", str(job.get("steps", 8)),
        "-W", str(job.get("width", 720)),
        "-H", str(job.get("height", 1280)),
        "-s", str(job.get("seed", 42)),
        "-o", str(target),
        *extra,
    ]
    if job.get("negative"):
        command[command.index("--cfg-scale"):command.index("--cfg-scale")] = ["-n", job["negative"]]
    peak = [0]
    stop = threading.Event()

    def sample() -> None:
        while not stop.is_set():
            peak[0] = max(peak[0], gpu_used_mb())
            stop.wait(1)

    sampler = threading.Thread(target=sample, daemon=True)
    sampler.start()
    started = time.time()
    result = subprocess.run(command, capture_output=True, text=True, encoding="utf-8", errors="replace")
    seconds = time.time() - started
    stop.set()
    sampler.join()
    ok = result.returncode == 0 and target.is_file()
    log = out_dir / f"{job['name']}.log"
    log.write_text(result.stdout + "\n" + result.stderr, encoding="utf-8")
    return {"name": job["name"], "ok": ok, "seconds": round(seconds), "peak_gpu_mb": peak[0],
            "error": "" if ok else (result.stderr or result.stdout)[-600:]}


def main() -> None:
    jobs = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
    out_dir = Path(sys.argv[2])
    out_dir.mkdir(parents=True, exist_ok=True)
    extra = shlex.split(sys.argv[sys.argv.index("--extra") + 1]) if "--extra" in sys.argv else []
    report = []
    for job in jobs:
        item = run(job, out_dir, extra)
        report.append(item)
        print(f"{item['name']}: ok={item['ok']} {item['seconds']}s peak_gpu={item['peak_gpu_mb']}MB {item['error'][:300]}", flush=True)
    (out_dir / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")


if __name__ == "__main__":
    main()
