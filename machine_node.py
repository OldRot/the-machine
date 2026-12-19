#!/usr/bin/env python3
"""
MACHINE NODE — local system intelligence / surveillance terminal.
Real telemetry. Local-only. No simulation.

Capabilities (no-admin user mode):
  - Process tree, cmdlines, owners, cpu/mem, threads, exe paths
  - Listening ports and live TCP/UDP connections (with owning PID)
  - Network exposure summary (remote endpoints, public IPs)
  - System state: CPU, RAM, disk, boot, users, uptime
  - Event diffing: new/exit processes, new listeners, new remote connections
  - Rule-based anomaly scoring
  - SQLite history
  - Optional local LLM summary via Ollama (llama3.1 / qwen2.5:0.5b)

Not possible without admin/driver: kernel memory read, kernel callbacks/hooks,
ETW kernel session, loading a driver. This node is honest about that boundary.
"""

from __future__ import annotations

import argparse
import ctypes
import datetime as dt
import json
import os
import platform
import re
import socket
import sqlite3
import subprocess
import sys
import time
import urllib.request
from urllib.parse import parse_qs, urlsplit
from collections import Counter, defaultdict
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

import psutil

import k1_client

try:
    from rich import box
    from rich.align import Align
    from rich.console import Console
    from rich.layout import Layout
    from rich.live import Live
    from rich.panel import Panel
    from rich.table import Table
    from rich.text import Text
    RICH = True
except Exception:
    RICH = False

RESOURCE_BASE = Path(getattr(sys, '_MEIPASS', Path(__file__).resolve().parent))
BASE = Path(sys.executable).resolve().parent if getattr(sys, 'frozen', False) else Path(__file__).resolve().parent
# Persistent data: survives PyInstaller --clean rebuilds when frozen.
_DATA_DEFAULT = BASE / "data"
_DATA_PERSIST = Path(os.environ.get('LOCALAPPDATA', str(Path.home()))) / 'TheMachine' / 'data'
if getattr(sys, 'frozen', False):
    DATA = _DATA_PERSIST
    # one-time migration from old in-dist data
    try:
        if _DATA_DEFAULT.exists() and not DATA.exists():
            import shutil as _shutil
            DATA.parent.mkdir(parents=True, exist_ok=True)
            _shutil.copytree(_DATA_DEFAULT, DATA)
    except Exception:
        pass
else:
    DATA = _DATA_DEFAULT
DB_PATH = DATA / "machine.db"
LOG_PATH = DATA / "machine.log"
LOG_MAX_BYTES = 10 * 1024 * 1024  # asilirsa machine.log.1'e dondur (tek yedek)
DATA.mkdir(parents=True, exist_ok=True)

def log_line(msg: str):
    try:
        if LOG_PATH.exists() and LOG_PATH.stat().st_size > LOG_MAX_BYTES:
            bak = LOG_PATH.with_suffix(LOG_PATH.suffix + ".1")
            try:
                if bak.exists():
                    bak.unlink()
                LOG_PATH.replace(bak)
            except Exception:
                pass
        line = f"[{ts()}] {msg}\n"
        with LOG_PATH.open("a", encoding="utf-8") as f:
            f.write(line)
    except Exception:
        pass

console = Console() if RICH else None
VERSION = "0.3.1"
START_TS = time.time()

# ---------------------------- utils ----------------------------

def now() -> dt.datetime:
    return dt.datetime.now().astimezone()

def ts() -> str:
    return now().strftime("%Y-%m-%d %H:%M:%S %z")

def short_ts() -> str:
    return now().strftime("%H:%M:%S")

def safe(fn, default=None):
    try:
        return fn()
    except Exception:
        return default

def is_admin() -> bool:
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False

def get_foreground_window() -> dict:
    try:
        user32 = ctypes.windll.user32
        hwnd = user32.GetForegroundWindow()
        if not hwnd:
            return {}
        length = user32.GetWindowTextLengthW(hwnd)
        buf = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, buf, length + 1)
        pid = ctypes.c_ulong()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        name = ""
        try:
            name = psutil.Process(int(pid.value)).name()
        except Exception:
            pass
        return {"hwnd": int(hwnd), "title": buf.value[:300], "pid": int(pid.value), "name": name}
    except Exception:
        return {}

def list_startup_entries() -> list[dict]:
    items = []
    # registry run keys
    try:
        import winreg
        locs = [
            (winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Run"),
            (winreg.HKEY_LOCAL_MACHINE, r"Software\Microsoft\Windows\CurrentVersion\Run"),
        ]
        for root, path in locs:
            try:
                with winreg.OpenKey(root, path) as k:
                    i = 0
                    while True:
                        try:
                            name, value, _ = winreg.EnumValue(k, i)
                            items.append({"source": "registry", "root": "HKCU" if root==winreg.HKEY_CURRENT_USER else "HKLM", "name": name, "value": str(value)[:500]})
                            i += 1
                        except OSError:
                            break
            except Exception:
                pass
    except Exception:
        pass
    # startup folder
    try:
        startup = Path(os.environ.get("APPDATA","")) / r"Microsoft\Windows\Start Menu\Programs\Startup"
        if startup.exists():
            for it in startup.iterdir():
                items.append({"source":"startup_folder","name":it.name,"value":str(it)})
    except Exception:
        pass
    return items[:80]

def autostart_status() -> dict:
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Run") as k:
            try:
                val, _ = winreg.QueryValueEx(k, "TheMachine")
                return {"enabled": True, "value": str(val)}
            except OSError:
                return {"enabled": False, "value": ""}
    except Exception as e:
        return {"enabled": False, "error": str(e)}

def set_autostart(enabled: bool) -> dict:
    import winreg
    key = r"Software\Microsoft\Windows\CurrentVersion\Run"
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key, 0, winreg.KEY_SET_VALUE) as k:
        if enabled:
            exe = str(BASE / "dist" / "TheMachine" / "TheMachine.exe")
            if not Path(exe).exists():
                exe = f'"{sys.executable}" "{BASE / "machine_app.py"}"'
            else:
                exe = f'"{exe}"'
            winreg.SetValueEx(k, "TheMachine", 0, winreg.REG_SZ, exe)
        else:
            try:
                winreg.DeleteValue(k, "TheMachine")
            except OSError:
                pass
    return autostart_status()



def human_bytes(n: float | int | None) -> str:
    if n is None:
        return "—"
    n = float(n)
    for u in ["B", "KB", "MB", "GB", "TB"]:
        if abs(n) < 1024:
            return f"{n:.1f}{u}" if u != "B" else f"{int(n)}B"
        n /= 1024
    return f"{n:.1f}PB"

def local_ips() -> set[str]:
    ips = {"127.0.0.1", "::1"}
    for name, addrs in (psutil.net_if_addrs() or {}).items():
        for a in addrs:
            if a.address:
                ips.add(a.address.split("%")[0])
    return ips

PRIVATE_RE = re.compile(
    r"^(10\.|127\.|192\.168\.|172\.(1[6-9]|2\d|3[0-1])\.|169\.254\.|::1$|fe80:|fc|fd)"
)

def is_public_ip(ip: str) -> bool:
    if not ip:
        return False
    ip = ip.split("%")[0]
    if ip in ("0.0.0.0", "::", "*"):
        return False
    return not bool(PRIVATE_RE.match(ip.lower()))

# ---------------------------- db ----------------------------

SCHEMA = """
CREATE TABLE IF NOT EXISTS events(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  t TEXT NOT NULL,
  kind TEXT NOT NULL,
  severity TEXT NOT NULL,
  title TEXT NOT NULL,
  detail TEXT NOT NULL,
  meta TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS snapshots(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  t TEXT NOT NULL,
  summary TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS actions(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  t TEXT NOT NULL,
  pid INTEGER NOT NULL,
  name TEXT NOT NULL,
  action TEXT NOT NULL,
  result TEXT NOT NULL,
  detail TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_events_t ON events(t);
CREATE INDEX IF NOT EXISTS idx_events_kind ON events(kind);
CREATE INDEX IF NOT EXISTS idx_actions_t ON actions(t);
"""

def db() -> sqlite3.Connection:
    con = sqlite3.connect(DB_PATH)
    con.execute("PRAGMA journal_mode=WAL")
    con.executescript(SCHEMA)
    return con

def store_events(con: sqlite3.Connection, events: list[dict]) -> None:
    if not events:
        return
    con.executemany(
        "INSERT INTO events(t,kind,severity,title,detail,meta) VALUES(?,?,?,?,?,?)",
        [(e["t"], e["kind"], e["severity"], e["title"], e["detail"], json.dumps(e.get("meta",{}), ensure_ascii=False)) for e in events],
    )
    con.commit()

def store_snapshot(con: sqlite3.Connection, summary: dict) -> None:
    con.execute("INSERT INTO snapshots(t,summary) VALUES(?,?)", (ts(), json.dumps(summary, ensure_ascii=False)))
    con.commit()

def store_action(con: sqlite3.Connection, pid: int, name: str, action: str, result: str, detail: str = "") -> None:
    con.execute("INSERT INTO actions(t,pid,name,action,result,detail) VALUES(?,?,?,?,?,?)",
                (ts(), int(pid), str(name), str(action), str(result), str(detail)))
    con.commit()

# ---------------------------- db bakim (retention) ----------------------------

RETENTION_EVENTS_MAX = 50000
RETENTION_SNAPSHOTS_MAX = 20000

def prune_db(con: sqlite3.Connection, events_max: int = RETENTION_EVENTS_MAX, snapshots_max: int = RETENTION_SNAPSHOTS_MAX) -> dict:
    """Eski olay/anlik goruntusu kayitlarini ID tabanli budar; DB sinirsiz buyumesin.

    Audit (actions) tablosuna DOKUNMAZ. En yeni kayitlar her zaman korunur.
    Dondurulen: tablo basina silinen satir sayisi.
    """
    removed = {}
    for table, cap in (("events", int(events_max)), ("snapshots", int(snapshots_max))):
        row = con.execute("SELECT MAX(id) FROM " + table).fetchone()
        mx = (row[0] or 0) if row else 0
        if mx > cap:
            cur = con.execute("DELETE FROM " + table + " WHERE id <= ?", (mx - cap,))
            removed[table] = cur.rowcount
        else:
            removed[table] = 0
    con.commit()
    return removed

