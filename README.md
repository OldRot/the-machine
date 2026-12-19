# THE MACHINE - Local Node

> *"You're being watched."* - a local, Person of Interest-inspired surveillance terminal for your own computer. Everything runs on your machine: no cloud, no account, no telemetry out.

THE MACHINE watches what a desktop machine can legitimately see about **itself**: running processes, listening ports, live connections - scored for anomalies - and speaks its findings through a local TTS voice.

## Current status (v0.4.0)

- **Live system telemetry** (`machine_node.py`) - process tree/owners, listening ports, connections, CPU/RAM/disk/uptime, anomaly scoring, SQLite history.
- **Control surface** - localhost API: `/api/health`, `/api/state`, `/api/action` (suspend/resume/terminate/kill/priority), `/api/audit`, `/api/rules`, `/api/processes`, `/api/log`, `/api/autostart`, `/api/elevate`, `/api/admin_status`, `/api/speak`, `/api/chat`.
- **Voice in/out** - `machine_voice.py --chat`: mikrofon → whisper (yerel `small`) → Ollama sohbet → Caramel-2 TTS (İngilizce ses). `/api/chat` metin sohbeti sunar.
- **Relevance v2** - rule schema (time range, event kind/prefix/regex, min_count/window_s, class/action).
- **K0 ETW (admin-only, best-effort)** - Kernel-Process ETW session parser/restart/backoff; events drain into main event stream. When not elevated, node stays usable and reports reason.
- **K1 kernel sensor (test sürücüsü)** - `k1/` KMDF sürücüsü (process/thread/image notify -> ring buffer -> IOCTL) + `k1_client.py` (ctypes ABI) + node/uygulama içinde `_k1_worker`. Derlenir (`k1/build.ps1`); yükleme test-signing gerektirir.
- **Persistent local data** - `%LOCALAPPDATA%\TheMachine\data` (DB/log/runtime data).

## Architecture

```
system -> telemetry worker (psutil) -> /api/state + /api/health + SQLite
rules -> rule_* events -> console log
text -> /api/speak -> TTS worker (Caramel-2) -> audio
ETW/K1 -> kernel event stream -> same event pipeline
desktop shell (machine_app.py / pywebview) -> frontend console
```

## Quick start

```sh
pip install -r requirements.txt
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
  --add-data "frontend;frontend" ^
  machine_app.py
```

After build copy `rules.json` into `dist\TheMachine\` if needed. Runtime data is stored under `%LOCALAPPDATA%\TheMachine\data`.

## Sohbet arka ucu (yerel / bulut)

Varsayılan **yerel Ollama**'dır (`llama3.1`). OpenAI uyumlu bir servise
(Inferway, Malibu, One AI API Key, ...) bağlanmak için proje kökünde
`chat_config.local.json` oluştur - bu dosya repoya girmez:

```json
{ "backend": "openai",
  "base_url": "https://api.inferway.ai/v1",
  "model": "qwen/qwen4-35b-a3b-uncensored",
  "api_key": "ANAHTARIN" }
```

Ortam değişkenleri bu dosyayı ezer: `THEMACHINE_CHAT_BACKEND`, `THEMACHINE_CHAT_BASE`,
`THEMACHINE_CHAT_MODEL`, `THEMACHINE_CHAT_KEY`.

Not: bulut arka ucu seçilirse yalnızca sohbet metni makineden çıkar; telemetri,
kurallar ve veritabanı yerelde kalır. Anahtar yoksa hiçbir şey dışarı gitmez.

## Privacy & security notes

- Localhost only (`127.0.0.1`). No cloud telemetry.
- No camera or microphone capture; TTS only plays audio out.
- ETW kernel session requires elevated/admin run; without admin the app still runs in user-mode telemetry.
- Process actions are dangerous by nature: protected/system/self-process guards exist, but use with care.

## Roadmap

See `ROADMAP.md` for phase status and next steps.

