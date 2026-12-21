# THE MACHINE - Local Autonomous Node

> A local, autonomous AI node for your own computer. Everything runs on your machine: no cloud, no account, no telemetry out.
> *Kendi bilgisayarınız için yerel, otonom bir yapay zekâ düğümü. Her şey makinenizde çalışır: bulut yok, hesap yok, dışarıya telemetri yok.*

THE MACHINE observes what a desktop computer can legitimately see about **itself** - running processes, listening ports, live connections, CPU/RAM/disk - keeps a persistent memory of it, and acts on its own goals in a cognitive loop: curiosity, beliefs, predictions, skills and hypotheses. It improves itself only when a measured test proves the change, and it chats through a local LLM (Ollama).

## Current status (development)

- **Live system telemetry** (`machine_node.py`) - process tree/owners, listening ports, connections, CPU/RAM/disk/uptime, anomaly scoring, SQLite history.
- **Persistent memory** - SQLite + FTS5 with hybrid retrieval (BM25 + salience + recency), vector recall and an entity graph; conversations survive restarts.
- **Dream / summarization cycle** - older conversations and raw memories are consolidated into summaries; nothing is deleted.
- **Goal-driven cognitive loop** - goals are selected, worked one step at a time, and scored; important findings spawn new goals (with dedup and budgets).
- **Measured self-improvement** - personality and code proposals are only applied if a sandboxed test and a live measurement pass; otherwise they roll back.
- **Metacognition** - thought log, calibration self-audit, prediction stats and beliefs about the world, itself and the user.
- **Local-only chat** - Ollama (`llama3.1`, override with `THEMACHINE_CHAT_MODEL`); no cloud backend, no API keys.
- **Control surface** - localhost API: `/api/health`, `/api/state`, `/api/action`, `/api/audit`, `/api/rules`, `/api/processes`, `/api/log`, `/api/adb`, `/api/changes`, `/api/self-improve`, `/api/chat` and more.
- **K0 ETW (admin-only, best-effort)** - kernel-process ETW session with restart/backoff; events drain into the main event stream.
- **K1 kernel sensor (test driver)** - `k1/` KMDF driver (process/thread/image notify -> ring buffer -> IOCTL) + `k1_client.py` + `_k1_worker`.
- **Service mode** - runs as a Windows service (`--service`, `--install-service`), with the web console/API on localhost.
- **Persistent local data** - `%LOCALAPPDATA%\TheMachine\data` (DB/log/runtime data).

## Architecture

```
system -> telemetry worker (psutil) -> /api/state + /api/health + SQLite
ETW/K1 -> kernel event stream -> same event pipeline
memory_store (SQLite+FTS5+vectors+graph) -> dream/summary -> cognitive loop (goals, beliefs, predictions, skills)
local LLM (Ollama) -> chat + self-improvement proposals (measured before apply, rollback on failure)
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

## Privacy & security notes

- Localhost only (`127.0.0.1`). No cloud telemetry.
- Process actions are dangerous by nature: protected/system/self-process guards exist, but use with care.
- ETW kernel session requires elevated/admin run; without admin the app still runs in user-mode telemetry.

## Roadmap

See `ROADMAP.md` for phase status and next steps.