def list_actions(limit: int = 50) -> list[dict]:
    con = db()
    rows = con.execute("SELECT t,pid,name,action,result,detail FROM actions ORDER BY id DESC LIMIT ?", (int(limit),)).fetchall()
    con.close()
    return [{"t": r[0], "pid": r[1], "name": r[2], "action": r[3], "result": r[4], "detail": r[5]} for r in rows]

# ---------------------------- collectors ----------------------------

@dataclass
class ProcInfo:
    pid: int
    ppid: int
    name: str
    exe: str
    username: str
    cmdline: str
    create_time: float
    cpu: float
    mem_rss: int
    threads: int
    status: str

def collect_processes() -> dict[int, ProcInfo]:
    procs: dict[int, ProcInfo] = {}
    # prime cpu_percent
    for p in psutil.process_iter(["pid"]):
        safe(lambda p=p: p.cpu_percent(None), None)
    time.sleep(0.15)
    attrs = ["pid","ppid","name","exe","username","cmdline","create_time","cpu_percent","memory_info","num_threads","status"]
    for p in psutil.process_iter(attrs):
        try:
            i = p.info
            cmd = i.get("cmdline") or []
            if isinstance(cmd, list):
                cmd = " ".join(cmd)
            mi = i.get("memory_info")
            procs[int(i["pid"])] = ProcInfo(
                pid=int(i["pid"]),
                ppid=int(i.get("ppid") or 0),
                name=str(i.get("name") or "?"),
                exe=str(i.get("exe") or ""),
                username=str(i.get("username") or ""),
                cmdline=str(cmd)[:500],
                create_time=float(i.get("create_time") or 0),
                cpu=float(i.get("cpu_percent") or 0.0),
                mem_rss=int(getattr(mi, "rss", 0) or 0),
                threads=int(i.get("num_threads") or 0),
                status=str(i.get("status") or ""),
            )
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue
        except Exception:
            continue
    return procs

def collect_connections() -> list[dict]:
    conns = []
    kind_map = {1:"STREAM",2:"DGRAM"}
    for c in safe(lambda: psutil.net_connections(kind="inet"), []) or []:
        laddr = f"{c.laddr.ip}:{c.laddr.port}" if c.laddr else ""
        raddr = f"{c.raddr.ip}:{c.raddr.port}" if c.raddr else ""
        conns.append({
            "fd": c.fd,
            "family": str(c.family),
            "type": kind_map.get(int(c.type), str(int(c.type))),
            "laddr": laddr,
            "lport": int(c.laddr.port) if c.laddr else 0,
            "lip": c.laddr.ip if c.laddr else "",
            "raddr": raddr,
            "rport": int(c.raddr.port) if c.raddr else 0,
            "rip": c.raddr.ip if c.raddr else "",
            "status": c.status,
            "pid": int(c.pid or 0),
        })
    return conns

def collect_system() -> dict:
    vm = psutil.virtual_memory()
    sm = safe(psutil.swap_memory)
    disks = []
    for part in safe(lambda: psutil.disk_partitions(all=False), []) or []:
        try:
            u = psutil.disk_usage(part.mountpoint)
            disks.append({"mount": part.mountpoint, "fs": part.fstype, "total": u.total, "used": u.used, "pct": u.percent})
        except Exception:
            pass
    boot = dt.datetime.fromtimestamp(psutil.boot_time()).astimezone()
    return {
        "host": socket.gethostname(),
        "user": safe(lambda: os.getlogin(), os.environ.get("USERNAME","?")),
        "os": f"{platform.system()} {platform.release()} {platform.version()}",
        "platform": platform.platform(),
        "machine": platform.machine(),
        "admin": is_admin(),
        "cpu_pct": psutil.cpu_percent(interval=0.2),
        "cpu_count": psutil.cpu_count(logical=True),
        "cpu_count_phys": psutil.cpu_count(logical=False),
        "ram_total": vm.total,
        "ram_used": vm.used,
        "ram_pct": vm.percent,
        "swap_pct": getattr(sm, "percent", None),
        "boot": boot.strftime("%Y-%m-%d %H:%M:%S %z"),
        "uptime_sec": int(time.time() - psutil.boot_time()),
        "proc_count": len(psutil.pids()),
        "disks": disks,
        "local_ips": sorted([ip for ip in local_ips() if ip not in ("127.0.0.1","::1")]),
    }

def collect_listeners(conns: list[dict]) -> list[dict]:
    out = []
    seen = set()
    for c in conns:
        if c["status"] in ("LISTEN", "NONE") and c["lport"]:
            key = (c["lip"], c["lport"], c["type"], c["pid"])
            if key in seen: 
                continue
            seen.add(key)
            out.append(c)
    return sorted(out, key=lambda x:(x["lport"], x["pid"]))

def collect_remote(conns: list[dict]) -> list[dict]:
    out = []
    for c in conns:
        if c["status"] == "ESTABLISHED" and c["rip"] and c["rport"]:
            if c["rip"] in ("127.0.0.1","::1"):
                continue
            out.append(c)
    return out


# ---------------------------- analysis / diff ----------------------------

SUSPICIOUS_NAME_RE = re.compile(r"(mimikatz|nc\.exe|ncat|netcat|powersploit|cobalt|meterpreter|rubeus|lazagne|psexec)", re.I)
SUSPICIOUS_CMD_RE = re.compile(r"(invoke-mimikatz|downloadstring|frombase64string|-enc\s+[A-Za-z0-9+/=]{20,}|iex\s*\(|bitsadmin\s+/transfer|reg\s+add\s+.*\\run\b|schtasks\s+/create|vssadmin\s+delete\s+shadows|wmic\s+shadowcopy\s+delete)", re.I)
LOLBINS = {"powershell.exe","pwsh.exe","cmd.exe","wscript.exe","cscript.exe","mshta.exe","rundll32.exe","regsvr32.exe","certutil.exe","bitsadmin.exe","wmic.exe","net.exe","net1.exe","sc.exe"}

def diff_snapshots(prev, cur):
    prev_ids = set(prev.keys()); cur_ids = set(cur.keys())
    return {"new": [cur[pid] for pid in sorted(cur_ids - prev_ids)], "gone": [prev[pid] for pid in sorted(prev_ids - cur_ids)]}

def diff_listeners(prev, cur):
    key = lambda c: (c.get("lip"), c.get("lport"), c.get("type"), c.get("pid"))
    prevk = {key(c) for c in prev}
    return [c for c in cur if key(c) not in prevk]

def diff_remotes(prev, cur):
    key = lambda c: (c.get("rip"), c.get("rport"), c.get("pid"))
    prevk = {key(c) for c in prev}
    return [c for c in cur if key(c) not in prevk]

def load_rules():
    rp = BASE / "rules.json"
    if not rp.exists():
        return []
    try:
        data = json.loads(rp.read_text(encoding="utf-8"))
        return [r for r in data.get("rules", []) if r.get("enabled", True)]
    except Exception:
        return []

def _rule_match_event(when, e):
    # event_kind / kind prefix
    if "event_kind" in when:
        if str(e.get("kind")) != str(when["event_kind"]):
            return False
    if "kind_prefix" in when:
        if not str(e.get("kind","" )).startswith(str(when["kind_prefix"])):
            return False
    if "severity_in" in when:
        if str(e.get("severity")) not in [str(x) for x in (when.get("severity_in") or [])]:
            return False
    if "proc_name_regex" in when:
        import re as _re
        try:
            rx = _re.compile(when["proc_name_regex"], _re.I)
        except Exception:
            return False
        name = str((e.get('meta') or {}).get('name') or e.get('title') or '')
        if not rx.search(name):
            return False
    if "title_regex" in when:
        import re as _re
        try:
            rx = _re.compile(when["title_regex"], _re.I)
        except Exception:
            return False
        if not rx.search(str(e.get('title') or '')):
            return False
    return True

def evaluate_rules(rules, *, events, face_role=None, now_dt=None, recent_events=None):
    out = []
    now_dt = now_dt or now()
    hr = now_dt.hour
    recent_events = recent_events or []
    for r in rules:
        if not r.get("enabled", True):
            continue
        when = r.get("when", {})
        ok = True
        if "hour_range" in when:
            a,b = when["hour_range"]
            a,b = int(a), int(b)
            if a <= b:
                ok = a <= hr <= b
            else:
                ok = hr >= a or hr <= b  # wraps midnight
        if ok and "face_role" in when:
            want = str(when["face_role"]).upper()
            got = str(face_role or "").upper()
            if want == 'UNKNOWN':
                ok = got.startswith('UNKNOWN')
            else:
                ok = (got == want)
        if ok and "event_kind" in when and "proc_name_regex" not in when and "title_regex" not in when and "kind_prefix" not in when and "severity_in" not in when:
            # simple kind count (backward compat)
            kind = str(when["event_kind"])
            matches = [e for e in events if e.get("kind")==kind]
            min_count = int(when.get("min_count", 1))
            window_s = int(when.get("window_s", 0) or 0)
            if window_s > 0:
                # count in recent+current window by timestamp best-effort
                cutoff = now_dt.timestamp() - window_s
                pool = list(recent_events) + list(events)
                wm = []
                for e in pool:
                    if e.get('kind') != kind: continue
                    et = _evt_time(e.get('t'))
                    if et is None or et.timestamp() >= cutoff: wm.append(e)
                matches = wm
            if len(matches) < min_count:
                ok = False
        elif ok and ("event_kind" in when or "kind_prefix" in when or "proc_name_regex" in when or "title_regex" in when or "severity_in" in when):
            pool = list(events)
            window_s = int(when.get("window_s", 0) or 0)
            if window_s > 0:
                cutoff = now_dt.timestamp() - window_s
                pool2 = list(recent_events) + list(events)
                pool = []
                for e in pool2:
                    et = _evt_time(e.get('t'))
                    if et is None or et.timestamp() >= cutoff: pool.append(e)
            matches = [e for e in pool if _rule_match_event(when, e)]
            min_count = int(when.get("min_count", 1))
            if len(matches) < min_count:
                ok = False
        if not ok:
            continue
        then = r.get("then", {})
        out.append({
            "t": ts(),
            "kind": "rule_" + str(r.get("id","rule")),
            "severity": then.get("severity","medium"),
            "class": then.get("class","PRESENT"),
            "title": then.get("title", r.get("id","rule")),
            "detail": f"rule={r.get('id')} hour={hr} face_role={face_role} class={then.get('class','PRESENT')}",
            "meta": {"rule": r.get("id"), "face_role": face_role, "class": then.get("class","PRESENT"), "action": then.get("action")},
        })
    return out

