# THE MACHINE - Local Node

> *"You're being watched."* - a local, Person of Interest-inspired surveillance terminal for your own computer. Everything runs on your machine: no cloud, no account, no telemetry out.

THE MACHINE watches what a desktop machine can legitimately see about **itself**: running processes, listening ports, live connections - scored for anomalies - plus a real-time camera feed with face detection and an **admin face gate**: the first enrolled face becomes the administrator; every other face stays `UNKNOWN` and the console stays locked.

## Current status (v0.3.1)

- **Live system telemetry** (`machine_node.py`) - process tree/owners, listening ports, connections, CPU/RAM/disk/uptime, anomaly scoring, SQLite history.
- **Face gate v2** (MediaPipe FaceLandmarker) - 478 landmarks, yaw/pitch/roll, gaze/expression/blink, local admin template (front + opportunistic side poses), liveness signal (blink/micro-movement), `UNKNOWN`/`UNKNOWN_STATIC` handling. No face image is stored; only metadata/events.
- **Control surface** - localhost API: `/api/health`, `/api/state`, `/api/action` (suspend/resume/terminate/kill/priority), `/api/audit`, `/api/rules`, `/api/processes`, `/api/log`, `/api/autostart`, `/api/elevate`, `/api/admin_status`.
- **Relevance v2** - rule schema (time range, face role, event kind/prefix/regex, min_count/window_s, class/action). Built-in 60s correlation: anomaly + UNKNOWN face => FLAGGED event.
- **K0 ETW (admin-only, best-effort)** - Kernel-Process ETW session parser/restart/backoff; events drain into main event stream. When not elevated, node stays usable and reports reason.
- **K1 kernel sensor (test sürücüsü)** - `k1/` KMDF sürücüsü (process/thread/image notify -> ring buffer -> IOCTL) + `k1_client.py` (ctypes ABI) + node/uygulama içinde `_k1_worker`. Derlenir (`k1/build.ps1`); yükleme test-signing gerektirir.
- **TTS adaptörü** - `machine_tts.py` (Caramel-2 `caramel-2-female`; `.tts` venv'i opsiyonel, kurulum yoksa pasif).
- **Persistent local data** - `%LOCALAPPDATA%\TheMachine\data` (DB/log/admin template copy/runtime data).

## Architecture

```
camera -> face worker (MediaPipe) -> /api/face + /api/feed (MJPEG)
system -> telemetry worker (psutil) -> /api/state + /api/health + SQLite
rules/correlation -> rule_* / FLAGGED events -> console log
desktop shell (machine_app.py / pywebview) -> frontend console
```

## Quick start

```sh
pip install -r requirements.txt
```

Download the face model once (not tracked in git):

```text
https://storage.googleapis.com/mediapipe-models/face_landmarker/face_landmarker/float16/1/face_landmarker.task
-> models/face_landmarker.task
```

Run the desktop app:

```sh
python machine_app.py
```

Windows kısa yol: `TheMachine-Baslat.cmd` (başlat) / `TheMachine-Durdur.cmd` (durdur);
node API için `serve.cmd` (:8798).

CLI:

```sh
python machine_node.py serve
python machine_node.py scan
python machine_node.py watch
python machine_node.py events
```

## Build (Windows)

```sh
pip install pyinstaller
pyinstaller --noconfirm --clean --onedir --windowed --name TheMachine ^
  --collect-all mediapipe --collect-all cv2 ^
  --add-data "models;models" --add-data "frontend;frontend" ^
  machine_app.py
```

After build copy `rules.json` and `admin_template.json` into `dist\TheMachine\` if needed. Runtime data is stored under `%LOCALAPPDATA%\TheMachine\data`.

## Privacy & security notes

- Localhost only (`127.0.0.1`). No cloud telemetry.
- Camera frames are processed locally for landmarks/metrics; no face images are persisted by the node.
- Admin template is local (`admin_template.json` / data dir). Treat it as sensitive local biometric-derived data.
- ETW kernel session requires elevated/admin run; without admin the app still runs in user-mode telemetry.
- Process actions are dangerous by nature: protected/system/self-process guards exist, but use with care.

## Roadmap

See `ROADMAP.md` for phase status and next steps. Türkçe TTS uyarlama planı: `docs/CARAMEL-2-TR.md`.
