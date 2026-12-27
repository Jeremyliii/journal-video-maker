# deploy/

systemd units and helper scripts for running the journal video pipeline unattended.
They are examples: edit them before installing.

## Edit before use

- `User=youruser` and every `/home/youruser/apps/journal-video` path in the `*.service` files:
  replace with your own user and checkout location.
- `mpt-share.service`: `100.64.0.1` is a placeholder for the address the share server binds to
  (your tailnet address, or `127.0.0.1` behind a reverse proxy). Set `[auto_video] share_base_url` to match.
- `*.timer`: the posting and checking times and their time zones (`Asia/Shanghai` for Douyin and WeChat Channels,
  `Europe/Amsterdam` for TikTok and YouTube) are examples. `mpt-journal-daily.timer` should stay in step with
  `[auto_video] journal_choose_by`.
- `local-llm.service`: paths of llama.cpp's `llama-server` and of the model file.
- `laptop_worker/`: optional GPU image worker for another machine. Edit `HOST` and `JOB_DIRS` in
  `image_worker.py`, and `SD` / `MODELS` in `zimage_batch.py`.

## Units

| Unit | What it does |
| --- | --- |
| `mpt-motion-listener.service` | `auto_video.py listen`: takes orders from the ntfy topic and makes the videos |
| `mpt-auto-video.service` | the same listener with a memory cap, for a small server where each order runs through `limited-run`; install only one of the two |
| `mpt-journal-propose.timer` / `.service` | morning list of paper topics |
| `mpt-journal-daily.timer` / `.service` | queues the day's journal video |
| `mpt-share.service` | `share_server.py`: static download links for finished videos |
| `mpt-douyin-post.timer`, `mpt-douyin-check.timer` | post the oldest queued video on Douyin; look at its review state afterwards |
| `mpt-tiktok-post.timer`, `mpt-tiktok-check.timer` | the same for the English version on TikTok |
| `mpt-weixin-post.timer`, `mpt-weixin-keepalive.timer` | post the queued Chinese video on WeChat Channels (视频号); open 视频号助手 every 20 minutes so its login holds |
| `mpt-youtube-post.timer` | post the queued English video as a YouTube Short (Chrome with CDP on 127.0.0.1:9222, signed in by you) |
| `mpt-watchdog.timer` / `.service` | hourly: an empty posting time gets the next ready video, held videos are mended (`repair.py`), lapsed logins are reported once |
| `mpt-platform-check.timer` / `.service` | daily check that the logins and tools still work |
| `local-llm.service` | optional local model (llama.cpp) for script polishing |
| `limited-run` | wrapper that runs a heavy job in its own capped systemd unit (`[auto_video] limit_wrapper`) |

## Install

```bash
sudo cp deploy/mpt-motion-listener.service deploy/mpt-journal-*.service deploy/mpt-journal-*.timer /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now mpt-motion-listener mpt-journal-propose.timer mpt-journal-daily.timer
```

The posting timers do nothing useful until `douyin_auto_post` / `tiktok_auto_post` are set and the
account has been logged in once by its holder (QR code). Read the risks in the top-level README first.