# correlation state
CORR_STATE = {"last_anomaly_t": 0.0, "last_unknown_face_t": 0.0, "last_emit_t": 0.0}

def evaluate_correlation(*, events, face_role=None, now_ts=None):
    # 60s correlation: anomaly + unknown face => escalate
    now_ts = now_ts if now_ts is not None else time.time()
    out = []
    try:
        for e in events:
            sev = str(e.get('severity','')).lower()
            kind = str(e.get('kind',''))
            if sev in ('medium','high','critical') and not kind.startswith('rule_'):
                CORR_STATE['last_anomaly_t'] = now_ts
            if kind == 'face_unknown' or str(face_role or '').upper() in ('UNKNOWN','UNKNOWN_STATIC'):
                if kind == 'face_unknown' or str(face_role or '').upper().startswith('UNKNOWN'):
                    CORR_STATE['last_unknown_face_t'] = now_ts
        # face role alone may indicate unknown without explicit event
        if str(face_role or '').upper().startswith('UNKNOWN'):
            CORR_STATE['last_unknown_face_t'] = now_ts
        a = CORR_STATE['last_anomaly_t']; u = CORR_STATE['last_unknown_face_t']
        if a and u and abs(now_ts - a) <= 60 and abs(now_ts - u) <= 60:
            if (now_ts - CORR_STATE.get('last_emit_t', 0.0)) >= 30:
                CORR_STATE['last_emit_t'] = now_ts
                out.append({
                    "t": ts(), "kind": "rule_correlation_60s", "severity": "high", "class": "FLAGGED",
                    "title": "Korelasyon: anomali + UNKNOWN yuz (60s)",
                    "detail": f"anomaly_age={int(now_ts-a)}s unknown_face_age={int(now_ts-u)}s face_role={face_role}",
                    "meta": {"rule": "correlation_60s", "face_role": face_role, "class": "FLAGGED"}
                })
    except Exception:
        pass
    return out

def score_events(new_procs, new_listeners, new_remotes, all_procs):
    evs = []; t = ts()
    for p in new_procs:
        base = p.name.lower(); sev = "info"; reasons = []
        if SUSPICIOUS_NAME_RE.search(p.name) or SUSPICIOUS_NAME_RE.search(p.cmdline):
            sev = "critical"; reasons.append("suspicious-name")
        if SUSPICIOUS_CMD_RE.search(p.cmdline):
            sev = "critical"; reasons.append("suspicious-cmdline")
        if base in LOLBINS and len(p.cmdline) > 80:
            if sev != "critical": sev = "high"
            reasons.append("lolbin-long-cmd")
        parent = all_procs.get(p.ppid)
        if parent:
            pn = parent.name.lower()
            if pn in {"winword.exe","excel.exe","powerpnt.exe","outlook.exe"} and base in LOLBINS:
                sev = "critical"; reasons.append("office-spawned-lolbin")
            if pn in {"wscript.exe","cscript.exe","mshta.exe"} and base in LOLBINS:
                if sev != "critical": sev = "high"
                reasons.append("script-spawned-lolbin")
        if p.exe == "" and base not in {"system","registry","memory compression"}:
            if sev == "info": sev = "low"
            reasons.append("no-exe-path")
        detail = "ppid=%s user=%s exe=%s" % (p.ppid, p.username or "?", p.exe or "?")
        if p.cmdline: detail += " cmd=" + p.cmdline[:220]
        if reasons: detail += " reasons=" + ",".join(reasons)
        evs.append({"t":t,"kind":"process_new","severity":sev,"title":"NEW PROCESS %s (pid %s)" % (p.name, p.pid),"detail":detail,
                    "meta":{"pid":p.pid,"ppid":p.ppid,"name":p.name,"exe":p.exe,"reasons":reasons}})
    for c in new_listeners:
        proc = all_procs.get(c["pid"]); pname = proc.name if proc else "?"
        lip = c.get("lip","")
        sev = "low" if lip.startswith("127.") or lip in ("::1","") else "medium"
        if c["lport"] in {3389,445,135,5985,5986}: sev = "high"
        evs.append({"t":t,"kind":"listen_new","severity":sev,"title":"NEW LISTENER %s:%s/%s" % (lip,c['lport'],c['type']),
                    "detail":"pid=%s proc=%s status=%s" % (c['pid'],pname,c['status']), "meta":c})
    for c in new_remotes:
        proc = all_procs.get(c["pid"]); pname = proc.name if proc else "?"
        rip = c.get("rip",""); sev = "info"; reasons = []
        if is_public_ip(rip): sev = "low"; reasons.append("public-remote")
        if c.get("rport") in {4444,1337,6667,9001,31337}: sev = "high"; reasons.append("suspicious-port")
        detail = "pid=%s local=%s status=%s" % (c['pid'], c['laddr'], c['status'])
        if reasons: detail += " reasons=" + ",".join(reasons)
        evs.append({"t":t,"kind":"conn_new","severity":sev,"title":"NEW CONNECTION %s -> %s:%s" % (pname,rip,c['rport']), "detail":detail,"meta":c})
    return evs

def top_processes(procs, n=12):
    return sorted(procs.values(), key=lambda p: (p.cpu, p.mem_rss), reverse=True)[:n]

def build_summary(sysinfo, procs, conns, events):
    remotes = collect_remote(conns)
    public = [c for c in remotes if is_public_ip(c.get("rip",""))]
    by_remote = Counter((c.get("rip"), c.get("rport")) for c in public)
    top_rem = [{"ip":ip,"port":port,"count":cnt} for (ip,port),cnt in by_remote.most_common(10)]
    return {"t":ts(),"host":sysinfo["host"],"cpu_pct":sysinfo["cpu_pct"],"ram_pct":sysinfo["ram_pct"],
            "proc_count":len(procs),"conn_count":len(conns),
            "established":len([c for c in conns if c["status"]=="ESTABLISHED"]),
            "listen":len([c for c in conns if c["status"]=="LISTEN"]),
            "public_remotes":len(public),"top_remote":top_rem,"events":len(events),
            "high_events":len([e for e in events if e["severity"] in ("high","critical")])}

# ---------------------------- ollama brain ----------------------------

def ollama_generate(prompt, model="qwen2.5:0.5b", timeout=90):
    payload = {"model": model, "prompt": prompt, "stream": False, "options": {"temperature": 0.2, "num_predict": 450}}
    req = urllib.request.Request("http://127.0.0.1:11434/api/generate",
        data=json.dumps(payload).encode("utf-8"), headers={"Content-Type":"application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        data = json.loads(r.read().decode("utf-8", errors="ignore"))
    return (data.get("response") or "").strip()

def ask_brain(question, context, model):
    ctx = json.dumps(context, ensure_ascii=False)[:12000]
    prompt = ("Sen MACHINE adinda yerel bir sistem gozlem zeka modulunsun.\n"
              "Gorevin: SADECE verilen telemetriye dayanarak cevap vermek. Uydurma.\n"
              "Kisa, net, teknik Turkce konus. Risk varsa acikca soyle. Kaniti (pid, isim, ip, port) goster.\n\n"
              "TELEMETRI:\n" + ctx + "\n\nSORU:\n" + str(question) + "\n\nCEVAP:")
    return ollama_generate(prompt, model=model)

# ---------------------------- rendering ----------------------------

SEV_COLOR = {"info":"dim","low":"cyan","medium":"yellow","high":"red","critical":"bold red"}

def render(sysinfo, procs, conns, events, summary, recent_events, model_name, started_at):
    if not RICH:
        print(json.dumps(summary, ensure_ascii=False))
        return None
    layout = Layout()
    layout.split_column(
        Layout(name="top", size=9),
        Layout(name="mid", ratio=1),
        Layout(name="bottom", size=12),
    )
    layout["mid"].split_row(Layout(name="procs", ratio=2), Layout(name="net", ratio=2), Layout(name="events", ratio=2))

    # top
    adm = "ADMIN" if sysinfo.get("admin") else "USER"
    up = int(sysinfo.get("uptime_sec",0)); uph = up//3600; upm=(up%3600)//60
    t = Table.grid(expand=True)
    t.add_column(ratio=1); t.add_column(ratio=1); t.add_column(ratio=1); t.add_column(ratio=1)
    t.add_row(f"[bold white]MACHINE NODE[/]  [dim]{sysinfo.get('host')}[/]", f"[dim]OS[/] {sysinfo.get('os','')[:48]}", f"[dim]USER[/] {sysinfo.get('user')} ({adm})", f"[dim]TIME[/] {short_ts()}")
    t.add_row(f"[dim]CPU[/] {sysinfo.get('cpu_pct',0):5.1f}%  [dim]cores[/] {sysinfo.get('cpu_count')}", f"[dim]RAM[/] {sysinfo.get('ram_pct',0):5.1f}%  ({human_bytes(sysinfo.get('ram_used'))}/{human_bytes(sysinfo.get('ram_total'))})", f"[dim]BOOT[/] {sysinfo.get('boot','')[:19]}  [dim]UP[/] {uph}h{upm:02d}m", f"[dim]MODEL[/] {model_name}")
    t.add_row(f"[dim]PROCS[/] {summary['proc_count']}", f"[dim]CONNS[/] {summary['conn_count']}  [dim]EST[/] {summary['established']}  [dim]LISTEN[/] {summary['listen']}", f"[dim]PUBLIC REMOTES[/] {summary['public_remotes']}", f"[dim]EVENTS[/] {summary['events']}  [dim]HIGH[/] [red]{summary['high_events']}[/]")
    caps = "caps: process+net+cpu+ram+disk+dns/userland  [yellow]no-admin[/]=no kernel driver/ETW-kernel" if not sysinfo.get("admin") else "caps: admin"
    t.add_row(f"[dim]{caps}[/]", "", "", f"[dim]DB[/] {DB_PATH.name}")
    layout["top"].update(Panel(t, title="[bold cyan]THE MACHINE / LOCAL NODE[/]", border_style="cyan", box=box.ROUNDED))

    # procs
    pt = Table(expand=True, box=box.SIMPLE, show_edge=False, pad_edge=False)
    pt.add_column("PID", justify="right", style="dim", width=6)
    pt.add_column("NAME", style="white", no_wrap=True)
    pt.add_column("CPU%", justify="right", width=6)
    pt.add_column("RAM", justify="right", width=8)
    pt.add_column("USER", style="dim", no_wrap=True)
    for p in top_processes(procs, 18):
        cpu_s = f"{p.cpu:4.1f}"
        style = "red" if p.cpu > 50 else ("yellow" if p.cpu > 20 else "")
        pt.add_row(str(p.pid), p.name[:22], cpu_s, human_bytes(p.mem_rss), (p.username or "")[-18:], style=style)
    layout["procs"].update(Panel(pt, title="TOP PROCESSES (CPU/RAM)", border_style="white", box=box.ROUNDED))

    # net
    nt = Table(expand=True, box=box.SIMPLE, show_edge=False, pad_edge=False)
    nt.add_column("LPORT", justify="right", width=6, style="dim")
    nt.add_column("REMOTE", no_wrap=True)
    nt.add_column("ST", width=11, style="dim")
    nt.add_column("PID", justify="right", width=6, style="dim")
    nt.add_column("PROC", no_wrap=True)
    # show listeners + public established
    remotes = collect_remote(conns)
    public = [c for c in remotes if is_public_ip(c.get("rip",""))]
    rows = []
    for c in sorted(collect_listeners(conns), key=lambda x:x["lport"])[:10]:
        pname = procs.get(c["pid"]).name if c["pid"] in procs else "?"
        rows.append((str(c["lport"]), f"*:{c['lport']}", c["status"], str(c["pid"]), pname))
    for c in public[:10]:
        pname = procs.get(c["pid"]).name if c["pid"] in procs else "?"
        rows.append((str(c.get("lport","")), f"{c.get('rip')}:{c.get('rport')}", "ESTAB", str(c["pid"]), pname))
    for r in rows[:18]:
        nt.add_row(*r)
    layout["net"].update(Panel(nt, title="LISTENERS / PUBLIC CONNECTIONS", border_style="white", box=box.ROUNDED))

    # events
    et = Table(expand=True, box=box.SIMPLE, show_edge=False, pad_edge=False)
    et.add_column("T", width=8, style="dim")
    et.add_column("SEV", width=8)
    et.add_column("EVENT", no_wrap=False)
    for e in list(recent_events)[-18:]:
        sev = e.get("severity","info")
        color = SEV_COLOR.get(sev, "dim")
        et.add_row(e.get("t","")[-8:], f"[{color}]{sev.upper()}[/]", e.get("title","")[:70])
    if not recent_events:
        et.add_row("--:--:--", "[dim]INFO[/]", "No new events. Monitoring...")
    layout["events"].update(Panel(et, title="EVENT STREAM (new since last scan)", border_style="white", box=box.ROUNDED))

    # bottom
    bt = Table(expand=True, box=box.SIMPLE, show_edge=False, pad_edge=False)
    bt.add_column("TIME", width=8, style="dim")
    bt.add_column("SEV", width=8)
    bt.add_column("DETAIL")
    # show last high-signal events from DB-ish recent events buffer
    highs = [e for e in recent_events if e.get("severity") in ("high","critical","medium")]
    show = highs[-6:] if highs else list(recent_events)[-6:]
    for e in show:
        sev = e.get("severity","info"); color = SEV_COLOR.get(sev,"dim")
        bt.add_row(e.get("t","")[-8:], f"[{color}]{sev.upper()}[/]", (e.get("detail") or e.get("title",""))[:180])
    if not show:
        bt.add_row(short_ts(), "[dim]INFO[/]", "Baseline alindi. Yeni process / port / dis baglanti olursa burada gorunecek.")
    layout["bottom"].update(Panel(bt, title="DETAIL / ALERTS", border_style="red" if summary["high_events"] else "white", box=box.ROUNDED))
    return layout

# ---------------------------- commands ----------------------------

def snapshot_once(model_name="qwen2.5:0.5b"):
    con = db()
    sysinfo = collect_system()
    procs = collect_processes()
    conns = collect_connections()
    listeners = collect_listeners(conns)
    remotes = collect_remote(conns)
    summary = build_summary(sysinfo, procs, conns, [])
    store_snapshot(con, summary)
    return {"sysinfo":sysinfo,"procs":procs,"conns":conns,"listeners":listeners,"remotes":remotes,"summary":summary}

def print_scan_report(snap, recent_events=None):
    recent_events = recent_events or []
    sysinfo=snap["sysinfo"]; procs=snap["procs"]; conns=snap["conns"]; summary=snap["summary"]
    if RICH:
        console.print(render(sysinfo, procs, conns, recent_events, summary, recent_events, "(scan)", time.time()))
    else:
        print(json.dumps(summary, ensure_ascii=False, indent=2))

def cmd_scan(args):
    snap = snapshot_once()
    print_scan_report(snap, [])
    # also print top public remotes
    if RICH:
        pub = [c for c in collect_remote(snap["conns"]) if is_public_ip(c.get("rip",""))]
        if pub:
            t = Table(title="Public remote connections", box=box.SIMPLE)
            t.add_column("PID"); t.add_column("PROC"); t.add_column("LOCAL"); t.add_column("REMOTE"); t.add_column("STATUS")
            for c in pub[:30]:
                pname = snap["procs"].get(c["pid"]).name if c["pid"] in snap["procs"] else "?"
                t.add_row(str(c["pid"]), pname, c["laddr"], c["raddr"], c["status"])
            console.print(t)

def cmd_ask(args):
    snap = snapshot_once()
    # build compact context
    top = [{"pid":p.pid,"name":p.name,"cpu":p.cpu,"mem_mb":round(p.mem_rss/1048576,1),"user":p.username,"exe":p.exe} for p in top_processes(snap["procs"], 15)]
    pub = []
    for c in collect_remote(snap["conns"]):
        if is_public_ip(c.get("rip","")):
            proc = snap["procs"].get(c["pid"])
            pub.append({"pid":c["pid"],"proc":proc.name if proc else "?","remote":c["raddr"],"local":c["laddr"]})
    ctx = {"system":snap["summary"], "top_processes":top, "public_connections":pub[:40],
           "listeners":[{"port":c["lport"],"ip":c["lip"],"pid":c["pid"],"proc":(snap["procs"].get(c["pid"]).name if c["pid"] in snap["procs"] else "?")} for c in snap["listeners"][:40]]}
    question = " ".join(args.question) if args.question else "Bu sistemde su an dikkat cekici veya riskli ne var? Kisa rapor ver."
    model = args.model
    if RICH: console.print(f"[dim]Model:[/] {model}  [dim]Soru:[/] {question}")
    try:
        ans = ask_brain(question, ctx, model)
    except Exception as e:
        ans = f"Ollama cevap veremedi: {e}"
    if RICH:
        console.print(Panel(ans or "(bos cevap)", title="MACHINE / ANSWER", border_style="cyan"))
    else:
        print(ans)

def cmd_watch(args):
    con = db()
    model = args.model
    interval = max(2, int(args.interval))
    prev_procs = {}
    prev_listeners = []
    prev_remotes = []
    recent_events = []
    started = time.time()
    if RICH:
        console.print("[bold cyan]MACHINE NODE[/] basladi. Ctrl+C ile durdur. [dim]Bu bir gozlem katmanidir; kernel driver yok (admin degil).[/]")
    try:
        while True:
            sysinfo = collect_system()
            procs = collect_processes()
            conns = collect_connections()
            listeners = collect_listeners(conns)
            remotes = collect_remote(conns)

            newp = diff_snapshots(prev_procs, procs)["new"] if prev_procs else []
            newl = diff_listeners(prev_listeners, listeners) if prev_listeners else []
            newr = diff_remotes(prev_remotes, remotes) if prev_remotes else []
            events = score_events(newp, newl, newr, procs) if prev_procs else []
            for e in events:
                recent_events.append(e)
            recent_events = recent_events[-200:]
            store_events(con, events)
            summary = build_summary(sysinfo, procs, conns, events)
            store_snapshot(con, summary)

            if RICH:
                console.clear()
                console.print(render(sysinfo, procs, conns, events, summary, recent_events, model, started))
            else:
                print(json.dumps(summary, ensure_ascii=False))

            prev_procs, prev_listeners, prev_remotes = procs, listeners, remotes
            time.sleep(interval)
    except KeyboardInterrupt:
        if RICH: console.print("\n[dim]MACHINE NODE durduruldu.[/]")

# ---------------------------- HTTP API (on yuz koprusu) ----------------------------

import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

NODE_STATE = {"t": None, "summary": None, "top": [], "listeners": [], "events": [], "ready": False, "baseline": True}
NODE_LOCK = threading.Lock()

def _node_worker(interval):
    con = db()
    prev_procs = {}; prev_listeners = []; prev_remotes = []; recent = []
    loop_n = 0
    while True:
        try:
            sysinfo = collect_system(); procs = collect_processes(); conns = collect_connections()
            listeners = collect_listeners(conns); remotes = collect_remote(conns)
            events = []
            if prev_procs:
                events = score_events(diff_snapshots(prev_procs, procs)["new"], diff_listeners(prev_listeners, listeners), diff_remotes(prev_remotes, remotes), procs)
                # drain ETW events (K0) into main stream
                etw_main = []
                try:
                    with ETW_LOCK:
                        etw_batch = list(ETW_PENDING)
                        ETW_PENDING.clear()
                    if etw_batch:
                        # keep only interesting ETW events for main feed (process/image)
                        etw_main = [e for e in etw_batch if e.get("kind") in ("etw_processstart","etw_processstop","etw_imageload")]
                        events.extend(etw_main[:50])
                except Exception:
                    pass
                # drain K1 kernel events into main stream (ETW ile cift kayit ayiklanir)
                try:
                    with K1_LOCK:
                        k1_batch = list(K1_PENDING)
                        K1_PENDING.clear()
                    if k1_batch:
                        self_pids = _agent_pids()
                        k1_main = [e for e in k1_batch if int((e.get("meta") or {}).get("pid") or -1) not in self_pids]
                        events.extend(dedupe_process_events(etw_main, k1_main)[:50])
                except Exception:
                    pass
                # drain unknown-face events (goruntu yok) into main stream
                try:
                    with FACE_LOCK:
                        face_batch = list(FACE_PENDING)
                        FACE_PENDING.clear()
                    if face_batch:
                        events.extend(face_batch[:50])
                except Exception:
                    pass
                try:
                    with FACE_LOCK:
                        f0 = (FACE_STATE.get("faces") or [None])[0]
                        frole = (f0 or {}).get("role") if f0 else None
                    # relevance v2: rules + 60s correlation
                    rules_now = evaluate_rules(load_rules(), events=events, face_role=frole, now_dt=now(), recent_events=recent)
                    events.extend(rules_now)
                    corr = evaluate_correlation(events=events, face_role=frole, now_ts=time.time())
                    events.extend(corr)
                except Exception:
                    pass
                recent.extend(events); recent = recent[-200:]
                store_events(con, events)
            summary = build_summary(sysinfo, procs, conns, events)
            store_snapshot(con, summary)
            loop_n += 1
            if loop_n % 150 == 1:  # ~10 dakikada bir (4 sn aralikla): DB bakimi
                try:
                    prune_db(con)
                except Exception:
                    pass
            top = [{"pid": p.pid, "name": p.name, "cpu": round(p.cpu, 1), "mem_rss": p.mem_rss, "mem_mb": round(p.mem_rss / 1048576, 1), "exe": p.exe, "username": p.username} for p in top_processes(procs, 20)]
            fg = get_foreground_window()
            startups = list_startup_entries() if not prev_procs else NODE_STATE.get("startups", [])
            with NODE_LOCK:
                NODE_STATE.update({
                    "t": ts(), "version": VERSION, "uptime_s": int(time.time()-START_TS),
                    "summary": summary, "top": top, "processes": top,
                    "proc_count": len(procs),
                    "rules_count": len(load_rules()),
                    "listeners": listeners[:60], "remotes_public": [r for r in remotes if is_public_ip(r.get("rip",""))][:30],
                    "foreground": fg, "startups": startups,
                    "events": recent[-60:], "ready": True, "baseline": not prev_procs, "error": None
                })
            prev_procs, prev_listeners, prev_remotes = procs, listeners, remotes
        except Exception as e:
            with NODE_LOCK:
                NODE_STATE["error"] = str(e)
        time.sleep(interval)

# ---------------------------- ETW kernel sensor (K0) ----------------------------

ETW_STATE = {"available": False, "reason": "baslatilmadi", "session": "THEMACHINE-K0", "recent": [], "count": 0, "last_t": None, "parsed": 0}
ETW_LOCK = threading.Lock()
ETW_PENDING = []  # drained by node worker into main event stream

_ETW_RE = {
    "pid": re.compile(r"\b(?:ProcessId|ProcessID|PID|UniqueProcessKey)\s*[:=]\s*(0x[0-9a-fA-F]+|\d+)"),
    "ppid": re.compile(r"\b(?:ParentId|ParentProcessID|PPID)\s*[:=]\s*(0x[0-9a-fA-F]+|\d+)"),
    "image": re.compile(r"\b(?:ImageName|ImageFileName|FileName|ProcessName)\s*[:=]\s*\"?([^\s\",;]+)\"?"),
}

def _etw_parse_line(kind: str, line: str) -> dict:
    meta = {"raw_kind": kind}
    for k, rx in _ETW_RE.items():
        m = rx.search(line)
        if m:
            v = m.group(1)
            if k in ("pid", "ppid"):
                try:
                    meta[k] = int(v, 16) if v.lower().startswith("0x") else int(v)
                except Exception:
                    meta[k] = v
            else:
                meta[k] = v.strip()
    # fallback: first integer token as pid (best-effort)
    if "pid" not in meta:
        m = re.search(r"\bPID\s+(\d+)\b", line, re.I)
        if m:
            meta["pid"] = int(m.group(1))
    sev = "info"
    if kind == "ProcessStart":
        sev = "low"
    elif kind == "ImageLoad":
        img = str(meta.get("image", "")).lower()
        if img.endswith(('.tmp', '.dat')) or "\\temp\\" in img or "\\appdata\\local\\temp\\" in img:
            sev = "medium"
    title = kind
    name = meta.get("image") or meta.get("pid") or "?"
    if kind in ("ProcessStart", "ProcessStop"):
        title = f"ETW {kind} {name}"
    elif kind in ("ImageLoad", "ImageUnload"):
        title = f"ETW {kind} {name}"
    detail = line.strip()[:260]
    return {"t": ts(), "kind": "etw_" + kind.lower(), "severity": sev, "title": title, "detail": detail, "meta": meta, "source": "etw"}

def _etw_worker():
    sess = ETW_STATE["session"]
    def set_state(**kw):
        with ETW_LOCK:
            ETW_STATE.update(kw)
    if not is_admin():
        set_state(available=False, reason="admin gerekli: yukseltilmis terminalden baslat (Kernel-Process ETW oturumu)")
        log_line("etw: admin yok, K0 pasif")
        return
    backoff = 2
    while True:
        try:
            subprocess.run(["logman", "stop", sess, "-ets"], capture_output=True)
            # clean orphan session name collisions best-effort
            r = subprocess.run(["logman", "create", "trace", sess, "-ow", "-p", "Microsoft-Windows-Kernel-Process", "0xFFFFFFFF", "-rt"], capture_output=True, text=True)
            if r.returncode != 0:
                r2 = subprocess.run(["logman", "create", "trace", sess, "-ow", "-p", "{22FB2CD6-0E7B-422B-A0C7-2FAD1FD0CD16}", "0xFFFFFFFF", "-rt"], capture_output=True, text=True)
                if r2.returncode != 0:
                    err = ((r.stderr or '') + ' ' + (r2.stderr or '')).strip()[:200]
                    set_state(available=False, reason=f"logman oturumu acilamadi: {err}")
                    log_line(f"etw: logman fail {err}")
                    time.sleep(backoff); backoff = min(backoff * 2, 30)
                    continue
            set_state(available=True, reason="", last_t=ts())
            log_line(f"etw: session active {sess}")
            proc = subprocess.Popen(["tracerpt", "-rt", sess], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, bufsize=1)
            interesting = ("ProcessStart", "ProcessStop", "ThreadStart", "ThreadStop", "ImageLoad", "ImageUnload")
            for line in proc.stdout:
                kind = next((k for k in interesting if k in line), None)
                if kind is None:
                    continue
                ev = _etw_parse_line(kind, line)
                # Kendi ajaninin actigi surecler ana akisa gurultu olarak dusmesin.
                _epid = (ev.get("meta") or {}).get("pid")
                _self = _epid is not None and int(_epid) in _agent_pids()
                if _self:
                    ev["meta"]["self"] = True
                with ETW_LOCK:
                    ETW_STATE["recent"] = ([ev] + ETW_STATE["recent"])[:120]
                    ETW_STATE["count"] += 1
                    ETW_STATE["parsed"] = ETW_STATE.get("parsed", 0) + (1 if ev.get("meta") else 0)
                    ETW_STATE["last_t"] = ev["t"]
                    if not _self:
                        ETW_PENDING.append(ev)
                    if len(ETW_PENDING) > 500:
                        del ETW_PENDING[:len(ETW_PENDING)-500]
            rc = proc.poll()
            set_state(available=False, reason=f"tracerpt akisi kapandi (rc={rc})", last_t=ts())
            log_line(f"etw: tracerpt ended rc={rc}")
        except Exception as e:
            set_state(available=False, reason=f"etw hata: {e}", last_t=ts())
            log_line(f"etw: error {e}")
        finally:
            try:
                proc.terminate()
            except Exception:
                pass
            subprocess.run(["logman", "stop", sess, "-ets"], capture_output=True)
        time.sleep(backoff)
        backoff = min(backoff * 2, 30)

# ---------------------------- K1 kernel sensor (KMDF, test) ----------------------------

K1_STATE = {"available": False, "reason": "baslatilmadi", "path": k1_client.K1_USER_PATH, "recent": [], "count": 0, "last_t": None, "dropped": 0}
K1_LOCK = threading.Lock()
K1_PENDING = []  # drained by node worker into main event stream

def _k1_worker():
    """K1 kontrol aygitini acar ve olaylari K1_PENDING'e akitir.

    Surucu yuklu degilse ya da admin yoksa kisa bir nedenle pasif kalir,
    periyodik olarak yeniden dener; node user-mode telemetriyle devam eder.
    """
    backoff = 5
    while True:
        client = k1_client.K1Client()
        try:
            if not client.open():
                with K1_LOCK:
                    K1_STATE.update(available=False, reason=f"k1 aygit yok (surucu yuklu degil / admin degil): winerr={client.last_error}")
                time.sleep(backoff)
                backoff = min(backoff * 2, 60)
                continue
            backoff = 5
            with K1_LOCK:
                K1_STATE.update(available=True, reason="")
            log_line("k1: sensor acildi")
            tick = 0
            while True:
                events = client.get_events(64)
                if not events and client.last_error is not None:
                    raise RuntimeError(f"k1 aygit hatasi: winerr={client.last_error}")
                if events:
                    now_t = ts()
                    with K1_LOCK:
                        for raw in events:
                            ev = k1_client.k1_event_to_node(raw, now_t)
                            K1_STATE["recent"] = ([ev] + K1_STATE["recent"])[:120]
                            K1_STATE["count"] += 1
                            K1_STATE["last_t"] = ev["t"]
                            if ev["kind"] in ("k1_process_create", "k1_process_exit", "k1_image_load"):
                                K1_PENDING.append(ev)
                        if len(K1_PENDING) > 500:
                            del K1_PENDING[:len(K1_PENDING)-500]
                tick += 1
                if tick % 10 == 0:
                    stats = client.get_stats()
                    if stats is not None:
                        with K1_LOCK:
                            K1_STATE["dropped"] = stats.get("dropped", 0)
                time.sleep(0.5)
        except Exception as e:
            with K1_LOCK:
                K1_STATE.update(available=False, reason=f"k1 hata: {e}")
            log_line(f"k1: error {e}")
        finally:
            client.close()
        time.sleep(backoff)
        backoff = min(backoff * 2, 60)

# ---------------------------- sensor birlestirme (ETW + K1) ----------------------------

def _evt_time(s):
    """Node olay zamanini (ts() formati; tz'li veya tz'siz) datetime'a cevirir; olmazsa None."""
    for fmt in ("%Y-%m-%d %H:%M:%S %z", "%Y-%m-%d %H:%M:%S"):
        try:
            return dt.datetime.strptime(str(s), fmt)
        except Exception:
            continue
    return None

def _pid_int(v) -> int | None:
    """pid degerini int'e cevirir; cozulemezse None (ETW metin birakabilir)."""
    try:
        return int(v)
    except (TypeError, ValueError):
        return None

def dedupe_process_events(etw_events, k1_events, window_s=5):
    """Ayni surec olayini hem ETW hem K1 raporlarsa K1 kopyasini atar (ETW oncelikli).

    Karsilastirma pid + zaman penceresi (window_s saniye) iledir; zaman
    cozulemezse olay korunur.
    """
    seen = {}
    for e in etw_events:
        if e.get("kind") in ("etw_processstart", "etw_processstop"):
            pid = _pid_int((e.get("meta") or {}).get("pid"))
            if pid is not None:
                seen.setdefault(pid, []).append(_evt_time(e.get("t")))
    out = []
    for e in k1_events:
        if e.get("kind") in ("k1_process_create", "k1_process_exit"):
            pid = _pid_int((e.get("meta") or {}).get("pid"))
            t = _evt_time(e.get("t"))
            times = seen.get(pid) if pid is not None else None
            if times and t is not None:
                t_epoch = t.timestamp()  # naive/aware karisik olsa da cokmez
                if any(x is not None and abs(t_epoch - x.timestamp()) <= window_s for x in times):
                    continue
        out.append(e)
    return out

def _query_int(path: str, key: str, default: int, lo: int = 1, hi: int = 1000) -> int:
    """Query string'ten guvenli int okur; bozuk/eksik degerde varsayilana doner."""
    try:
        vals = parse_qs(urlsplit(path).query).get(key)
        if vals:
            return max(lo, min(int(vals[0]), hi))
    except Exception:
        pass
    return default

# ---------------------------- askida surecler (Faz2) ----------------------------

SUSPENDED = {}
SUSPEND_LOCK = threading.Lock()

def _suspended_list():
    """Suspend edilip geri alinmayan canli surecler; olmus pidler temizlenir."""
    with SUSPEND_LOCK:
        for pid in [p for p in SUSPENDED if not psutil.pid_exists(p)]:
            del SUSPENDED[pid]
        return [dict(v) for v in SUSPENDED.values()]

class NodeHandler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass
    def _json(self, obj, code=200):
        body = json.dumps(obj, ensure_ascii=False, default=str).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)
    def do_GET(self):
        if self.path.startswith("/health"):
            with NODE_LOCK:
                payload = {"ok": True, "node": "MACHINE", "ready": NODE_STATE.get("ready")}
            self._json(payload)
        elif self.path.startswith("/api/state"):
            with NODE_LOCK:
                data = dict(NODE_STATE)
            data["suspended"] = _suspended_list()
            with ETW_LOCK:
                data["etw"] = dict(ETW_STATE)
            with K1_LOCK:
                data["k1"] = dict(K1_STATE)
            data["admin"] = {"is_admin": is_admin(), "pid": os.getpid(), "exe": sys.executable}
            self._json(data)
        elif self.path.startswith("/api/events"):
            with NODE_LOCK:
                evs = list(NODE_STATE.get("events", []))
            self._json({"events": evs})
        elif self.path.startswith("/api/audit"):
            self._json({"actions": list_actions(_query_int(self.path, "limit", 50))})
        elif self.path.startswith("/api/admin_status"):
            self._json({"is_admin": is_admin(), "pid": os.getpid(), "exe": sys.executable, "cwd": str(BASE), "data": str(DATA), "db": str(DB_PATH)})
        elif self.path.startswith("/api/health"):
            last = {}
            try:
                c = db(); r = c.execute("SELECT t,action,name,result FROM actions ORDER BY id DESC LIMIT 1").fetchone(); c.close()
                if r: last = {"t":r[0],"action":r[1],"name":r[2],"result":r[3]}
            except Exception:
                pass
            face_ok = bool(FACE_STATE.get('available'))
            face_enrolled = bool(FACE_STATE.get('admin_enrolled'))
            face_reason = FACE_STATE.get('reason') or ''
            face_poses = []
            try:
                face_poses = list(_face_load_admin().keys())
            except Exception:
                pass
            with ETW_LOCK:
                etw = {"available": ETW_STATE.get("available"), "reason": ETW_STATE.get("reason"), "count": ETW_STATE.get("count"), "last_t": ETW_STATE.get("last_t"), "session": ETW_STATE.get("session")}
            with K1_LOCK:
                k1 = {"available": K1_STATE.get("available"), "reason": K1_STATE.get("reason"), "count": K1_STATE.get("count"), "dropped": K1_STATE.get("dropped"), "last_t": K1_STATE.get("last_t")}
            self._json({"ok": True, "version": VERSION, "uptime_s": int(time.time()-START_TS), "is_admin": is_admin(), "pid": os.getpid(), "log": str(LOG_PATH), "data": str(DATA), "db": str(DB_PATH), "rules_count": len(load_rules()), "face_available": face_ok, "face_admin_enrolled": face_enrolled, "face_reason": face_reason, "face_poses": face_poses, "etw": etw, "k1": k1, "last_action": last, "t": ts()})
        elif self.path.startswith("/api/autostart"):
            self._json(autostart_status())
        elif self.path.startswith("/api/rules"):
            rp = BASE / "rules.json"
            if rp.exists():
                try:
                    self._json(json.loads(rp.read_text(encoding="utf-8")))
                except Exception as e:
                    self._json({"error": str(e)}, 400)
            else:
                self._json({"version":1,"rules":[]})
        elif self.path.startswith("/api/processes"):
            limit = _query_int(self.path, "limit", 80, hi=500)
            procs = collect_processes()
            items = [{"pid":p.pid,"ppid":p.ppid,"name":p.name,"cpu":round(p.cpu,1),"mem_mb":round(p.mem_rss/1048576,1),"mem_rss":p.mem_rss,"user":p.username,"exe":p.exe,"status":p.status,"threads":p.threads} for p in procs.values()]
            items.sort(key=lambda x:(-x["cpu"],-x["mem_rss"]))
            self._json({"count":len(items),"items":items[:limit]})
        elif self.path.startswith("/api/log"):
            limit = _query_int(self.path, "limit", 120)
            lines = []
            if LOG_PATH.exists():
                try:
                    with LOG_PATH.open("r", encoding="utf-8", errors="ignore") as f:
                        lines = f.read().splitlines()[-limit:]
                except Exception as e:
                    self._json({"error": str(e)}, 500); return
            self._json({"path": str(LOG_PATH), "count": len(lines), "lines": lines})
        elif self.path.startswith("/api/face"):
            with FACE_LOCK:
                face = dict(FACE_STATE)
            self._json(face)
        elif self.path.startswith("/api/agent-state"):
            self._json({"active": bool(_agent_active()), "until": AGENT_STATE.get("until", 0),
                        "agent_pids": sorted(_agent_pids())})
        elif self.path.startswith("/api/feed"):
            self.send_response(200)
            self.send_header("Content-Type", "multipart/x-mixed-replace; boundary=frame")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Access-Control-Allow-Origin", "*")
            self.end_headers()
            last_seq = -1
            with FACE_LOCK:
                FEED_CLIENTS["n"] += 1
            try:
                while True:
                    with FACE_LOCK:
                        data, seq = FACE_JPEG.get("data"), FACE_JPEG.get("seq", 0)
                    if data and seq != last_seq:
                        last_seq = seq
                        self.wfile.write(b"--frame\r\nContent-Type: image/jpeg\r\nContent-Length: " + str(len(data)).encode() + b"\r\n\r\n" + data + b"\r\n")
                        self.wfile.flush()
                    time.sleep(0.03)
            except ConnectionError:  # BrokenPipe/Reset/Aborted (Windows 10053 dahil)
                pass
            finally:
                with FACE_LOCK:
                    FEED_CLIENTS["n"] -= 1
            return
        else:
            self._json({"error": "not found"}, 404)
    def do_POST(self):
        if self.path.startswith("/api/agent-state"):
            try:
                ln = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(ln).decode() or "{}")
                secs = max(0, min(int(body.get("seconds", 120)), 3600))
                AGENT_STATE["active"] = bool(body.get("active"))
                AGENT_STATE["until"] = time.time() + secs
                log_line(f"agent-state active={AGENT_STATE['active']} for {secs}s")
                self._json({"ok": True, "active": bool(_agent_active())})
            except Exception as e:
                self._json({"error": str(e)}, 400)
            return
        if self.path.startswith("/api/autostart"):
            try:
                ln = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(ln).decode() or "{}")
                enabled = bool(body.get("enabled"))
                self._json({"ok": True, **set_autostart(enabled)})
            except Exception as e:
                self._json({"error": str(e)}, 400)
            return
        if self.path.startswith("/api/elevate"):
            try:
                if is_admin():
                    self._json({"ok": True, "already_admin": True})
                    return
                if getattr(sys, "frozen", False):
                    exe = sys.executable
                    params = ""
                    wd = str(Path(exe).parent)
                else:
                    exe = sys.executable
                    params = f'"{str(BASE / "machine_app.py")}"'
                    wd = str(BASE)
                rc = ctypes.windll.shell32.ShellExecuteW(None, "runas", exe, params, wd, 1)
                if int(rc) <= 32:
                    raise RuntimeError(f"yukseltme basarisiz/reddedildi (ShellExecute rc={int(rc)})")
                log_line(f"elevate requested exe={exe}")
                self._json({"ok": True, "elevating": True})
            except Exception as e:
                self._json({"error": str(e)}, 400)
            return
        if not self.path.startswith("/api/action"):
            self._json({"error": "not found"}, 404)
            return
        body = {}
        try:
            ln = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(ln).decode() or "{}")
            pid = int(body.get("pid")); act = str(body.get("action") or "")
            if pid == os.getpid() and act in ("terminate","kill","suspend"):
                self._json({"error": "kendi surecime bu aksiyon uygulanamaz"}, 400)
                return
            p = psutil.Process(pid); name = p.name()
            critical = {"csrss.exe","wininit.exe","winlogon.exe","lsass.exe","services.exe","smss.exe","system","registry","memcompression"}
            if name.lower() in critical and act in ("terminate","kill","suspend"):
                self._json({"error": f"kritik sistem sureci korunuyor: {name}"}, 400)
                return
            if act == "suspend": p.suspend()
            elif act == "resume": p.resume()
            elif act == "terminate": p.terminate()
            elif act == "kill": p.kill()
            elif act == "priority_low": p.nice(psutil.BELOW_NORMAL_PRIORITY_CLASS)
            elif act == "priority_normal": p.nice(psutil.NORMAL_PRIORITY_CLASS)
            elif act == "priority_high": p.nice(psutil.HIGH_PRIORITY_CLASS)
            else:
                con = db(); store_action(con, pid, name, act, "rejected", "bilinmeyen action"); con.close()
                self._json({"error": "bilinmeyen action"}, 400)
                return
            con = db(); store_action(con, pid, name, act, "ok", ""); con.close()
            if act == "suspend":
                with SUSPEND_LOCK:
                    SUSPENDED[pid] = {"pid": pid, "name": name, "t": ts()}
            elif act in ("resume", "terminate", "kill"):
                with SUSPEND_LOCK:
                    SUSPENDED.pop(pid, None)
            log_line(f"action ok pid={pid} name={name} action={act}")
            self._json({"ok": True, "pid": pid, "action": act, "name": name})
        except Exception as e:
            try:
                b = body if isinstance(body, dict) else {}
                con = db()
                try:
                    store_action(con, int(b.get("pid",0) or 0), str(b.get("name","?")), str(b.get("action","?")), "error", str(e))
                finally:
                    con.close()
            except Exception:
                pass
            self._json({"error": str(e)}, 400)

def cmd_serve(args):
    worker = threading.Thread(target=_node_worker, args=(max(2, int(args.interval)),), daemon=True)
    worker.start()
    face_worker = threading.Thread(target=_face_worker, daemon=True)
    face_worker.start()
    etw_worker = threading.Thread(target=_etw_worker, daemon=True)
    etw_worker.start()
    k1_worker = threading.Thread(target=_k1_worker, daemon=True)
    k1_worker.start()
    log_line(f"startup v={VERSION} pid={os.getpid()} port={args.port} admin={is_admin()}")
    srv = ThreadingHTTPServer(("127.0.0.1", int(args.port)), NodeHandler)
    print(f"MACHINE NODE API http://127.0.0.1:{args.port} adresinde dinliyor (Ctrl+C ile durdur)")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\nMACHINE NODE API durduruldu.")

# ---------------------------- face telemetry (MediaPipe) ----------------------------

FACE_MODEL = RESOURCE_BASE / "models" / "face_landmarker.task"
ADMIN_TEMPLATE_PATH = BASE / "admin_template.json"
FACE_STATE = {"available": False, "reason": "baslatilmadi", "faces": [], "landmarks": [], "fps": 0, "t": None, "admin_enrolled": False, "liveness": None}
# Voice/hands katmani aktifken face dongusunu yavaslat + kendi PID gurultusunu bastir.
AGENT_STATE = {"active": False, "until": 0.0}
AGENT_PIDS_FILE = BASE / "data" / "agent_pids.json"

def _agent_active():
    return AGENT_STATE.get("active") and time.time() < AGENT_STATE.get("until", 0)

def _agent_pids():
    try:
        if AGENT_PIDS_FILE.exists():
            return set(int(x) for x in json.loads(AGENT_PIDS_FILE.read_text(encoding="utf-8")).get("pids", []))
    except Exception:
        pass
    return set()
FACE_LOCK = threading.Lock()
FACE_JPEG = {"data": None, "seq": 0}
FEED_CLIENTS = {"n": 0}  # aktif MJPEG izleyici sayisi (bosa JPEG uretimini onlemek icin)
FACE_PENDING = []  # unknown-face events (no image) drained by node worker
FACE_MATCH_THRESHOLD = 0.15

def _face_fail(reason):
    with FACE_LOCK:
        FACE_STATE.update({"available": False, "reason": reason, "faces": [], "landmarks": [], "t": ts()})

def _bs_scores(cats):
    out = {}
    try:
        for c in cats:
            out[c.category_name] = float(c.score)
    except Exception:
        pass
    return out

FACE_RATIO_IDS = [33, 133, 362, 263, 168, 1, 94, 10, 105, 336, 55, 285]

def _face_print(lm, yaw_deg=0.0):
    import math as _m
    pts = [(p.x, p.y) for p in lm]
    cyaw = _m.cos(_m.radians(yaw_deg))
    if cyaw < 0.5:
        cyaw = 0.5
    cx = (pts[33][0] + pts[263][0]) / 2
    pts = [(cx + (x - cx) / cyaw, y) for x, y in pts]
    base = max(1e-6, _m.hypot(pts[33][0] - pts[263][0], pts[33][1] - pts[263][1]))
    sel = [pts[i] for i in FACE_RATIO_IDS]
    vec = []
    for a in range(len(sel)):
        for b in range(a + 1, len(sel)):
            d = _m.hypot(sel[a][0] - sel[b][0], sel[a][1] - sel[b][1]) / base
            vec.append(round(d, 5))
    return vec

def _print_dist(a, b):
    n = min(len(a), len(b))
    if n == 0:
        return 9.99
    s = 0.0
    for i in range(n):
        d = a[i] - b[i]
        s += d * d
    return (s / n) ** 0.5

def _face_load_admin():
    # returns dict: {"front": [...], "left": [...], "right": [...]} (any subset)
    if not ADMIN_TEMPLATE_PATH.exists():
        return {}
    try:
        data = json.loads(ADMIN_TEMPLATE_PATH.read_text(encoding="utf-8"))
    except Exception:
        return {}
    if isinstance(data.get("prints"), dict):
        return {k:v for k,v in data["prints"].items() if isinstance(v, list) and v}
    if isinstance(data.get("print"), list):
        return {"front": data["print"]}
    return {}

def _face_save_admin(prints: dict):
    ADMIN_TEMPLATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    ADMIN_TEMPLATE_PATH.write_text(json.dumps({"prints": prints, "version": 3, "updated_at": ts()}, ensure_ascii=False), encoding="utf-8")

def _face_match(vec, prints: dict):
    best = 9.99
    best_pose = None
    for pose, ref in (prints or {}).items():
        d = _print_dist(vec, ref)
        if d < best:
            best = d; best_pose = pose
    return best, best_pose

def _face_worker():
    try:
        import cv2
        import mediapipe as mp
        from mediapipe.tasks.python import vision
        from mediapipe.tasks.python.core.base_options import BaseOptions
    except Exception as e:
        _face_fail(f"kutuphane yok: {e}")
        return
    if not FACE_MODEL.exists():
        _face_fail("model dosyasi yok: models/face_landmarker.task")
        return
    cap = cv2.VideoCapture(0, cv2.CAP_DSHOW)
    if not cap.isOpened():
        _face_fail("kamera acilamadi (0)")
        return
    cap.set(cv2.CAP_PROP_FRAME_WIDTH, 640)
    cap.set(cv2.CAP_PROP_FRAME_HEIGHT, 480)
    # Kamera okumasi ayri thread'de: surekli EN YENI kareyi tutar. Boylece isleme
    # yavassa kuyruk birikip gecikme artmaz (cap.read bloklar, grab dongusu degil).
    latest = {"frame": None, "seq": 0}
    latest_lock = threading.Lock()

    def _camera_reader():
        while True:
            ok, frame = cap.read()
            if not ok:
                time.sleep(0.05)
                continue
            with latest_lock:
                latest["frame"] = frame
                latest["seq"] += 1

    threading.Thread(target=_camera_reader, daemon=True, name="face-cam").start()
    try:
        opts = vision.FaceLandmarkerOptions(
            base_options=BaseOptions(model_asset_path=str(FACE_MODEL)),
            running_mode=vision.RunningMode.VIDEO,
            num_faces=1,
            output_face_blendshapes=True,
            output_facial_transformation_matrixes=True,
        )
        landmarker = vision.FaceLandmarker.create_from_options(opts)
    except Exception as e:
        cap.release()
        _face_fail(f"landmarker acilamadi: {e}")
        return
    import math as _math
    admin_prints = _face_load_admin()
    enroll_buf = {"front": [], "left": [], "right": []}
    last_ms = 0
    fps_ema = 0.0
    track_seq = 0
    first_seen = ts()
    last_present_t = 0.0
    blinks = []
    prev_blink = False
    motion_yaw = []
    motion_pitch = []
    last_unknown_event_t = 0.0
    frame_n = 0
    last_frame_t = time.time()
    while True:
        with latest_lock:
            frame = latest["frame"]
            latest["frame"] = None
        if frame is None:
            if time.time() - last_frame_t > 8.0:
                _face_fail("kamera kare vermiyor (8s) - kamera kapali veya baska uygulamada")
            time.sleep(0.01)
            continue
        last_frame_t = time.time()
        t0 = time.time()
        now_ms = int(t0 * 1000)
        last_ms = max(last_ms + 1, now_ms)
        rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
        faces = []
        landmarks_ds = []
        res = None
        try:
            mp_img = mp.Image(mp.ImageFormat.SRGB, rgb)
            res = landmarker.detect_for_video(mp_img, last_ms)
        except Exception:
            res = None
        if res is not None and getattr(res, "face_landmarks", None):
            lm = res.face_landmarks[0]
            xs = [p.x for p in lm]; ys = [p.y for p in lm]
            x0 = clamp01(min(xs)); x1 = clamp01(max(xs)); y0 = clamp01(min(ys)); y1 = clamp01(max(ys))
            if t0 - last_present_t > 4.0:
                track_seq += 1
                first_seen = ts()
                blinks = []
                prev_blink = False
                motion_yaw = []
                motion_pitch = []
            last_present_t = t0
            bs = _bs_scores(res.face_blendshapes[0]) if getattr(res, "face_blendshapes", None) else {}
            blink_now = max(bs.get("eyeBlinkLeft", 0.0), bs.get("eyeBlinkRight", 0.0)) > 0.5
            if blink_now and not prev_blink:
                blinks.append(t0)
            prev_blink = blink_now
            blinks = [b for b in blinks if t0 - b < 60.0]
            yaw = pitch = roll = 0.0
            try:
                mats = getattr(res, "facial_transformation_matrixes", None) or getattr(res, "facial_transformation_matrices", None)
                m = mats[0]
                yaw = _math.degrees(_math.atan2(m[2][0], m[2][2]))
                pitch = _math.degrees(_math.atan2(-m[2][1], m[2][2]))
                roll = _math.degrees(_math.atan2(m[1][0], m[0][0]))
            except Exception:
                pass
            motion_yaw.append(yaw); motion_pitch.append(pitch)
            if len(motion_yaw) > 60: motion_yaw = motion_yaw[-60:]
            if len(motion_pitch) > 60: motion_pitch = motion_pitch[-60:]
            yaw_range = (max(motion_yaw)-min(motion_yaw)) if motion_yaw else 0.0
            pitch_range = (max(motion_pitch)-min(motion_pitch)) if motion_pitch else 0.0
            liveness_ok = (len(blinks) >= 1) or (yaw_range >= 4.0) or (pitch_range >= 3.0)
            liveness = {"ok": bool(liveness_ok), "blinks_60s": len(blinks), "yaw_range": round(yaw_range,2), "pitch_range": round(pitch_range,2)}
            up = (bs.get("eyeLookUpLeft", 0) + bs.get("eyeLookUpRight", 0)) / 2
            down = (bs.get("eyeLookDownLeft", 0) + bs.get("eyeLookDownRight", 0)) / 2
            left_g = (bs.get("eyeLookOutLeft", 0) + bs.get("eyeLookInRight", 0)) / 2
            right_g = (bs.get("eyeLookInLeft", 0) + bs.get("eyeLookOutRight", 0)) / 2
            gaze_map = {"UP": up, "DOWN": down, "LEFT": left_g, "RIGHT": right_g}
            gaze = max(gaze_map, key=gaze_map.get) if max(gaze_map.values()) > 0.3 else "CENTER"
            smile = (bs.get("mouthSmileLeft", 0) + bs.get("mouthSmileRight", 0)) / 2
            if bs.get("jawOpen", 0) > 0.55:
                expr = "OPEN"
            elif bs.get("browInnerUp", 0) > 0.5:
                expr = "CONCERNED"
            elif smile > 0.45:
                expr = "SMILING"
            elif bs.get("browOuterUpLeft", 0) > 0.4 or bs.get("browOuterUpRight", 0) > 0.4:
                expr = "ALERT"
            else:
                expr = "NEUTRAL"
            vec = _face_print(lm, yaw)
            just_enrolled = False
            match_dist = 0.0
            match_pose = None
            if not admin_prints.get("front"):
                if abs(yaw) <= 12.0:
                    enroll_buf["front"].append(vec)
                if len(enroll_buf["front"]) >= 15:
                    admin_prints["front"] = [round(sorted(col)[len(col) // 2], 5) for col in zip(*enroll_buf["front"])]
                    just_enrolled = True
                    role = "ADMIN"
                    match_dist = 0.0
                    match_pose = "front"
                    try:
                        _face_save_admin(admin_prints)
                    except Exception:
                        pass
                else:
                    role = "ENROLLING"
                    match_dist = 0.0
            else:
                match_dist, match_pose = _face_match(vec, admin_prints)
                # opportunistic side-pose enrollment for existing admin (improves robustness)
                if match_dist < (FACE_MATCH_THRESHOLD * 0.8) and liveness_ok:
                    pose = "left" if yaw <= -18 else "right" if yaw >= 18 else None
                    if pose and pose not in admin_prints:
                        enroll_buf[pose].append(vec)
                        if len(enroll_buf[pose]) >= 10:
                            admin_prints[pose] = [round(sorted(col)[len(col) // 2], 5) for col in zip(*enroll_buf[pose])]
                            try:
                                _face_save_admin(admin_prints)
                                log_line(f"face: admin side-pose enrolled {pose}")
                            except Exception:
                                pass
                role = "ADMIN" if match_dist < FACE_MATCH_THRESHOLD else "UNKNOWN"
                # anti-photo soft gate: strong match but clearly static for long period -> keep UNKNOWN
                if role == "ADMIN" and (not liveness_ok) and len(motion_yaw) >= 45:
                    role = "UNKNOWN_STATIC"
                # unknown event (no image stored)
                if role in ("UNKNOWN", "UNKNOWN_STATIC") and (t0 - last_unknown_event_t) > 20.0:
                    last_unknown_event_t = t0
                    with FACE_LOCK:
                        FACE_PENDING.append({
                            "t": ts(), "kind": "face_unknown", "severity": "medium",
                            "title": "FACE UNKNOWN",
                            "detail": f"dist={match_dist:.4f} yaw={yaw:.1f} pitch={pitch:.1f} role={role} liveness={int(liveness_ok)}",
                            "meta": {"dist": round(match_dist,4), "yaw": round(yaw,1), "pitch": round(pitch,1), "liveness": liveness, "role": role}
                        })
                        if len(FACE_PENDING) > 100:
                            del FACE_PENDING[:len(FACE_PENDING)-100]
            faces = [{
                "x": round(x0, 4), "y": round(y0, 4), "w": round(x1 - x0, 4), "h": round(y1 - y0, 4),
                "role": role, "match_dist": round(match_dist, 4), "match_pose": match_pose, "just_enrolled": just_enrolled,
                "yaw": round(yaw, 1), "pitch": round(pitch, 1), "roll": round(roll, 1),
                "gaze": gaze, "expression": expr,
                "jaw": round(bs.get("jawOpen", 0.0), 3), "smile": round(smile, 3),
                "blink_rate": len(blinks),
                "track_id": f"TRK-{track_seq:04d}", "first_seen": first_seen,
                "liveness": liveness, "threshold": FACE_MATCH_THRESHOLD,
            }]
            landmarks_ds = [[round(lm[i].x, 4), round(lm[i].y, 4)] for i in range(0, len(lm), 6)]
        dt = time.time() - t0
        if dt > 0:
            fps_ema = fps_ema * 0.9 + (1.0 / dt) * 0.1
        # Ajan aktifken: JPEG'i her 3 karede bir uret, donguyu ~12 FPS'e cek.
        agent_on = _agent_active()
        frame_n += 1
        ok2, buf = (False, None)
        if FEED_CLIENTS["n"] > 0 and (not agent_on or frame_n % 3 == 0):
            ok2, buf = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, 72])
        with FACE_LOCK:
            FACE_STATE.update({"available": True, "reason": "", "faces": faces, "landmarks": landmarks_ds, "fps": round(min(fps_ema, 120.0), 1), "t": ts(), "admin_enrolled": bool(admin_prints.get("front"))})
            if ok2:
                FACE_JPEG["data"] = buf.tobytes()
                FACE_JPEG["seq"] += 1
        target_dt = 0.083 if agent_on else 0.033
        if dt < target_dt:
            time.sleep(target_dt - dt)

def clamp01(v):
    return 0.0 if v < 0.0 else 1.0 if v > 1.0 else float(v)

def cmd_events(args):
    con = db()
    rows = con.execute("SELECT t, severity, kind, title, detail FROM events ORDER BY id DESC LIMIT ?", (args.limit,)).fetchall()
    if RICH:
        t = Table(title=f"Son {len(rows)} olay", box=box.SIMPLE)
        t.add_column("T"); t.add_column("SEV"); t.add_column("KIND"); t.add_column("TITLE"); t.add_column("DETAIL")
        for r in reversed(rows):
            color = SEV_COLOR.get(r[1],"dim")
            t.add_row(r[0][-19:], f"[{color}]{r[1]}[/]", r[2], r[3][:60], (r[4] or "")[:120])
        console.print(t)
    else:
        for r in rows: print(r)

def main():
    ap = argparse.ArgumentParser(prog="machine_node", description="MACHINE - local system intelligence node")
    sub = ap.add_subparsers(dest="cmd")

    p_scan = sub.add_parser("scan", help="Tek seferlik sistem taramasi")
    p_scan.set_defaults(func=cmd_scan)

    p_watch = sub.add_parser("watch", help="Canli izleme (terminal dashboard)")
    p_watch.add_argument("--interval", type=int, default=4)
    p_watch.add_argument("--model", default="qwen2.5:0.5b")
    p_watch.set_defaults(func=cmd_watch)

    p_ask = sub.add_parser("ask", help="Telemetri uzerinden soru sor (Ollama)")
    p_ask.add_argument("question", nargs="*")
    p_ask.add_argument("--model", default="qwen2.5:0.5b")
    p_ask.set_defaults(func=cmd_ask)

    p_ev = sub.add_parser("events", help="Kayitli olaylari goster")
    p_ev.add_argument("--limit", type=int, default=40)
    p_ev.set_defaults(func=cmd_events)

    p_serve = sub.add_parser("serve", help="Yerel JSON API (on yuz koprusu)")
    p_serve.add_argument("--port", type=int, default=8798)
    p_serve.add_argument("--interval", type=int, default=4)
    p_serve.set_defaults(func=cmd_serve)

    args = ap.parse_args()
    if not getattr(args, "cmd", None):
        # default: scan
        args.func = cmd_scan
    args.func(args)

if __name__ == "__main__":
    main()




