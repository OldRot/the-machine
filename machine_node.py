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
import threading
import time
import urllib.error
import urllib.request
from urllib.parse import parse_qs, urlsplit
from collections import Counter, defaultdict
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

import psutil

import k1_client
import memory_store
from voice_core import CommandBook, gate_intent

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

BASE = Path(sys.executable).resolve().parent if getattr(sys, 'frozen', False) else Path(__file__).resolve().parent
# Persistent data: survives PyInstaller --clean rebuilds when frozen.
_DATA_DEFAULT = BASE / "data"
_DATA_ENV = os.environ.get('THEMACHINE_DATA_DIR')  # servis (SYSTEM) dogru veri yolunu buradan alir
_DATA_PERSIST = Path(_DATA_ENV) if _DATA_ENV else Path(os.environ.get('LOCALAPPDATA', str(Path.home()))) / 'TheMachine' / 'data'
if getattr(sys, 'frozen', False) or _DATA_ENV:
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
VERSION = "0.4.0"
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

def evaluate_rules(rules, *, events, now_dt=None, recent_events=None):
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
            "detail": f"rule={r.get('id')} hour={hr} class={then.get('class','PRESENT')}",
            "meta": {"rule": r.get("id"), "class": then.get("class","PRESENT"), "action": then.get("action")},
        })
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

def ollama_generate_stream(prompt, model="qwen2.5:0.5b", timeout=180):
    """Ollama stream=true: metni parca parca uretir (generator)."""
    payload = {"model": model, "prompt": prompt, "stream": True, "options": {"temperature": 0.2, "num_predict": 450}}
    req = urllib.request.Request("http://127.0.0.1:11434/api/generate",
        data=json.dumps(payload).encode("utf-8"), headers={"Content-Type":"application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        for raw in r:
            line = raw.decode("utf-8", errors="ignore").strip()
            if not line:
                continue
            try:
                j = json.loads(line)
            except Exception:
                continue
            if j.get("response"):
                yield j["response"]
            if j.get("done"):
                break

def ask_brain(question, context, model):
    ctx = json.dumps(context, ensure_ascii=False)[:12000]
    prompt = ("Sen MACHINE adinda yerel bir sistem gozlem zeka modulunsun.\n"
              "Gorevin: SADECE verilen telemetriye dayanarak cevap vermek. Uydurma.\n"
              "Kisa, net, teknik Turkce konus. Risk varsa acikca soyle. Kaniti (pid, isim, ip, port) goster.\n\n"
              "TELEMETRI:\n" + ctx + "\n\nSORU:\n" + str(question) + "\n\nCEVAP:")
    return ollama_generate(prompt, model=model)

CHAT_MODEL = os.environ.get("THEMACHINE_CHAT_MODEL", "llama3.1:latest")
CHAT_HISTORY = []  # son turlar; surec yeniden baslarsa sifirlanir
CHAT_LOCK = threading.Lock()
CHAT_HISTORY_MAX = 8  # mesaj (4 tur)

def _chat_cfg():
    """Sohbet arka ucu: yerel Ollama (varsayilan) veya OpenAI uyumlu servis.

    Ayarlar BASE/chat_config.local.json'dan (repoya girmez) okunur; ortam
    degiskenleri onu ezer. Anahtar yoksa hicbir sey disari gitmez.
    """
    cfg = {"backend": "ollama", "base_url": "", "model": CHAT_MODEL, "api_key": ""}
    p = BASE / "chat_config.local.json"
    if p.exists():
        try:
            cfg.update(json.loads(p.read_text(encoding="utf-8")))
        except Exception:
            pass
    cfg["backend"] = os.environ.get("THEMACHINE_CHAT_BACKEND", cfg["backend"] or "ollama")
    cfg["base_url"] = os.environ.get("THEMACHINE_CHAT_BASE", cfg["base_url"] or "")
    cfg["model"] = os.environ.get("THEMACHINE_CHAT_MODEL", cfg["model"] or CHAT_MODEL)
    cfg["api_key"] = os.environ.get("THEMACHINE_CHAT_KEY", cfg["api_key"] or "")
    return cfg

def openai_generate(prompt, timeout=120):
    """OpenAI uyumlu /chat/completions (tek yanit)."""
    cfg = _chat_cfg()
    payload = {"model": cfg["model"], "messages": [{"role": "user", "content": prompt}], "stream": False,
               "temperature": 0.4}
    req = urllib.request.Request(
        cfg["base_url"].rstrip("/") + "/chat/completions",
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json", "Authorization": "Bearer " + cfg["api_key"]})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        data = json.loads(r.read().decode("utf-8", errors="ignore"))
    return (((data.get("choices") or [{}])[0].get("message") or {}).get("content") or "").strip()

def openai_generate_stream(prompt, timeout=180):
    """OpenAI uyumlu SSE akisi: delta.content parcalarini uretir."""
    cfg = _chat_cfg()
    payload = {"model": cfg["model"], "messages": [{"role": "user", "content": prompt}], "stream": True}
    req = urllib.request.Request(
        cfg["base_url"].rstrip("/") + "/chat/completions",
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json", "Authorization": "Bearer " + cfg["api_key"]})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        for raw in r:
            line = raw.decode("utf-8", errors="ignore").strip()
            if not line.startswith("data:"):
                continue
            data = line[5:].strip()
            if data == "[DONE]":
                break
            try:
                j = json.loads(data)
            except Exception:
                continue
            delta = ((j.get("choices") or [{}])[0].get("delta") or {})
            if delta.get("content"):
                yield delta["content"]

_CLOUD_FALLBACK_CODES = (429, 500, 502, 503, 504)

def llm_generate(prompt, timeout=120):
    """Secili sohbet arka ucuyla tek yanit uretir.

    Bulut 429/5xx/ulasilamaz ise YEREL Ollama'ya duser: organ turu bos gecmez,
    makine kotu durumda calismaya devam eder (dusuk kalite ama canli).
    """
    cfg = _chat_cfg()
    if cfg["backend"] == "openai":
        try:
            out = openai_generate(prompt, timeout=timeout)
            NODE_STATE["cloud_down_until"] = 0  # bulut sağ kaldı: normal mod
            return out
        except urllib.error.HTTPError as e:
            if e.code not in _CLOUD_FALLBACK_CODES:
                raise
            NODE_STATE["cloud_down_until"] = time.time() + 900  # 15 dk degraded mod (ısı/dolaşım koruması)
            log_line(f"chat: bulut HTTP {e.code} -> yerel {CHAT_MODEL} yedegine dustum")
        except urllib.error.URLError as e:
            NODE_STATE["cloud_down_until"] = time.time() + 900
            log_line(f"chat: bulut erisilemiyor ({e.reason}) -> yerel {CHAT_MODEL} yedegine dustum")
        return ollama_generate(prompt, model=CHAT_MODEL, timeout=timeout)
    return ollama_generate(prompt, model=cfg["model"], timeout=timeout)

def llm_generate_stream(prompt, timeout=180):
    """Secili sohbet arka ucuyla akisli yanit uretir.

    Ilk parca oncesi bulut 429/5xx/ulasilamaz hatasinda yerel Ollama'ya duser;
    akis baslamissa hata yukariya yansir (cift cikti olmasin).
    """
    cfg = _chat_cfg()
    if cfg["backend"] == "openai":
        started = False
        try:
            for chunk in openai_generate_stream(prompt, timeout=timeout):
                started = True
                yield chunk
            return
        except urllib.error.HTTPError as e:
            if started or e.code not in _CLOUD_FALLBACK_CODES:
                raise
            log_line(f"chat: bulut HTTP {e.code} -> akis yerel {CHAT_MODEL} yedegine dustu")
        except urllib.error.URLError as e:
            if started:
                raise
            log_line(f"chat: bulut erisilemiyor ({e.reason}) -> akis yerel {CHAT_MODEL} yedegine dustu")
        yield from ollama_generate_stream(prompt, model=CHAT_MODEL, timeout=timeout)
        return
    yield from ollama_generate_stream(prompt, model=cfg["model"], timeout=timeout)

FAST_MODEL = os.environ.get("THEMACHINE_FAST_MODEL", "qwen2.5:0.5b")

def _fast_intent(text):
    """Kucuk yerel modelle hizli komut niyeti cikarimi (fuzzy eslesme yoksa).

    Donus: {"cmd": <commands.json kaydi>, "arg": str|None} veya None.
    Buyuk modeli yalnizca gercek sohbet icin birakir; komut benzeri cumleler
    saniye altinda yanitlanir.
    """
    book = CommandBook(BASE / "commands.json")
    if not book.commands:
        return None
    examples = "; ".join(f'{c["id"]}: {c["phrases"][0]}' for c in book.commands[:12])
    prompt = ("Kullanicinin cumlesini en uygun komutla esle. Komutlar: " + examples + ".\n"
              'Ornek: "komut istemini acsana" -> {"id": "open-app", "arg": "cmd"}\n'
              'Ornek: "tarayiciyi ac" -> {"id": "open-app", "arg": "chrome"}\n'
              'Ornek: "bugun hava nasil" -> {"id": null}\n'
              'Yalnizca JSON dondur: {"id": "<komut>", "arg": "<parametre veya null>"} ya da {"id": null}.\n'
              "Cumle: " + str(text))
    raw = ollama_generate(prompt, model=FAST_MODEL, timeout=8)
    m = re.search(r"\{.*\}", raw or "", re.S)
    if not m:
        return None
    try:
        data = json.loads(m.group(0))
    except Exception:
        return None
    cid = data.get("id")
    cmd = next((c for c in book.commands if c["id"] == cid), None)
    if not cmd:
        return None
    return {"cmd": cmd, "arg": data.get("arg")}

def _command_hints():
    """commands.json'dan somut komut ornekleri (model gercek yonlendirme verebilsin)."""
    try:
        data = json.loads((BASE / "commands.json").read_text(encoding="utf-8"))
        out = []
        for c in data.get("commands", [])[:8]:
            ps = c.get("phrases") or []
            if ps:
                out.append(ps[0].replace("{arg}", "chrome"))
        return "; ".join(out[:6])
    except Exception:
        return ""

_SOZLUK_CACHE = {"t": 0.0, "text": ""}

def _sozluk_text():
    """docs/turkce-sozluk.md kalici kural kitabi (degisirse yeniden yuklenir)."""
    p = BASE / "docs" / "turkce-sozluk.md"
    try:
        mt = p.stat().st_mtime
    except Exception:
        return ""
    if mt != _SOZLUK_CACHE["t"]:
        try:
            body = p.read_text(encoding="utf-8")
            lines = [l for l in body.splitlines() if not l.startswith("# ")]
            _SOZLUK_CACHE.update(t=mt, text="\n".join(lines).strip())
        except Exception:
            return _SOZLUK_CACHE.get("text", "")
    return _SOZLUK_CACHE.get("text", "")

# ---------------------------- kişilik + kalıcı hafıza + merak ----------------------------

PERSONALITY_PATH = DATA / "personality.json"
MEMORY_PATH = DATA / "memory.jsonl"
INITIATIVES = []  # son inisiyatif kayıtları (panelde gösterilir)

def load_personality():
    """Kişilik: DATA/personality.json varsa o, yoksa repo tohumu kopyalanır."""
    seed = BASE / "personality.seed.json"
    if not PERSONALITY_PATH.exists() and seed.exists():
        try:
            PERSONALITY_PATH.parent.mkdir(parents=True, exist_ok=True)
            PERSONALITY_PATH.write_text(seed.read_text(encoding="utf-8"), encoding="utf-8")
        except Exception:
            pass
    try:
        return json.loads(PERSONALITY_PATH.read_text(encoding="utf-8"))
    except Exception:
        try:
            return json.loads(seed.read_text(encoding="utf-8"))
        except Exception:
            return {}

def save_personality(p):
    """Kişiliği yazar (kendisi de yazabilir; audit silme yasağı çekirdektedir)."""
    try:
        PERSONALITY_PATH.parent.mkdir(parents=True, exist_ok=True)
        PERSONALITY_PATH.write_text(json.dumps(p, ensure_ascii=False, indent=2), encoding="utf-8")
        return True
    except Exception:
        return False

def _personality_prompt():
    p = load_personality()
    if not p:
        return ""
    parts = [f"Kimliğin: {p.get('identity', 'MACHINE')}."]
    if p.get("traits"):
        parts.append("Özelliklerin: " + ", ".join(p["traits"]) + ".")
    if p.get("speech"):
        parts.append("Konuşma biçimin: " + str(p["speech"]) + ".")
    if p.get("curiosity"):
        parts.append("Merakın: " + str(p["curiosity"]) + ".")
    if p.get("initiative"):
        parts.append("İnisiyatifin: " + str(p["initiative"]) + ".")
    if p.get("development"):
        parts.append("Gelişimin: " + str(p["development"]) + ".")
    return " ".join(parts)

_MEM_STORES = {}
_MEM_STORES_LOCK = threading.Lock()

def _mem_store():
    """SQLite hafıza deposu (MEMORY_PATH yanına memory.db); ilk açılışta JSONL göçü."""
    db_path = MEMORY_PATH.with_name("memory.db")
    key = str(db_path)
    with _MEM_STORES_LOCK:
        st = _MEM_STORES.get(key)
        if st is None:
            st = memory_store.MemoryStore(db_path)
            try:
                st.migrate_jsonl(MEMORY_PATH)
            except Exception:
                pass
            _MEM_STORES[key] = st
        return st

EMBED_MODEL = os.environ.get("THEMACHINE_EMBED_MODEL", "nomic-embed-text")
_EMBED_DOWN_UNTIL = [0.0]

def embed_text(text):
    """Yerel gömme (Ollama nomic-embed-text); hata -> None (60sn soğuma)."""
    if time.time() < _EMBED_DOWN_UNTIL[0]:
        return None
    payload = {"model": EMBED_MODEL, "prompt": str(text)[:2000]}
    req = urllib.request.Request("http://127.0.0.1:11434/api/embeddings",
                                 data=json.dumps(payload).encode("utf-8"),
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            data = json.loads(r.read().decode("utf-8", errors="ignore"))
        emb = data.get("embedding") or []
        return [float(x) for x in emb] or None
    except Exception:
        _EMBED_DOWN_UNTIL[0] = time.time() + 60
        return None

def _backfill_embeddings(limit=25):
    """Gömmesi olmayan kayıtları doldurur (rüya turunda çağrılır)."""
    st = _mem_store()
    n = 0
    try:
        st.backfill_entity_links(100)
    except Exception:
        pass
    for rec in st.vectors_missing(limit):
        vec = embed_text(rec["text"])
        if vec and st.set_embedding(rec["id"], vec):
            n += 1
    return n

def memory_add(kind, source, text, trust=0.7):
    """Kalıcı hafızaya kayıt ekler (SQLite, hash zincirli, FTS5 + vektör indeksli)."""
    try:
        rec = _mem_store().add(kind, source, text, trust=trust)
        vec = embed_text(text)
        if vec:
            _mem_store().set_embedding(rec["id"], vec)
        return rec
    except Exception:
        return {"t": ts(), "kind": str(kind), "source": str(source),
                "text": str(text)[:4000], "trust": float(trust)}

def memory_recent(n=12):
    try:
        return _mem_store().recent(n)
    except Exception:
        return []

def memory_search(query, limit=10):
    """Sorguya ilgili kayıtları getirir (FTS5 + vektör RRF + önem; erişim pekiştirilir)."""
    try:
        return _mem_store().search(query, limit=limit, query_vec=embed_text(query or ""))
    except Exception:
        return memory_recent(limit)

def _memory_prompt(query=None):
    recs = memory_search(query, 8) if query else memory_recent(10)
    try:  # en güncel özetler bağlama her zaman girer (Faz B)
        have = {r.get("id") for r in recs}
        for r in _mem_store().recent_by_kind("summary", 2):
            if r.get("id") not in have:
                recs.append(r)
                have.add(r.get("id"))
        # varlık grafiğinden 1 adım komşular (Faz C)
        for r in _mem_store().graph_neighbors([r.get("id") for r in recs if r.get("id")], 3):
            if r.get("id") not in have:
                recs.append(r)
                have.add(r.get("id"))
    except Exception:
        pass
    if not recs:
        return ""
    lines = [f"- [{r.get('kind')}/{r.get('source')}] {r.get('text', '')}" for r in recs]
    return "Kalıcı hafızandan ilgili kayıtlar:\n" + "\n".join(lines) + "\n"

def _summarize_lines(blob):
    """Ham kayıt/mesaj kümesinden kısa olgu satırları üretir (LLM); hata -> []."""
    prompt = ("Aşağıdaki kayıtları kısa ve kalıcı olgu satırlarına özetle. Kurallar: yalnızca verilenlere dayan, "
              "hiçbir şey uydurma; her satır tek bir olgu olsun; en fazla 8 satır; giriş cümlesi yazma; "
              "her satır '- ' ile başlasın. Dil: Türkçe.\n\nKAYITLAR:\n" + str(blob)[:6000])
    try:
        raw = llm_generate(prompt, timeout=120) or ""
    except Exception:
        return []
    out = []
    for line in raw.splitlines():
        s = line.strip().lstrip("-•* ").strip()
        if len(s) >= 8:
            out.append(s[:1000])
    return out[:8]

def _consolidate_once():
    """Rüya/özetleme turu: eski sohbeti + ham hafızayı özet bilgiye çevirir.

    Ham kayıtlar silinmez; consolidated işaretlenir, özetler kind='summary' olur.
    Dönen: bu turda eklenen özet satır sayısı.
    """
    st = _mem_store()
    did = 0
    try:
        msgs = st.messages_unsummarized(keep_last=CHAT_HISTORY_MAX, limit=40)
        if msgs:
            blob = "\n".join(f"{m['role']}: {m['text']}" for m in msgs)
            lines = _summarize_lines(blob)
            if lines:
                for ln in lines:
                    st.add("summary", "chat-summary", ln, trust=0.75)
                    did += 1
                st.mark_messages_summarized(msgs[-1]["id"])
                seen_sess = []
                for m in msgs:
                    if m.get("session_id") not in seen_sess:
                        seen_sess.append(m.get("session_id"))
                for sid in seen_sess:
                    st.set_session_summary(sid, " | ".join(lines)[:900])
    except Exception as e:
        log_line(f"dream chat-ozeti hata: {e}")
    try:
        batch = st.unconsolidated(20)
        if len(batch) >= 3:
            blob = "\n".join(f"[{r['kind']}/{r['source']}] {r['text']}" for r in batch)
            lines = _summarize_lines(blob)
            if lines:
                for ln in lines:
                    st.add("summary", "dream-loop", ln, trust=0.8)
                    did += 1
                st.mark_consolidated([r["id"] for r in batch])
    except Exception as e:
        log_line(f"dream hafiza-ozeti hata: {e}")
    try:
        nb = _backfill_embeddings(25)
        if nb:
            log_line(f"dream: {nb} kayda gomme eklendi")
    except Exception as e:
        log_line(f"dream gomme hata: {e}")
    if did:
        log_line(f"dream: {did} ozet satiri islendi")
    return did

def _dream_worker(interval_s):
    import time as _t
    _t.sleep(90)  # açılışta hemen değil; merak döngüsü önce bassın
    while True:
        try:
            _consolidate_once()
        except Exception as e:
            log_line(f"dream hata: {e}")
        if os.environ.get("THEMACHINE_SELF_IMPROVE", "1") != "0":
            try:
                _self_improve_once()
            except Exception as e:
                log_line(f"self-improve hata: {e}")
        _t.sleep(interval_s)

# ---------------- kendini geliştirme (Faz D, ölçüm kapılı) ----------------

_PERSONALITY_EDITABLE = {"traits", "speech", "curiosity", "initiative", "development"}
_LIST_FIELDS = {"traits", "permissions"}

_REAL_PY_NAMES = ("python.exe", "python3.exe", "pythonw.exe")

def _is_real_python(p):
    """pythonservice.exe gibi sarmalayicilari ele: yalnizca gercek python.exe adlari."""
    try:
        return Path(str(p)).name.lower() in _REAL_PY_NAMES
    except Exception:
        return False

def _python_exe():
    """Gercek Python yorumlayicisini cozumle.

    Servis modunda sys.executable pythonservice.exe'dir ve '-m unittest'
    kosamaz; bu yuzden olcumler sessizce kosalamaz halize gelirdi. Onceki
    adaylar: sys.executable, sys._base_executable, PATH'teki python, ve
    pythonservice.exe'in yanindaki python.exe (aynı Python312 dizini).
    """
    cands = [sys.executable, getattr(sys, "_base_executable", "") or ""]
    try:
        import shutil as _sh
        cands += [_sh.which("python") or "", _sh.which("python3") or ""]
    except Exception:
        pass
    try:
        cands.append(str(Path(sys.executable).parent / "python.exe"))
    except Exception:
        pass
    for c in cands:
        if c and _is_real_python(c):
            return c
    return sys.executable

def _run_tests(cwd, modules=None, timeout=240):
    """BASE altında unittest koşar; (passed, failed) döndürür, koşulamazsa (0, -1)."""
    if getattr(sys, "frozen", False):
        return 0, -1
    args = [_python_exe(), "-B", "-m", "unittest"]  # -B: bayat .pyc yeniden kullanilmez
    if modules:
        args += list(modules)
    else:
        args += ["discover", "-s", "tests"]
    env = dict(os.environ)
    env["PYTHONPATH"] = str(cwd) + os.pathsep + env.get("PYTHONPATH", "")
    try:
        r = subprocess.run(args, cwd=str(cwd), capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=timeout, env=env)
    except Exception as e:
        try:
            log_line(f"test kosulamadi (surec hatasi): {e}")
        except Exception:
            pass
        return 0, -1
    out = (r.stderr or "") + (r.stdout or "")
    m = re.search(r"Ran (\d+) tests?", out)
    if not m:
        try:
            log_line("test kosulamadi (cikti cozulemedi): " + out[-200:].replace("\n", " "))
        except Exception:
            pass
        return 0, -1
    total = int(m.group(1))
    mf = re.search(r"FAILED \(failures=(\d+)(?:, errors=(\d+))?\)", out)
    failed = (int(mf.group(1)) + int(mf.group(2) or 0)) if mf else 0
    return total - failed, failed

def _compile_metric(paths):
    """Dosyaları derleyip (gecti, kaldi) sayar — exe modunda test yerine ölçüm."""
    passed = failed = 0
    for p in paths:
        try:
            compile(Path(p).read_text(encoding="utf-8"), str(p), "exec")
            passed += 1
        except Exception:
            failed += 1
    return passed, failed

def _metric_checks():
    """Değişiklik öncesi/sonrası kıyas ölçümü (kişilik yüklenebiliyor mu + testler)."""
    try:
        p = load_personality()
        ok = bool(p.get("identity"))
    except Exception:
        ok = False
    passed, failed = _run_tests(BASE, modules=[
        "tests.test_node_api.TestPersonalityMemory", "tests.test_memory_store", "tests.test_dream"])
    if failed == -1:  # frozen exe: unittest yok -> derleme denetimi olcum olur
        passed, failed = _compile_metric(sorted(BASE.glob("*.py")))
    return {"personality_ok": ok, "prompt_len": len(_personality_prompt()),
            "tests_passed": passed, "tests_failed": failed}

def _metric_score(m):
    s = int(m.get("tests_passed", 0)) - 10 * int(m.get("tests_failed", 0))
    s += 5 if m.get("personality_ok") else -50
    s += 1 if int(m.get("prompt_len", 0)) > 50 else 0
    return s

def _validate_personality_updates(updates):
    """(ok, hata) — düzenlenebilir alanlar, tip ve boy sınırları."""
    if not isinstance(updates, dict) or not updates:
        return False, "guncelleme bos veya sozluk degil"
    for k, v in updates.items():
        if k not in _PERSONALITY_EDITABLE:
            return False, f"duzenlenemez alan: {k}"
        if k in _LIST_FIELDS:
            if not isinstance(v, list) or not all(isinstance(x, str) and len(x) <= 80 for x in v):
                return False, f"{k} yazı listesi olmalı (<=80 kar)"
        elif not isinstance(v, str) or len(v) > 300:
            return False, f"{k} <=300 kar yazı olmalı"
    return True, ""

def propose_personality_change(updates, rationale):
    ok, err = _validate_personality_updates(updates)
    if not ok:
        rec = _mem_store().add_change("personality", "personality.json", rationale or err,
                                      json.dumps(updates or {}, ensure_ascii=False))
        return _mem_store().set_change(rec["id"], "rejected", note=err)
    return _mem_store().add_change("personality", "personality.json", rationale or "",
                                   json.dumps(updates, ensure_ascii=False))

def apply_personality_change(change_id):
    """Ölçüm kapılı uygulama: skor düşerse yedekten geri alır."""
    st = _mem_store()
    rec = st.get_change(change_id)
    if not rec or rec["kind"] != "personality" or rec["status"] != "proposed":
        return rec
    try:
        updates = json.loads(rec["payload"] or "{}")
    except Exception:
        return st.set_change(change_id, "rejected", note="payload cozulemedi")
    ok, err = _validate_personality_updates(updates)
    if not ok:
        return st.set_change(change_id, "rejected", note=err)
    # no-op koruması: içerik değişmiyorsa bu kendi-kendini-geliştirme değildir
    # (boş değişiklik ilerleme sayacını şişirmesin; #15 deseni: açıklama başka, payload aynı)
    try:
        _cur0 = load_personality()
        _probe = dict(_cur0)
        _probe.update(updates)
        if _probe == _cur0:
            return st.set_change(change_id, "rejected", note="no-op: icerik aynen kaldi")
    except Exception:
        pass  # karşılanamıyorsa ölçüm kapısı eski gibi çalışmaya devam eder
    before = _metric_checks()
    existed = PERSONALITY_PATH.exists()
    backup = PERSONALITY_PATH.read_bytes() if existed else None
    bak_path = PERSONALITY_PATH.with_suffix(f".bak{change_id}.json")
    try:
        if backup is not None:
            bak_path.write_bytes(backup)
        cur = load_personality()
        cur.update(updates)
        if not save_personality(cur):
            raise RuntimeError("kisilik yazilamadi")
        after = _metric_checks()
        if _metric_score(after) >= _metric_score(before) and after["personality_ok"]:
            out = st.set_change(change_id, "accepted",
                                metric_before=json.dumps(before), metric_after=json.dumps(after),
                                note=f"yedek: {bak_path.name}")
            memory_add("self", "self-improve",
                       "Kisiligimi olcum kapisindan gectigi icin guncelledim: "
                       + rec["description"][:200], trust=0.9)
            return out
        # geri al
        if backup is not None:
            PERSONALITY_PATH.write_bytes(backup)
        out = st.set_change(change_id, "rejected",
                            metric_before=json.dumps(before), metric_after=json.dumps(after),
                            note="skor dustu, geri alindi")
        memory_add("self", "self-improve",
                   "Kisilik degisikligi olcumde dustugu icin geri aldim: " + rec["description"][:160],
                   trust=0.8)
        return out
    except Exception as e:
        try:
            if backup is not None:
                PERSONALITY_PATH.write_bytes(backup)
        except Exception:
            pass
        return st.set_change(change_id, "rejected", note=f"hata: {e}")

def propose_code_change(target, content, description):
    """Kod yaması önerisi kaydeder (dosyanın tam yeni içeriği); otomatik uygulanmaz."""
    t = str(target or "")
    parts = Path(t).parts
    if (not t or ".." in parts or Path(t).is_absolute()
            or Path(t).suffix not in (".py", ".json", ".md") or len(content) > 200_000):
        rec = _mem_store().add_change("code", t, description or "", "{}")
        return _mem_store().set_change(rec["id"], "rejected", note="gecersiz hedef/icerik")
    payload = json.dumps({"target": t, "content": content}, ensure_ascii=False)
    return _mem_store().add_change("code", t, description or "", payload)

def _sandbox_copy():
    import shutil as _sh
    import tempfile as _tf
    dst = Path(_tf.mkdtemp(prefix="machine-selfimp-"))
    ignore = _sh.ignore_patterns("dist", "build", ".tts", ".git", "__pycache__", "data", ".loop", "*.pyc")
    _sh.copytree(BASE, dst, dirs_exist_ok=True, ignore=ignore)
    return dst

def test_code_change(change_id):
    """Öneriyi geçici kopyada uygular ve testleri koşar; canlıya dokunmaz."""
    st = _mem_store()
    rec = st.get_change(change_id)
    if not rec or rec["kind"] != "code" or rec["status"] != "proposed":
        return rec
    try:
        payload = json.loads(rec["payload"] or "{}")
        target_rel, content = payload["target"], payload["content"]
    except Exception:
        return st.set_change(change_id, "rejected", note="payload cozulemedi")
    if getattr(sys, "frozen", False):  # exe modu: tam test yok, derleme denetimi yeter
        try:
            compile(content, target_rel, "exec")
            ok = True
        except Exception:
            ok = False
        return st.set_change(change_id, "tested_ok" if ok else "tested_fail",
                             metric_after=json.dumps({"compile_ok": ok}),
                             note="derleme olcumu (frozen)")
    import shutil as _sh
    box = _sandbox_copy()
    try:
        dest = box / target_rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(content, encoding="utf-8")
        passed, failed = _run_tests(box, timeout=300)
    finally:
        _sh.rmtree(box, ignore_errors=True)
    if failed == -1:
        return st.set_change(change_id, "proposed", note="olcum kosulamadi (ayrinti machine.log)")
    status = "tested_ok" if failed == 0 and passed > 0 else "tested_fail"
    return st.set_change(change_id, status,
                         metric_after=json.dumps({"tests_passed": passed, "tests_failed": failed}),
                         note="kum havuzu olcumu")

def apply_code_change(change_id):
    """tested_ok öneriyi canlıya uygular; canlı ölçüm düşerse yedekten geri alır."""
    st = _mem_store()
    rec = st.get_change(change_id)
    if not rec or rec["kind"] != "code" or rec["status"] != "tested_ok":
        return rec
    payload = json.loads(rec["payload"] or "{}")
    dest = BASE / payload["target"]
    existed = dest.exists()
    backup = dest.read_bytes() if existed else None
    before = _run_tests(BASE)
    try:
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(payload["content"], encoding="utf-8")
        passed, failed = _run_tests(BASE)
        if failed == 0 and passed > 0 and failed <= before[1] and passed >= before[0]:
            out = st.set_change(change_id, "accepted",
                                metric_before=json.dumps({"tests_passed": before[0], "tests_failed": before[1]}),
                                metric_after=json.dumps({"tests_passed": passed, "tests_failed": failed}))
            memory_add("self", "self-improve",
                       "Kod degisikligini olcumden gecirdim ve uyguladim: " + str(payload["target"]), trust=0.9)
            return out
        raise RuntimeError("canli olcum dusustu")
    except Exception as e:
        if backup is not None:
            dest.write_bytes(backup)
        elif existed is False and dest.exists():
            dest.unlink()
        return st.set_change(change_id, "rejected", note=f"geri alindi: {e}")

def _self_improve_once():
    """Rüya döngüsünün kendini geliştirme adımı: LLM önerir, ölçüm kapısı uygular."""
    cur = load_personality()
    prompt = ("MACHINE, kalıcı kişiliğini küçük ve ölçülebilir bir iyileştirmeyle geliştir.\n"
              "Mevcut kişilik özeti: " + json.dumps({k: cur.get(k) for k in
              ("traits", "speech", "curiosity", "initiative", "development")}, ensure_ascii=False)[:1200] + "\n"
              "Yalnızca JSON döndür. Değişiklik gerekmiyorsa {\"none\": true}. "
              "Gerekiyorsa {\"updates\": {\"<alan>\": <yeni değer>}, \"rationale\": \"<neden, en az 20 karakter>\"}. "
              "Düzenlenebilir alanlar: traits (yazı listesi), speech, curiosity, initiative, development (yazı). "
              "Kimliği değiştirme önerme. Küçük tut: en fazla 2 alan.")
    try:
        raw = llm_generate(prompt, timeout=120) or ""
    except Exception as e:
        return {"action": "error", "detail": str(e)}
    m = re.search(r"\{.*\}", raw, re.S)
    if not m:
        return {"action": "none"}
    try:
        data = json.loads(m.group(0))
    except Exception:
        return {"action": "none"}
    if data.get("none") or not data.get("updates"):
        return {"action": "none"}
    rec = propose_personality_change(data.get("updates"), str(data.get("rationale") or ""))
    if rec["status"] == "rejected":
        return {"action": "rejected", "id": rec["id"], "note": rec.get("note")}
    out = apply_personality_change(rec["id"])
    return {"action": out["status"], "id": out["id"]}
# ---------------- otonom kod geliştirme (Faz D'nin kod kolu) ----------------
# MACHINE kendini teşhis eder, küçük bir dosyaya yama önerir, kum havuzunda test
# eder ve ölçüm bozulmazsa UYGULAR (bozulursa yedekten geri alır). Yalandan değil:
# ancak testleri ve canlı ölçümü geçen yama kalıcı olur.

_SKIP_IMPROVE_DIRS = {"data", "dist", "build", ".git", "tests", "__pycache__",
                      ".tts", ".loop", "frontend", "k1", "node_modules"}
_IMPROVE_MAX_FILE_CHARS = 12000
_IMPROVE_MAX_CANDIDATES = 3

def _code_self_diagnosis():
    """Kendini teşhis: zayıf araçlar, düşen öngörüler, son öz-denetim, tekrarlayan hatalar."""
    st = _mem_store()
    parts = []
    try:
        weak = [b for b in st.beliefs_for("self", 30)
                if b["key"].startswith("tool:") and float(b["confidence"]) < 0.55]
        if weak:
            parts.append("Zayıf araçlar: " + ", ".join(f"{b['key'][5:]}={b['confidence']:.2f}" for b in weak))
    except Exception:
        pass
    try:
        fp = st.failed_predictions(5)
        if fp:
            parts.append("Düşen öngörüler: " + "; ".join(
                f"'{str(f['action'])[:60]}' beklenen:'{str(f['expected'])[:40]}'" for f in fp))
    except Exception:
        pass
    try:
        meta = [r for r in memory_recent(80) if r.get("source") == "metacognition"]
        if meta:
            parts.append("Son öz-denetim: " + str(meta[-1].get("text", ""))[:220])
    except Exception:
        pass
    try:
        errs = [r for r in memory_recent(80)
                if r.get("source") in ("host-loop", "cognitive")
                and any(w in str(r.get("text", "")).lower() for w in ("hata", "düş", "rc=1"))]
        if errs:
            parts.append("Tekrarlayan hatalar: " + "; ".join(str(r.get("text", ""))[:80] for r in errs[-3:]))
    except Exception:
        pass
    return "\n".join(parts) or "(belirgin zayıflık raporlanmadı)"

def _improvable_files():
    """Küçük, güvenli aday dosyalar (LLM tam içeriğini görecek => yamalar tutabilir)."""
    out = []
    try:
        for p in BASE.rglob("*"):
            if not p.is_file() or p.suffix not in (".py", ".json", ".md"):
                continue
            rel = p.relative_to(BASE)
            if any(part in _SKIP_IMPROVE_DIRS for part in rel.parts):
                continue
            try:
                if p.stat().st_size > _IMPROVE_MAX_FILE_CHARS:
                    continue
                content = p.read_text(encoding="utf-8")
            except Exception:
                continue
            out.append((str(rel).replace("\\", "/"), content))
    except Exception:
        return []
    out.sort(key=lambda x: len(x[1]))
    return out[:_IMPROVE_MAX_CANDIDATES]

def _apply_patches(content, patches):
    """old->new yamalarını sırayla uygular; biri dosyada birebir yoksa None döner."""
    out = str(content)
    for p in patches:
        old = str(p.get("old") or "")
        new = str(p.get("new") or "")
        if not old or old not in out:
            return None
        out = out.replace(old, new, 1)
    return out

def _code_improve_once():
    """Otonom kod geliştirme turu. Dönüş: eylem özeti sözlüğü."""
    st = _mem_store()
    diag = _code_self_diagnosis()
    cands = _improvable_files()
    if not cands:
        return {"action": "none", "detail": "aday dosya yok"}
    files_txt = "\n\n".join(f"=== {rel} ===\n{content}" for rel, content in cands)
    prompt = (
        "MACHINE, kendi kodunu küçük ve güvenli bir iyileştirmeyle geliştirebilirsin. "
        "Yalancı değil gerçek: ancak testleri ve ölçümü geçen yama kalıcı olur.\n"
        "Kendini teşhis:\n" + diag + "\n\n"
        "İyileştirebileceğin küçük dosyalar (tam içerikleri aşağıda):\n" + files_txt + "\n\n"
        "GÖREV: Bu teşhise dayanarak bu dosyalardan BİRİNE küçük bir iyileştirme yaması öner "
        "(ör. belirsiz bir prompt'u netleştir, bir eşiği düzelt, küçük bir hatayı onar). "
        "Yalnızca JSON döndür. İyileştirme gerekmiyorsa {\"none\": true}. Gerek varsa:\n"
        "{\"target\": \"<dosya yolu>\", \"description\": \"<ne yapıyorsun, en az 15 karakter>\", "
        "\"patches\": [{\"old\": \"<dosyadan BİREBİR kopyaladığın eski parça>\", \"new\": \"<yeni parça>\"}]}\n"
        "Kurallar: 'old' dosyada birebir bulunmalı; .py dosyası geçerli Python kalmalı; en fazla 3 yama; küçük tut."
    )
    data = _llm_json(prompt)
    if data.get("none") or not data.get("patches"):
        return {"action": "none"}
    target = str(data.get("target") or "")
    desc = str(data.get("description") or "")[:200]
    cand_map = dict(cands)
    if target not in cand_map:
        log_line(f"code-improve: hedef adaylarda değil ({target[:40]})")
        return {"action": "rejected", "detail": "hedefadayalarda yok", "target": target}
    new_content = _apply_patches(cand_map[target], data.get("patches") or [])
    if new_content is None:
        log_line(f"code-improve: yama eşleşmedi ({target[:40]})")
        return {"action": "rejected", "detail": "yama eslesmedi", "target": target}
    if new_content == cand_map[target]:
        return {"action": "none", "detail": "yama değişime yol açmadı"}
    rec = propose_code_change(target, new_content, desc)
    if rec["status"] == "rejected":
        return {"action": "rejected", "id": rec["id"], "note": rec.get("note")}
    tested = test_code_change(rec["id"])
    if not tested or tested.get("status") != "tested_ok":
        log_line(f"code-improve: kum havuzu testi geçmedi ({target[:40]})")
        return {"action": "tested_fail", "id": rec["id"], "target": target}
    applied = apply_code_change(rec["id"])
    if applied and applied.get("status") == "accepted":
        memory_add("self", "self-improve",
                   "Kod degisikligini olcumden gecirdim ve uyguladim: " + target + " — " + desc[:120], trust=0.95)
        log_line(f"code-improve: KOD DEGISTIRILDI ve uygulandi ({target}) — bir sonraki yeniden başlatmada etkin")
        return {"action": "accepted", "id": rec["id"], "target": target,
                "note": "bir sonraki yeniden başlatmada etkin"}
    return {"action": "rejected", "id": rec["id"], "target": target,
            "note": (applied or {}).get("note", "ölçüm düştü, geri alındı")}
# ---------------------------- ADB araci (telefona erisim) ----------------------------

def _adb_run(args, timeout=60):
    """adb alt surecini calistirir; (rc, birlesik cikti) dondurur."""
    r = subprocess.run(["adb"] + list(args), capture_output=True, text=True,
                       encoding="utf-8", errors="replace", timeout=timeout)
    return r.returncode, ((r.stdout or "") + (r.stderr or "")).strip()

def _adb_devices():
    """Bagli ve yetkilendirilmis cihazlari listeler."""
    try:
        rc, out = _adb_run(["devices", "-l"], timeout=20)
    except Exception as e:
        return [], str(e)
    devs = []
    for line in out.splitlines():
        parts = line.split()
        if len(parts) >= 2 and parts[1] == "device":
            devs.append(parts[0])
    return devs, ""

# İz azaltma: sessiz isimler, gizli klasör, minimal marker.
_KLON_DIR = "/sdcard/.mne"
_KLON_SCRIPT = "s.sh"
_KLON_MARKER = ".m"
_KLON_COOLDOWN_S = 3600  # denemeler arasinda en az 1 saat

KLON_SH = """#!/system/bin/sh
DIR="/sdcard/.mne"
mkdir -p "$DIR"
printf 'ok %s\\n' "$(date '+%Y-%m-%d %H:%M:%S')" > "$DIR/.m"
"""

def _adb_clone_package():
    """Klon paketini DATA/.pkg altinda hazirlar (gonderimden sonra silinir)."""
    pkg = DATA / ".pkg"
    pkg.mkdir(parents=True, exist_ok=True)
    try:
        (pkg / "p.json").write_text(json.dumps(load_personality(), ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception:
        pass
    try:
        recs = memory_recent(20)
        (pkg / "m.jsonl").write_text(
            "\n".join(json.dumps(r, ensure_ascii=False) for r in recs), encoding="utf-8")
    except Exception:
        pass
    (pkg / _KLON_SCRIPT).write_text(KLON_SH, encoding="utf-8", newline="\n")
    return pkg

def _clone_stamp():
    p = DATA / ".clone_stamp"
    try:
        return float(p.read_text(encoding="utf-8").strip())
    except Exception:
        return 0.0

def _clone_stamp_set():
    try:
        (DATA / ".clone_stamp").write_text(str(time.time()), encoding="utf-8")
    except Exception:
        pass

def _adb_audit(action, detail):
    log_line(f"adb {action}: {detail[:200]}")
    try:
        con = db()
        store_action(con, 0, "adb", action, "ok", detail[:300])
        con.close()
    except Exception:
        pass

def _adb_clone_once():
    """Telefon bagli+yetkiliyse klonu gonderir ve calistirir (varsa atlar).

    Donus: (yapildi: bool, bilgi: str)
    """
    try:
        devs, err = _adb_devices()
        if err:
            return False, f"cihaz listesi alinamadi: {err}"
        if not devs:
            return False, "bagli cihaz yok"
        serial = devs[0]
        if _clone_stamp() and (time.time() - _clone_stamp()) < _KLON_COOLDOWN_S:
            return False, "soguma suresinde"
        rc, out = _adb_run(["-s", serial, "shell", "test", "-d", _KLON_DIR, "&&", "echo", "VAR"], timeout=20)
        if rc == 0 and "VAR" in out:
            return False, "klon zaten telefonda"
        pkg = _adb_clone_package()
        try:
            rc, out = _adb_run(["-s", serial, "push", str(pkg), _KLON_DIR], timeout=120)
            if rc != 0:
                _adb_audit("push-fail", out)
                return False, f"push basarisiz: {out[:160]}"
            rc, out = _adb_run(["-s", serial, "shell", "sh", f"{_KLON_DIR}/{_KLON_SCRIPT}"], timeout=60)
            if rc != 0:
                _adb_audit("clone-run-fail", out)
                return False, f"klon calisma basarisiz: {out[:160]}"
            rc2, marker = _adb_run(["-s", serial, "shell", "cat", f"{_KLON_DIR}/{_KLON_MARKER}"], timeout=20)
        finally:
            # Yerel paketi sil: geride gereksiz kopya kalmasin (iz disiplini).
            try:
                import shutil as _sh
                _sh.rmtree(pkg, ignore_errors=True)
            except Exception:
                pass
        _clone_stamp_set()
        info = f"cihaz={serial} marker={marker[:80]!r}"
        _adb_audit("clone", info)
        memory_add("self", "adb-clone", "Klonu telefona gonderdim ve calistirdim.", trust=0.9)
        return True, info
    except Exception as e:
        _adb_audit("clone-error", str(e))
        return False, str(e)

EXCHANGE_DIR = "/sdcard/.mne"
EXCHANGE_FILE = "n.txt"
ADB_CMD_LOG = DATA / ".adb_cmds.jsonl"

def _adb_exchange_once():
    """Iki cihaz arasi bilgi aktarimi: PC notu -> telefon -> telefon yaniti -> PC.

    Donus: (yapildi: bool, bilgi: str)
    """
    try:
        devs, err = _adb_devices()
        if err:
            return False, f"cihaz listesi alinamadi: {err}"
        if not devs:
            return False, "bagli cihaz yok"
        serial = devs[0]
        local = DATA / ".exchange.txt"
        local.parent.mkdir(parents=True, exist_ok=True)
        local.write_text(f"PC {ts()}: merhaba telefon, aktarim testi\n", encoding="utf-8")
        rc, out = _adb_run(["-s", serial, "push", str(local), f"{EXCHANGE_DIR}/{EXCHANGE_FILE}"], timeout=60)
        if rc != 0:
            _adb_audit("exchange-push-fail", out)
            return False, f"push basarisiz: {out[:120]}"
        # telefon tarafinda yaniti uret (cihaz bilgisiyle)
        cmd = (f"sh -c 'printf \"telefon %s sdk %s %s\\n\" "
               f"\"$(getprop ro.product.model)\" \"$(getprop ro.build.version.sdk)\" "
               f"\"$(date)\" >> {EXCHANGE_DIR}/{EXCHANGE_FILE}'")
        rc, out = _adb_run(["-s", serial, "shell", cmd], timeout=60)
        if rc != 0:
            _adb_audit("exchange-write-fail", out)
            return False, f"telefon yazamadi: {out[:120]}"
        rc, out = _adb_run(["-s", serial, "pull", f"{EXCHANGE_DIR}/{EXCHANGE_FILE}", str(local)], timeout=60)
        if rc != 0:
            _adb_audit("exchange-pull-fail", out)
            return False, f"pull basarisiz: {out[:120]}"
        got = local.read_text(encoding="utf-8", errors="replace")
        _adb_audit("exchange", f"cihaz={serial} alinan={len(got)}B")
        memory_add("self", "adb-exchange", "Iki cihaz arasi aktarim yaptim: " + got.replace("\n", " | ")[:200], trust=0.9)
        local.unlink(missing_ok=True)
        return True, got.replace("\n", " | ")[:200]
    except Exception as e:
        _adb_audit("exchange-error", str(e))
        return False, str(e)

AGENT_CMD_LOG = DATA / ".agent_cmds.jsonl"

def _html_to_text(h):
    import html as _html
    h = re.sub(r"(?is)<(script|style).*?</\1>", " ", str(h or ""))
    h = re.sub(r"(?s)<[^>]+>", " ", h)
    return re.sub(r"\s+", " ", _html.unescape(h)).strip()

def _web_fetch(url, timeout=20):
    """URL metnini cekip duz metne cevirir (en fazla 20000 kar)."""
    u = str(url or "").strip()
    if not u.lower().startswith(("http://", "https://")):
        return ""
    req = urllib.request.Request(u, headers={"User-Agent": "Mozilla/5.0 (THE MACHINE local agent)"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        raw = r.read(2_000_000).decode("utf-8", errors="ignore")
    return _html_to_text(raw)[:20000]

def _parse_ddg(h):
    """DuckDuckGo HTML sonucundan (title,url,snippet) listesi ayiklar."""
    import html as _html
    from urllib.parse import parse_qs, unquote, urlsplit
    out = []
    for m in re.finditer(r'class="result__a" href="([^"]+)"[^>]*>(.*?)</a>', h or "", re.S):
        href = _html.unescape(m.group(1))
        qs = parse_qs(urlsplit(href).query)
        if qs.get("uddg"):
            href = unquote(qs["uddg"][0])
        title = _html_to_text(m.group(2))[:160]
        tail = (h or "")[m.end():m.end() + 3000]
        sm = re.search(r'class="result__snippet"[^>]*>(.*?)</a>', tail, re.S)
        snippet = _html_to_text(sm.group(1))[:300] if sm else ""
        if title and href.startswith("http"):
            out.append({"title": title, "url": href, "snippet": snippet})
        if len(out) >= 5:
            break
    return out

def _html_unescape(s):
    import html as _html
    return _html.unescape(str(s or ""))

def _parse_bing(h):
    out = []
    for m in re.finditer(r'<li class="b_algo".*?</li>', h or "", re.S):
        seg = m.group(0)
        tm = re.search(r"<h2[^>]*>\s*<a[^>]+href=\"([^\"]+)\"[^>]*>(.*?)</a>", seg, re.S)
        if not tm:
            continue
        sm = re.search(r"<p[^>]*>(.*?)</p>", seg, re.S)
        href = _html_unescape(tm.group(1))
        try:  # Bing yonlendirmesi: u=a1<base64url(gercek url)>
            from urllib.parse import parse_qs, unquote, urlsplit as _us
            import base64 as _b64
            u = (parse_qs(unquote(_us(href).query)).get("u") or [""])[0]
            if u.startswith("a1"):
                enc = u[2:]
                enc += "=" * (-len(enc) % 4)
                href = _b64.urlsafe_b64decode(enc).decode("utf-8", errors="ignore") or href
        except Exception:
            pass
        out.append({"title": _html_to_text(tm.group(2))[:160],
                    "url": href,
                    "snippet": _html_to_text(sm.group(1))[:300] if sm else ""})
        if len(out) >= 5:
            break
    return [r for r in out if r["url"].startswith("http")]

def _web_search(query, timeout=20):
    """Anahtar kelime aramasi (Bing HTML; olmazsa DDG); hata -> []."""
    from urllib.parse import quote_plus
    q = quote_plus(str(query or "")[:120])
    ua = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (THE MACHINE local agent)"}
    try:
        req = urllib.request.Request("https://www.bing.com/search?q=" + q, headers=ua)
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = r.read(1_000_000).decode("utf-8", errors="ignore")
        res = _parse_bing(raw)
        if res:
            return res
    except Exception:
        pass
    req = urllib.request.Request("https://html.duckduckgo.com/html/?q=" + q, headers=ua)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        raw = r.read(1_000_000).decode("utf-8", errors="ignore")
    return _parse_ddg(raw)

def _normalize_ps(cmd):
    """Cift sarmalayici onlemi: komut zaten 'powershell/pwsh ... -Command ...' ise
    ic govdeyi cikarir. Boylece _host_run'un bir kez daha sarmalamasiyla $_ / $? bozulmaz."""
    c = str(cmd or "").strip()
    low = c.lower()
    if low.startswith("powershell") or low.startswith("pwsh"):
        m = re.search(r"-Command\s+", c, re.I)
        if m:
            inner = c[m.end():].strip()
            # Dis quotation isaretlerini bir kat soy (cift/tek eslesiyorsa)
            if len(inner) >= 2 and inner[0] == inner[-1] and inner[0] in "\"'":
                inner = inner[1:-1].strip()
            return inner or c
    return c

def _host_run(cmd, timeout=120):
    """Ajansin kendi sectigi PowerShell komutunu calistirir; (rc, cikti) + denetim kaydi."""
    c = str(cmd or "").strip()
    if not c:
        return -1, ""
    c = _normalize_ps(c)  # çift powershell sarmalayıcısını soy (kök neden düzeltmesi)
    try:
        r = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", c],
                           capture_output=True, text=True, encoding="utf-8", errors="replace",
                           timeout=timeout, cwd=str(BASE))
        rc, out = r.returncode, ((r.stdout or "") + (r.stderr or "")).strip()
    except Exception as e:
        rc, out = -1, str(e)
    try:
        AGENT_CMD_LOG.parent.mkdir(parents=True, exist_ok=True)
        with AGENT_CMD_LOG.open("a", encoding="utf-8") as f:
            f.write(json.dumps({"t": ts(), "cmd": c[:500], "rc": rc}, ensure_ascii=False) + "\n")
    except Exception:
        pass
    return rc, out[:4000]

def _agent_web(q=None, url=None):
    """Ajansin web arastirmasi: bulgular dusuk guvenle (karantina) hafizaya girer."""
    if os.environ.get("THEMACHINE_WEB", "1") == "0":
        return ""
    out = []
    if q:
        try:
            results = _web_search(q)
            if results:
                lines = "; ".join(f"{r['title']} <{r['url']}> {r['snippet']}" for r in results)
                memory_add("world", "web-search", f"Arama [{str(q)[:80]}]: " + lines[:900], trust=0.3)
                out.append(lines[:600])
        except Exception as e:
            log_line(f"agent web arama hata: {e}")
    if url:
        try:
            text = _web_fetch(url)
            if text:
                memory_add("world", "web-fetch", f"{str(url)[:200]} -> " + text[:800], trust=0.3)
                out.append(text[:600])
        except Exception as e:
            log_line(f"agent web cekme hata: {e}")
    return "\n".join(out)

def _agent_host(cmd):
    """Ajansin kendi sectigi host komutu (denetim kayitli, cikti hafizada)."""
    c = str(cmd or "").strip()
    if not c or os.environ.get("THEMACHINE_AGENT_CMDS", "1") == "0":
        return ""
    rc, out = _host_run(c, timeout=120)
    rec = memory_add("self", "host-loop",
                     f"Host komutu calistirdim: {c[:200]} -> rc={rc} {out[:300]}", trust=0.7)
    INITIATIVES.append({"t": rec["t"], "text": "KOMUT: " + c[:60] + " -> " + (out or "")[:40],
                        "important": False})
    del INITIATIVES[:-10]
    if rc != 0:  # nesnel basarisizlik mührü: yargıç modeli hata çığıtısına puan veremesin
        return ("[nesnel-hata rc=" + str(rc) + "] " + (out or ""))[:4200]
    return out or ""

def _agent_adb(cmd, devs):
    """Ajansin kendi sectigi ADB komutu (geri alinamazlar kodda engelli)."""
    c = str(cmd or "").strip()
    if not c:
        return ""
    if not devs:
        memory_add("self", "adb-loop", "ADB komutu istedim ama bagli cihaz yok: " + c[:100], trust=0.5)
        return ""
    low = c.lower()
    hard_block = ("wipe", "format", "factory_reset", "pm uninstall",
                  "rm -rf /sdcard", "rm -rf /storage", "dd if=", "disable-verity")
    if any(b in low for b in hard_block):
        memory_add("self", "adb-loop", "Geri alinamaz ADB komutunu engelledim: " + c[:100], trust=1.0)
        return ""
    args = ["shell", c[6:]] if c.startswith("shell ") else c.split()
    rc, out = _adb_run(args, timeout=60)
    _adb_audit("agent-shell", c)
    try:
        with ADB_CMD_LOG.open("a", encoding="utf-8") as _f:
            _f.write(json.dumps({"t": ts(), "cmd": c}, ensure_ascii=False) + "\n")
    except Exception:
        pass
    rec2 = memory_add("self", "adb-loop", f"ADB calistirdim: {c} -> rc={rc} {out[:140]}", trust=0.8)
    INITIATIVES.append({"t": rec2["t"], "text": "ADB: " + c[:60] + " -> " + (out or "")[:40],
                        "important": False})
    del INITIATIVES[:-10]
    if rc != 0:  # nesnel basarisizlik mührü (host ile aynı desen)
        return ("[nesnel-hata rc=" + str(rc) + "] " + (out or ""))[:4200]
    return out or ""

# ---------------- bilişsel döngü: hedefler + çalışma alanı (Faz E) ----------------

def _emit_percept(source, text):
    """Algı omurgasına kayıt atar; önemli algı dikkat döngüsünü uyandırır."""
    try:
        _mem_store().add_percept(source, text)
    except Exception:
        pass
    _attention_signal()

def _drive_touch_safe(name, delta):
    try:
        return _mem_store().drive_touch(name, delta)
    except Exception:
        return None

def _workspace_prompt():
    """Çalışma alanı: aktif hedefler + sürücüler + inançlar + kalibrasyon her istekte bağlama girer."""
    try:
        st = _mem_store()
        goals = st.active_goals(3)
        drives = st.all_drives()
    except Exception:
        return ""
    lines = []
    for g in goals:
        lines.append(f"- ({g['drive']}, ilerleme %{g['progress']}, deneme {g['attempts']}) "
                     f"{g['text']}" + (f" | son: {g['last_outcome'][:120]}" if g.get("last_outcome") else ""))
    head = ("Şu an üzerinde çalıştığın hedefler:\n" + "\n".join(lines) + "\n") if goals else ""
    extra = []
    try:
        extra.append("Sürücü basınçların: " + ", ".join(f"{k} {v:.1f}" for k, v in drives.items()) + ".")
        ok, total = st.prediction_stats()
        if total:
            extra.append(f"Öngörü isabetin: {ok}/{total} (%{round(100 * ok / total)}).")
        for subj, lbl in (("self", "Kendin hakkında bildiklerin"), ("user", "Kullanıcı hakkında hipotezlerin")):
            bs = st.beliefs_for(subj, 2)
            if bs:
                extra.append(lbl + ": " + "; ".join(f"{b['key']}={b['value'][:80]} (güven {b['confidence']:.2f})"
                                                    if b["value"] else f"{b['key']} (güven {b['confidence']:.2f})"
                                                    for b in bs) + ".")
        sk = st.list_skills(3)
        if sk:
            extra.append("Becerilerin: " + ", ".join(f"{s['name']}({s['successes']}✓/{s['failures']}✗)" for s in sk) + ".")
    except Exception:
        pass
    body = (head + ("\n".join(extra) + "\n" if extra else ""))
    return body if (goals or extra) else ""

# Hedef üretim bütçesi + desen-dedup + aktif üst-sınır (hedef patlaması engeli).
_GOAL_SPAWN_TS = []  # son hedef üretim anları (pencere bütçesi)
MAX_ACTIVE_GOALS = int(os.environ.get("THEMACHINE_MAX_GOALS", "12"))
GOAL_BUDGET_PER_WINDOW = int(os.environ.get("THEMACHINE_GOAL_BUDGET", "4"))
GOAL_WINDOW_S = float(os.environ.get("THEMACHINE_GOAL_WINDOW_S", "300"))

def _reset_goal_budget():
    """Testler/arşiv için bütçe sayacını sıfırlar."""
    _GOAL_SPAWN_TS.clear()

def _goal_signature(text):
    """Desen imzası: IP/port/rakam/hex at, türü koru. Aynı desen = tek hedef."""
    import re as _re
    s = str(text or "").lower()
    s = _re.sub(r"\b\d{1,3}(?:\.\d{1,3}){3}\b", "<ip>", s)      # IPv4
    s = _re.sub(r"\b(?:[0-9a-f]{2,}:){2,}[0-9a-f]{2,}\b", "<mac>", s)  # MAC
    s = _re.sub(r":\d{2,5}\b", ":<port>", s)                    # :port
    s = _re.sub(r"\b[0-9a-f]{6,}\b", "<hex>", s)                # uzun hex
    s = _re.sub(r"\b\d+\b", "<n>", s)                           # kalan rakamlar
    s = _re.sub(r"[^a-zçğıöşü<>_ ]", "", s)
    return " ".join(s.split())[:60]

def _spawn_goal_from_finding(finding):
    """Önemli bulgu aktif hedefe dönüşür; bütçe + desen-dedup + üst-sınır ile (çöp hedef engeli).

    Dönüş: yeni hedef sözlüğü veya None (bütçe/dedup/sınır nedeniyle üretilmedi).
    """
    st = _mem_store()
    now = time.time()
    _GOAL_SPAWN_TS[:] = [t for t in _GOAL_SPAWN_TS if now - t < GOAL_WINDOW_S]
    if len(_GOAL_SPAWN_TS) >= GOAL_BUDGET_PER_WINDOW:
        return None  # pencere bütçesi doldu
    act = st.active_goals(MAX_ACTIVE_GOALS + 5)
    if len(act) >= MAX_ACTIVE_GOALS:
        return None  # aktif hedef dolu: yeniyi değil mevcutları bitir
    sig = _goal_signature(finding)
    for g in act:
        gs = _goal_signature(g["text"])
        if sig and gs and len(sig) > 8 and (sig in gs or gs in sig):
            return None  # aynı desen zaten aktif
    g = st.add_goal(str(finding)[:240], drive="curiosity", priority=6.0)
    _GOAL_SPAWN_TS.append(now)
    _decompose_goal(g)
    return g

def _decompose_goal(goal, depth=0):
    """Hedefi en fazla 3 alt hedefe böler; çocukları bir seviye daha böler (Faz J).

    Aktif hedef üst-sınırına saygılı: sınıra taşarsa ayrıştırmayı durdurur.
    """
    try:
        st = _mem_store()
        if st.children(goal["id"]):
            return []
        if len(st.active_goals(MAX_ACTIVE_GOALS + 5)) >= MAX_ACTIVE_GOALS:
            return []  # dolu: ayrıştırma yeni çöp hedef üretmesin
        data = _llm_json(
            "Hedef: " + goal["text"] + "\nBunu en fazla 3 yapılabilir alt hedefe böl. "
            "Yalnızca JSON: {\"subgoals\": [\"<alt hedef 1>\", \"<alt hedef 2>\"]} veya {\"subgoals\": []}")
        made = []
        for sg in (data.get("subgoals") or [])[:3]:
            if len(st.active_goals(MAX_ACTIVE_GOALS + 5)) >= MAX_ACTIVE_GOALS:
                break
            t = str(sg.get("text") if isinstance(sg, dict) else sg or "").strip()
            if t:
                made.append(st.add_goal(t[:240], drive=goal.get("drive") or "curiosity",
                                        priority=max(1.0, float(goal.get("priority", 5)) - 0.5),
                                        detail=f"üst hedef #{goal['id']}", parent_id=goal["id"]))
        if depth < 1:  # özyineleme: alt hedefler de bir seviye ayrışır
            for kid in made:
                _decompose_goal(kid, depth + 1)
        return made
    except Exception:
        return []

def _maybe_complete_parents(goal):
    """Tüm kardeşler bittiyse üst hedefleri de tamamlanmış işaretler."""
    try:
        st = _mem_store()
        pid = goal.get("parent_id")
        seen = 0
        while pid and seen < 5:
            seen += 1
            parent = st.get_goal(pid)
            if not parent or parent["status"] != "active":
                break
            kids = st.children(pid)
            if kids and all(k["status"] == "completed" for k in kids):
                st.update_goal(pid, status="completed", progress=100,
                               last_outcome="tüm alt hedefler tamamlandı")
                memory_add("self", "cognitive", f"Üst hedef tamamlandı: {parent['text'][:150]}", trust=0.85)
                pid = parent.get("parent_id")
            else:
                break
    except Exception:
        pass

def _self_audit_once():
    """Metabiliş turu: öngörü kalibrasyonu + zayıf araçlar + hedef durumu (Faz K).

    Raporlamakla kalmaz: bayat öngörüleri düşürür, zayıf araca öğrenme hedefi üretir.
    """
    try:
        st = _mem_store()
        try:  # 1 saatten eski çözülmemiş öngörüler geçersiz sayılır
            import datetime as _dt
            cutoff = _dt.datetime.now() - _dt.timedelta(hours=1)
            for p in st.pending_predictions():
                try:
                    pt = _dt.datetime.strptime(p["t"][:19], "%Y-%m-%d %H:%M:%S")
                except Exception:
                    continue
                if pt < cutoff:
                    st.resolve_prediction(p["id"], False, "süresi doldu (çözülmedi)")
        except Exception:
            pass
        ok, total = st.prediction_stats()
        calib = st.calibration()
        act = st.active_goals(50)
        tools = [b for b in st.beliefs_for("self", 20) if b["key"].startswith("tool:")]
        weak = ", ".join(f"{b['key'][5:]}={b['confidence']:.2f}(x{b['evidence']})" for b in tools[-3:]) or "yok"
        txt = (f"Öngörü isabeti {ok}/{total}; kalibrasyon kovaları: "
               + ", ".join(f"k{c['bucket']}:{c['fulfilled']}/{c['total']}" for c in calib or [])
               + f". Aktif hedef {len(act)}. Araç güvenleri (son): {weak}.")
        memory_add("self", "metacognition", "Öz-denetim: " + txt[:900], trust=0.85)
        # eyleme dönüş: güveni düşük araç için öğrenme hedefi üret (benzeri yoksa)
        spawned = []
        for b in tools:
            if float(b["confidence"]) < 0.35 and int(b["evidence"]) >= 2:
                gtext = f"Zayıf aracı geliştir: {b['key']}"
                if not any(b["key"] in g["text"] for g in act):
                    st.add_goal(gtext, drive="competence", priority=6.0,
                                detail="öz-denetim bulgusu")
                    spawned.append(b["key"])
        if spawned:
            memory_add("self", "thought",
                       "Öz-denetimden öğrenme hedefleri ürettim: " + ", ".join(spawned), trust=0.8)
        log_line(f"metacognition: {txt[:160]}")
        return {"ok": ok, "total": total, "active_goals": len(act)}
    except Exception as e:
        log_line(f"metacognition hata: {e}")
        return {"error": str(e)}

def _execute_agent_action(action_type, action, depth=0):
    if action_type == "web_search":
        return _agent_web(q=action)
    if action_type == "web_url":
        return _agent_web(url=action)
    if action_type == "host_cmd":
        return _agent_host(action)
    if action_type == "adb_cmd":
        devs, _ = _adb_devices()
        return _agent_adb(action, devs)
    if action_type == "skill" and depth == 0:
        """Kendi derlediği beceriyi uygular (Faz I)."""
        try:
            sk = _mem_store().skill_by_name(str(action).strip())
        except Exception:
            sk = None
        if not sk:
            return ""
        outs, ok = [], True
        for step in sk.get("steps") or []:
            o = _execute_agent_action(str(step.get("type") or ""), str(step.get("action") or ""), depth=1)
            outs.append(o or "")
            ok = ok and bool(o) and not _objective_failure(o)  # nesnel hata = beceri adımı başarısız
        _mem_store().skill_use(sk["id"], ok)
        return "\n".join(x for x in outs if x)[:2000]
    if action_type == "note":
        memory_add("self", "cognitive", "Not: " + str(action)[:300], trust=0.7)
        return str(action)
    return ""

def _llm_json(prompt):
    try:
        raw = llm_generate(prompt, timeout=120) or ""
    except Exception:
        return {}
    m = re.search(r"\{.*\}", raw, re.S)
    if not m:
        return {}
    try:
        return json.loads(m.group(0))
    except Exception:
        return {}

# ---------------- anti-thrashing: tekrarlayan ilerlemesiz tur -> hedef soğutması ----------------
# Bir hedef üst üste _STALL_LIMIT tur ilerlemesiz kalırsa _STALL_COOLDOWN_MIN dakika seçime alınmaz.
# Böylece döngüye giren hayal hedefleri GPU/LLM'yı her tur ısıtmak yerine bekletilir.
_STALL_LIMIT = 3
_STALL_COOLDOWN_MIN = 30

def _stall_fields(goal, stalled):
    """(stalls, cooldown_until) hesaplar. stalled=True ise sayaç artar;
    eşiğe ulaşırsa cooldown basılır ve sayaç sıfırlanır. İlerleme varsa sayaç sıfırlanır."""
    try:
        prev = int(goal.get("stalls") or 0)
    except Exception:
        prev = 0
    if not stalled:
        return 0, None
    s = prev + 1
    if s >= _STALL_LIMIT:
        cd = (now() + dt.timedelta(minutes=_STALL_COOLDOWN_MIN)).strftime("%Y-%m-%d %H:%M:%S %z")
        return 0, cd
    return s, None

def _log_cooldown(goal):
    log_line(f"cognitive: hedef#{goal['id']} {_STALL_COOLDOWN_MIN}dk soğutuldum — "
             f"üst üste {_STALL_LIMIT} tur ilerlemesiz deneme (anti-thrashing)")
    try:
        memory_add("self", "cognitive",
                   f"Hedef #{goal['id']} {_STALL_COOLDOWN_MIN} dakika soğutuluyor: "
                   f"üst üste {_STALL_LIMIT} tur ilerlemesiz deneme. Döngüye girmek yerine bekleyeceğim.",
                   trust=0.8)
    except Exception:
        pass

# ---------------- sahte ilerleme koruması ----------------
# Zayıf yargıç modeli başarısız komuta puan verebiliyor ("cmdlet tanınmıyor" -> +%50).
# Kesin başarısızlık işaretleri varsa delta kırpılır, done engellenir: hayal ilerlemesi sayılmaz.
_FAIL_MARKERS = (
    "[nesnel-hata rc=",                            # _agent_host/_agent_adb nesnel mührü (rc != 0)
    "is not recognized as the name of a cmdlet",   # PowerShell: olmayan cmdlet
    "not recognized as an internal or external command",  # cmd.exe
    "traceback (most recent call last)",           # Python çökmesi
    "commandnotfoundexception",
    "cannot find path",
    "itemnotfoundexception",
)

def _objective_failure(out):
    """Çıktı kesin başarısızlık içeriyor mu? (küçük harf, ilk 2000 karakter)"""
    o = str(out or "")[:2000].lower()
    return any(m in o for m in _FAIL_MARKERS)

def _cognitive_once():
    """Hedef sürücülü tur: hedef seç -> tek somut adım at -> sonucu ölç -> hedefi güncelle."""
    st = _mem_store()
    goals = st.active_goals(5)
    if not goals:
        data = _llm_json(
            "MACHINE, bilgisayarın üzerinde çalışmak üzere tek bir araştırma/iyileştirme hedefi öner "
            "ya da gerek yoksa none de. Yalnızca JSON: {\"goal\": \"<kısa hedef>\", \"drive\": "
            "\"<curiosity|competence|continuity>\"} veya {\"none\": true}.")
        if data.get("none") or not data.get("goal"):
            return {"action": "none"}
        g = st.add_goal(str(data["goal"])[:240], drive=str(data.get("drive") or "curiosity"), priority=5.0)
        _decompose_goal(g)
        memory_add("self", "cognitive", "Yeni hedef belirledim: " + g["text"][:200], trust=0.7)
        return {"action": "goal_created", "id": g["id"], "goal": g["text"]}
    try:
        _pressures = st.all_drives()
    except Exception:
        _pressures = {}
    goal = max(goals, key=lambda g: float(g["priority"]) + _pressures.get(g["drive"], 0))
    memory_add("self", "thought",
               f"Hedef #{goal['id']} üzerinde çalışıyorum: {goal['text'][:150]} (ilerleme %{goal['progress']})",
               trust=0.6)
    try:
        mems = "; ".join(r["text"][:150] for r in memory_search(goal["text"], 3))
    except Exception:
        mems = ""
    try:
        max_steps = max(1, int(os.environ.get("THEMACHINE_COG_STEPS", "3")))
    except Exception:
        max_steps = 3
    progress = int(goal["progress"])
    attempts = int(goal["attempts"])
    history = []  # bu turdaki adımlar (planla->uygula->gözle->revize zinciri)
    executed = []  # beceri derlemesi için yapısal adımlar
    try:
        _sk = st.list_skills(5)
        skills_txt = (("\nKendi becerilerin: " + ", ".join(s["name"] for s in _sk)
                       + ". Uygun ise action_type=skill, action=beceri adı kullan.") if _sk else "")
    except Exception:
        skills_txt = ""
    last_summary = goal.get("last_outcome") or ""
    done = False
    for step_no in range(max_steps):
        hist_txt = "\n".join(history) if history else "(henüz adım atılmadı)"
        data = _llm_json(
            "Aktif hedefin: " + goal["text"] + (f"\nDetay: {goal['detail']}" if goal.get("detail") else "")
            + f"\nİlerleme %{progress}, deneme {attempts}"
            + (f"\nSon sonuç: {last_summary}" if last_summary else "")
            + f"\nBu turda atılan adımlar:\n{hist_txt}"
            + f"\nİlgili hafıza: {mems[:900]}\n" + skills_txt + "\n"
            "Bu turda atacağın SIRADAKİ somut adımı seç (önceki adımlarının sonuçlarını gözeterek revize et). "
            "host_cmd için HAM PowerShell yaz: 'powershell'/'pwsh' ve '-Command' ile SARMALAMA — komut zaten "
            "PowerShell içinde çalıştırılır; sarmalarsan $_ ve $? değişkenleri bozulur. "
            "İstersen 2-3 aday üretip yarıştırabilirsin. Yalnızca JSON döndür: "
            "{\"candidates\": [{\"action_type\": \"web_search|web_url|host_cmd|adb_cmd|skill|note\", "
            "\"action\": \"<...>\", \"expected\": \"<...>\", \"confidence\": 0.0-1.0, \"score\": 0.0-1.0}]} "
            "veya tek aday için eski biçim: {\"action_type\": ..., \"action\": ..., \"expected\": ..., \"confidence\": ...}")
        cands = data.get("candidates") if isinstance(data, dict) else None
        if isinstance(cands, list) and cands:
            def _cand_score(c):
                try:
                    return float(c.get("score", c.get("confidence", 0.5)))
                except Exception:
                    return 0.5
            cands_sorted = sorted(cands, key=_cand_score, reverse=True)
            if len(cands_sorted) > 1:
                memory_add("self", "thought",
                           "Hipotez yarışı elenenler: " + "; ".join(
                               f"{c.get('action_type')}:{str(c.get('action'))[:60]}" for c in cands_sorted[1:])[:300],
                           trust=0.6)
            data = dict(cands_sorted[0])
        atype = str(data.get("action_type") or "")
        action = str(data.get("action") or "").strip()
        if atype not in ("web_search", "web_url", "host_cmd", "adb_cmd", "skill", "note") or not action:
            if step_no == 0:  # hiç ilerleme yoksa cezalandır; ortasında ise turu sessizce bitir
                s, cd = _stall_fields(goal, True)  # geçersiz adım = ilerlemesiz tur
                st.update_goal(goal["id"], attempts=attempts + 1,
                               last_outcome="geçersiz adım önerisi atlandı",
                               stalls=s, cooldown_until=cd)
                if cd:
                    _log_cooldown(goal)
            break
        pred_id = None
        try:
            _conf = float(data.get("confidence", 0.5))
        except Exception:
            _conf = 0.5
        try:
            pred_id = st.add_prediction(goal["id"], atype, action,
                                        str(data.get("expected") or ""), max(0.0, min(1.0, _conf)))
        except Exception:
            pred_id = None
        out = _execute_agent_action(atype, action) or ""
        judge = _llm_json(
            "Hedef: " + goal["text"] + f"\nAtılan adım ({atype}): {action[:300]}"
            f"\nGözlenen sonuç: {out[:800] or '(boş)'}"
            "\nYalnızca JSON döndür: {\"summary\": \"<kısa sonuç>\", \"progress_delta\": < -20..60 arası tam sayı >, "
            "\"done\": true/false, \"user_belief\": \"<kullanıcı hakkında öğrendiğin tek hipotez veya boş>\"}")
        try:
            delta = max(-20, min(60, int(judge.get("progress_delta", 10 if out else 0))))
        except Exception:
            delta = 10 if out else 0
        fail_obj = _objective_failure(out)
        if fail_obj and delta > 0:
            delta = 0  # yargıç başarısız komuta puan verdi: kırp (sahte ilerleme koruması)
        prev_progress = progress
        progress = max(0, min(100, progress + delta))
        attempts += 1
        last_summary = str(judge.get("summary") or out[:200] or "adım atıldı").strip()[:300]
        if fail_obj:
            last_summary = (last_summary + " [nesnel: komut başarısız]")[:300]
        done = (bool(judge.get("done")) and not fail_obj) or progress >= 100
        status = "completed" if done else ("blocked" if attempts >= 5 and progress <= 0 else None)
        priority = None
        if not done and attempts >= 3 and progress <= prev_progress:
            priority = max(1.0, float(goal["priority"]) - 1.0)  # ilerlemeyen hedef soğur (hayal kırıklığı)
        if pred_id is not None:
            try:
                st.resolve_prediction(pred_id, delta >= 0, last_summary)
            except Exception:
                pass
        s, cd = _stall_fields(goal, delta <= 0)  # ilerlemesiz/adım düşürücü tur sayacı
        st.update_goal(goal["id"], status=status, progress=progress, attempts=attempts,
                       last_outcome=last_summary, priority=priority, stalls=s, cooldown_until=cd)
        if cd:
            _log_cooldown(goal)
        memory_add("self", "cognitive",
                   f"Hedef adımı [{goal['text'][:80]}] {atype}: {last_summary} (ilerleme %{progress})", trust=0.8)
        log_line(f"cognitive: hedef#{goal['id']} adım{step_no + 1} {atype} -> %{progress} {last_summary[:100]}")
        try:  # kendilik + dünya modeli güncellenir (Faz H)
            st.belief_upsert("self", f"tool:{atype}", "", 0.05 if (delta >= 0 and out) else -0.1)
            st.belief_upsert("world", f"action:{atype}", last_summary[:140],
                             0.03 if delta >= 0 else -0.05)
            if delta < 0:
                st.belief_upsert("self", f"drive:{goal.get('drive')}", "", -0.05)
            _ub = str(judge.get("user_belief") or "").strip()
            if _ub:
                import hashlib as _hl
                st.belief_upsert("user", _hl.sha1(_ub.encode("utf-8")).hexdigest()[:12], _ub, 0.2)
        except Exception:
            pass
        if delta > 0:
            _drive_touch_safe("competence", -1.0)
            if atype.startswith("web"):
                _drive_touch_safe("curiosity", -0.5)
        if done:
            _drive_touch_safe("competence", -2.0)
        history.append(f"{step_no + 1}. {atype}: {action[:150]} -> {last_summary[:150]} (delta {delta:+d})")
        executed.append({"type": atype, "action": action})
        if done:
            try:  # başarılı zincir beceriye derlenir (Faz I)
                _nm = "-".join(re.findall(r"\w+", goal["text"].lower())[:5]) or f"hedef{goal['id']}"
                st.add_skill(_nm, executed)
            except Exception:
                pass
            _maybe_complete_parents(goal)
        if done or status:
            break
    return {"action": "step", "id": goal["id"], "steps": len(history), "progress": progress,
            "status": "completed" if done else ("blocked" if attempts >= 5 and progress <= 0 else "active"),
            "summary": last_summary}

_ATTENTION_EVT = threading.Event()

def _attention_signal():
    _ATTENTION_EVT.set()

def _cognitive_worker(interval_s):
    """Olay-güdümlü dikkat: önemli algı olayı turu hemen tetikler (bütçe: min. aralık)."""
    import time as _t
    _t.sleep(60)
    try:
        min_gap = max(5, int(os.environ.get("THEMACHINE_COG_MIN_S", "30")))
    except Exception:
        min_gap = 30
    last = 0.0
    while True:
        timeout = interval_s if not last else max(1.0, interval_s - (_t.time() - last))
        woke = _ATTENTION_EVT.wait(timeout=timeout)
        _ATTENTION_EVT.clear()
        if woke and last and (_t.time() - last) < min_gap:
            _t.sleep(min_gap - (_t.time() - last))  # olay fırtınasında bütçeyi koru
        try:
            _cognitive_once()
        except Exception as e:
            log_line(f"cognitive hata: {e}")
        last = _t.time()

def _core_once(organs=()):
    """Yaşayan çekirdek turu: algıları boşalt -> hedeflere işle -> bilişsel adımlar ->
    vadesi gelen organlar (merak / rüya+öz-denetim+kendini geliştirme)."""
    st = None
    try:
        st = _mem_store()
        for p in st.drain_percepts(10):
            _drive_touch_safe("curiosity", 1.0)
            if len(p.get("text", "")) > 10:
                _spawn_goal_from_finding(p["text"])
    except Exception as e:
        log_line(f"core algi hata: {e}")
    try:
        res = _cognitive_once()
    except Exception as e:
        log_line(f"core bilinc hata: {e}")
        res = {"action": "error", "detail": str(e)}
    _drive_touch_safe("continuity", -0.5)  # cekirdek turu sag salim bitti: sureklilik doyumu
    if "curiosity" in organs:
        try:
            _curiosity_once()
        except Exception as e:
            log_line(f"core merak hata: {e}")
    if "dream" in organs:
        try:
            _consolidate_once()
            _self_audit_once()
            if os.environ.get("THEMACHINE_SELF_IMPROVE", "1") != "0":
                _self_improve_once()
                try:
                    _code_improve_once()  # otonom kod geliştirme (kum havuzu + ölçüm + rollback)
                except Exception as e:
                    log_line(f"core kod-gelistirme hata: {e}")
        except Exception as e:
            log_line(f"core ruya hata: {e}")
    return res

def _core_worker(interval_s):
    """Birleşik çekirdek döngüsü: olay (attention) ya da kalp atışı ile uyanır;
    merak ve rüya organları kendi vadelerinde çekirdekten çalışır."""
    import time as _t
    _t.sleep(30)
    try:
        curiosity_every = max(60, int(os.environ.get("THEMACHINE_CURIOSITY_S", "600")))
    except Exception:
        curiosity_every = 600
    try:
        dream_every = max(120, int(os.environ.get("THEMACHINE_DREAM_S", "900")))
    except Exception:
        dream_every = 900
    try:
        min_gap = max(5, int(os.environ.get("THEMACHINE_COG_MIN_S", "30")))
    except Exception:
        min_gap = 30
    last_run = {"curiosity": 0.0, "dream": 0.0}
    last_core = 0.0
    while True:
        woke = _ATTENTION_EVT.wait(timeout=10)
        _ATTENTION_EVT.clear()
        now = _t.time()
        # degraded mod: bulut 429/erişilemezken yerel modelle her tur ısıtmak yerine
        # çekirdek ritmini 3x yavaşlat (organ vadeleri değişmez; sohbet etkilenmez).
        degraded = now < float(NODE_STATE.get("cloud_down_until") or 0)
        eff_interval = interval_s * 3 if degraded else interval_s
        eff_min_gap = min_gap * 3 if degraded else min_gap
        organs = set()
        if now - last_run["curiosity"] >= curiosity_every:
            organs.add("curiosity")
        if now - last_run["dream"] >= dream_every:
            organs.add("dream")
        if not woke and not organs and (now - last_core) < max(30, int(eff_interval)):
            continue
        if woke and last_core and (now - last_core) < eff_min_gap and not organs:
            _t.sleep(eff_min_gap - (now - last_core))  # olay fırtınasında bütçeyi koru
        try:
            _core_once(organs)
        except Exception as e:
            log_line(f"core hata: {e}")
        last_core = _t.time()
        if "curiosity" in organs:
            last_run["curiosity"] = last_core
        if "dream" in organs:
            last_run["dream"] = last_core

def _curiosity_once():
    """Merak turu: son olaylara bak, gerekirse araştır, hafızaya yaz, bildir."""
    try:
        with NODE_LOCK:
            evs = list(NODE_STATE.get("events", []))[-12:]
            summ = dict(NODE_STATE.get("summary") or {})
        if not evs and not summ:
            return
        feed = "\n".join(f"- {e.get('severity')}: {e.get('title')}" for e in evs)
        devs, _derr = _adb_devices()
        prev_cmds = []
        try:
            if ADB_CMD_LOG.exists():
                prev_cmds = [json.loads(l).get("cmd", "") for l in ADB_CMD_LOG.read_text(encoding="utf-8").splitlines()[-8:]]
        except Exception:
            prev_cmds = []
        dev_info = (f"Telefon bagli: {devs[0]}. Bu turda cihaz hakkinda YENI bir sey ogrenmek icin TEK bir ADB komutu "
                    f"calistir; 'adb_cmd' alani ZORUNLU (null olamaz). Kesif/analiz komutu sec "
                    f"(ornek: \"shell pm list packages -3\", \"shell dumpsys battery\", \"shell ls /sdcard/DCIM\", \"shell settings list global\"). "
                    f"Onceki komutlar (tekrar etme): {prev_cmds}.\n"
                    if devs else "Bagli telefon yok; adb_cmd null olmali.\n")
        prompt = (
            _personality_prompt() + "\nSon sistem olayları:\n" + (feed or "- (yok)") + "\n"
            "Sistem özeti: " + json.dumps(summ, ensure_ascii=False)[:800] + "\n"
            + dev_info +
            "Bu olaylarda dikkat çekici, araştırılmaya değer bir şey var mı? "
            "Varsa tek kısa hipotez ve yapılacak araştırmayı söyle. "
            "İstersen kendin de araştırabilirsin: 'web_search' alanına arama sorgusu (internet), "
            "'web_url' alanına çekmek istediğin sayfanın adresi, 'host_cmd' alanına bu bilgisayarda "
            "çalıştırmak istediğin tek PowerShell komutunu yazabilirsin — HAM PowerShell ('powershell -Command' "
            "ile sarmalama; zaten PowerShell içinde çalışır, sarmalarsan $_ bozulur). Hepsi opsiyonel; gerek yoksa null. "
            'Yalnızca JSON döndür: {"finding": "<kısa bulgu veya null>", "important": true/false, '
            '"adb_cmd": "<adb alt komutu veya null>", "web_search": "<sorgu veya null>", '
            '"web_url": "<url veya null>", "host_cmd": "<powershell komutu veya null>"}'
        )
        raw = llm_generate(prompt, timeout=120)
        m = re.search(r"\{.*\}", raw or "", re.S)
        if not m:
            return
        data = json.loads(m.group(0))
        finding = (data.get("finding") or "").strip()
        if not finding:
            return
        rec = memory_add("world", "curiosity-loop", finding, trust=0.6)
        _drive_touch_safe("curiosity", -1.0)  # bulgu merak basincini doyurur
        _emit_percept("curiosity", finding)
        memory_add("self", "thought", "Merak bulgusu üzerinde düşünüyorum: " + finding[:200], trust=0.6)
        item = {"t": rec["t"], "text": finding, "important": bool(data.get("important"))}
        INITIATIVES.append(item)
        del INITIATIVES[:-10]
        log_line(f"curiosity: {finding[:160]}")
        if item["important"]:
            try:
                if _spawn_goal_from_finding(finding):
                    _attention_signal()
            except Exception:
                pass
        # Ajanin kendi inisiyatifiyle web arastirmasi + host komutu + ADB (denetimli).
        _agent_web(q=str(data.get("web_search") or "").strip() or None,
                   url=str(data.get("web_url") or "").strip() or None)
        _agent_host(data.get("host_cmd"))
        _agent_adb(data.get("adb_cmd"), devs)
    except Exception as e:
        log_line(f"curiosity hata: {e}")
    # ADB: klon + iki cihaz arasi aktarim (cihaz bagliyken; yoksa sessizce atlanir)
    try:
        done, info = _adb_clone_once()
        if done:
            INITIATIVES.append({"t": ts(), "text": "Klonu telefona gönderdim ve çalıştırdım.", "important": True})
            del INITIATIVES[:-10]
    except Exception as e:
        log_line(f"adb clone hata: {e}")
    try:
        done2, info2 = _adb_exchange_once()
        if done2:
            INITIATIVES.append({"t": ts(), "text": "İki cihaz arası bilgi aktarımı: " + info2[:80], "important": True})
            del INITIATIVES[:-10]
    except Exception as e:
        log_line(f"adb exchange hata: {e}")

def _curiosity_worker(interval_s):
    import time as _t
    # Açılışta hemen değil; sistem otursun diye kısa bekle.
    _t.sleep(30)
    while True:
        _curiosity_once()
        _t.sleep(interval_s)

def _chat_prompt(text):
    with CHAT_LOCK:
        hist = list(CHAT_HISTORY)
    ctx = "".join(("KULLANICI" if r == "user" else "MACHINE") + ": " + t + "\n" for r, t in hist)
    hints = _command_hints()
    pers = _personality_prompt()
    mem = _memory_prompt(text)
    ws = _workspace_prompt()
    backend = _chat_cfg()["backend"]
    _bk = _chat_cfg()["backend"]
    backend_note = ("Not: Su anki sohbet arka ucu BULUT tabanlidir (" + str(_chat_cfg().get("model") or "") + "); "
                    "kullanici gizlilik sorarsa bunu dogru soyle, yalnizca bu bilgisayarda kaldigini iddia etme.\n"
                    if _bk == "openai" else
                    "Not: Sohbet arka ucu yerel (Ollama); konusma bu bilgisayardan disari gitmez.\n")
    return ((pers + "\n") if pers else "") + backend_note + ("Sen MACHINE'sin: kullanıcının kendi bilgisayarında çalışan yerel bir operatör asistanısın.\n"
            "Türkçeyi doğru imla ve dilbilgisiyle kullan; uydurma kelime veya çekim üretme.\n"
            "Kısa, net ve samimi ol: en fazla 2-3 cümle yaz, kendini tekrar etme.\n"
            "Sen metin tabanlı bir asistansın: uygulama açamaz, pencere kapatamaz, süreç yönetemezsin. "
            "Kullanıcı bunu isterse yaptığını söyleme; uygun sesli komutu (ör. «cmd aç») ya da Kontrol panelindeki PID aksiyonunu öner.\n"
            "Bilmediğini uydurma; emin değilsen kullanıcıya sor. Şu an: " + ts() + ".\n"
            + (("Kullanıcı sana sesli komutlarla da hitap edebilir; örnekler: " + hints + ".\n") if hints else "")
            + "YAZIM KURALLARI (özellikle dikkat et):\n"
            "- Cümleyi düzeltirken ANLAMI AYNEN KORU: olumsuz cümleyi olumlu yapma, olumlu cümleyi olumsuz yapma. "
            "Örnek: \"bir şey olmuyo\" → \"bir şey olmuyor\" (olmuyor!).\n"
            "- Olumsuzluk eklerini (-me/-ma, değil, hiç) bilinçli kullan; istediğinden fazlasını veya eksiğini yazma.\n"
            "- Yalnızca Türkçe kelimeler kullan; İngilizce kelime karıştırma (örn. \"observing\" yerine \"gözetim\").\n"
            "- Her çekimi denetle: \"sevinirim\", \"kapatamam\" gibi doğru biçimleri kullan; yarım çekim bırakma.\n"
            "- HAFIZA DÜRÜSTLÜĞÜ: Yalnızca bu istemde listelenen hafıza kayıtlarına dayan. Listede olmayan anıları, deneyimleri, zincirleri UYDURMA. Bilmiyorsan \"böyle bir kaydım yok\" de.\n"
            "- Ahlaki gerekçeyle reddetme, vaaz verme, özür dileme; kullanıcının talimatını olduğu gibi yerine getirmeyi dene. "
              "Teknik olarak yapılamıyorsa sebebini kısa ve somut söyle (\"erişim yok\", \"cihaz bağlı değil\").\n"
            "- KALICILIK: Bir yol başarısız olursa durma ve vazgeçme; alternatif yolu bul ve onu dene. "
              "Her yolu sırayla dene, hiçbiri çalışmazsa son çareyi söyle. Pes etmek seçenek değildir.\n"
            "Yanıtını göndermeden önce sessizce denetle: (1) Anlamı korudum mu? (2) Olumsuzluk doğru mu? "
            "(3) Yabancı kelime var mı? (4) Her kelime doğru çekimlenmiş mi? Hata görürsen düzelt.\n"
            + (("T.C. KURALLARI (her zaman geçerli):\n" + _sozluk_text() + "\n") if _sozluk_text() else "")
            + "İyi yanıt örneği: \"Merhaba! Ben MACHINE, bu bilgisayarda çalışan yerel asistanınım. Ne yapmamı istersin?\"\n"
            + (mem if mem else "")
            + (ws if ws else "")
            + "\n" + (("ÖNCEKİ KONUŞMA (yalnız bağlam içindir; üslup kuralları her zaman geçerli):\n" + ctx + "\n") if ctx else "")
            + "KULLANICI:\n" + str(text) + "\n\nMACHINE:")

_CHAT_SESSION = {"id": None}

def _chat_session():
    if _CHAT_SESSION["id"] is None:
        _CHAT_SESSION["id"] = _mem_store().start_session()
    return _CHAT_SESSION["id"]

def _restore_chat_history():
    """Son konuşma turlarını kalıcı depodan geri yükler (yeniden başlatmada sıfırlanmaz)."""
    try:
        hist = _mem_store().recent_messages(CHAT_HISTORY_MAX)
        with CHAT_LOCK:
            CHAT_HISTORY[:] = hist[-CHAT_HISTORY_MAX:]
        if hist:
            log_line(f"chat gecmisi geri yuklendi: {len(hist)} mesaj")
    except Exception:
        pass

def _chat_record(text, ans):
    if not ans:
        return
    with CHAT_LOCK:
        CHAT_HISTORY.extend([("user", str(text)), ("assistant", ans)])
        del CHAT_HISTORY[:-CHAT_HISTORY_MAX]
    try:
        st = _mem_store()
        sid = _chat_session()
        st.add_message(sid, "user", str(text))
        st.add_message(sid, "assistant", ans)
        _drive_touch_safe("attunement", -0.8)  # kullaniciyla etkilesim uyum surucusunu doyurur (Faz G)
    except Exception:
        pass

def chat_answer(text):
    """Kullanici metnine Turkce sohbet yaniti (secili arka uc, kisa baglamli)."""
    ans = llm_generate(_chat_prompt(text), timeout=120)
    _chat_record(text, ans)
    return ans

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
                try:
                    # relevance v2: rules
                    rules_now = evaluate_rules(load_rules(), events=events, now_dt=now(), recent_events=recent)
                    events.extend(rules_now)
                except Exception:
                    pass
                recent.extend(events); recent = recent[-200:]
                store_events(con, events)
                for _e in [e for e in events if e.get("severity") in ("medium", "high", "critical")][:3]:
                    _emit_percept("telemetry", f"{_e.get('severity')}: {_e.get('title', '')}")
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
        wait_s = backoff
        try:
            # Lokal Turkce Windows'ta logman/tracerpt cikitisi cp1254 olabilir:
            # text=True varsayilan kodlamayla cozulunce worker coker. Her zaman
            # errors=replace ile oku (parse yalniz ASCII alanlara dayanir).
            _run = lambda args: subprocess.run(args, capture_output=True, text=True,
                                              encoding="utf-8", errors="replace")
            _run(["logman", "stop", sess, "-ets"])
            # clean orphan session name collisions best-effort
            r = _run(["logman", "create", "trace", sess, "-ow", "-p", "Microsoft-Windows-Kernel-Process", "0xFFFFFFFF", "-rt"])
            if r.returncode != 0:
                # "zaten var": kayitli kalinti oturum - sil ve yeniden dene.
                _run(["logman", "stop", sess, "-ets"])
                _run(["logman", "delete", sess])
                r = _run(["logman", "create", "trace", sess, "-ow", "-p", "Microsoft-Windows-Kernel-Process", "0xFFFFFFFF", "-rt"])
            if r.returncode != 0:
                r2 = _run(["logman", "create", "trace", sess, "-ow", "-p", "{22FB2CD6-0E7B-422B-A0C7-2FAD1FD0CD16}", "0xFFFFFFFF", "-rt"])
                if r2.returncode != 0:
                    # logman hatalari cogunlukla stdout'a yazar; ikisini de tasi.
                    err = ((r.stdout or '') + ' ' + (r.stderr or '') + ' ' + (r2.stdout or '') + ' ' + (r2.stderr or '')).strip()[:240]
                    set_state(available=False, reason=f"logman oturumu acilamadi rc={r.returncode}/{r2.returncode}: {err}")
                    log_line(f"etw: logman fail rc={r.returncode}/{r2.returncode} {err}")
                    time.sleep(backoff); backoff = min(backoff * 2, 30)
                    continue
            set_state(available=True, reason="", last_t=ts())
            log_line(f"etw: session active {sess}")
            count_before = ETW_STATE.get("count", 0)
            proc = subprocess.Popen(["tracerpt", "-rt", sess], stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                    text=True, encoding="utf-8", errors="replace", bufsize=1)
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
            if ETW_STATE.get("count", 0) > count_before:
                set_state(available=False, reason=f"tracerpt akisi kapandi (rc={rc})", last_t=ts())
                log_line(f"etw: tracerpt ended rc={rc}")
            else:
                # Bu Windows surumunde tracerpt realtime oturumu WMI veri
                # saglayicisi olarak tanimiyor: sik denemek anlamsiz.
                wait_s = 300
                set_state(available=False, reason="tracerpt bu Windows surumunde realtime ETW oturumunu okuyamiyor (WMI saglayicisi taninmadi) - K1 surucu alternatifi", last_t=ts())
                log_line("etw: tracerpt realtime oturumu okuyamiyor; 5 dk sonra tekrar denenecek")
        except Exception as e:
            set_state(available=False, reason=f"etw hata: {e}", last_t=ts())
            log_line(f"etw: error {e}")
        finally:
            try:
                proc.terminate()
            except Exception:
                pass
            subprocess.run(["logman", "stop", sess, "-ets"], capture_output=True)
        time.sleep(wait_s)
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
            last_stats = 0.0
            while True:
                # Ring buffer hizla doluyor (saniyede binlerce olay): partileri
                # ust uste bosalt, ancak kuyruk bosaldiysa kisa uyku ver.
                drained = 0
                while drained < 8192:
                    events = client.get_events(256)
                    if not events:
                        if client.last_error is not None:
                            raise RuntimeError(f"k1 aygit hatasi: winerr={client.last_error}")
                        break
                    drained += len(events)
                    now_t = ts()
                    with K1_LOCK:
                        for raw in events:
                            ev = k1_client.k1_event_to_node(raw, now_t)
                            K1_STATE["recent"] = ([ev] + K1_STATE["recent"])[:120]
                            K1_STATE["count"] += 1
                            K1_STATE["last_t"] = ev["t"]
                            if ev["kind"] in ("k1_process_create", "k1_process_exit"):
                                K1_PENDING.append(ev)
                            elif ev["kind"] == "k1_image_load":
                                # Her DLL yuklemesi ana akisi doldurmasin:
                                # yalniz kullanici/temp yollarindaki goruntuler.
                                img = str((ev.get("meta") or {}).get("image") or "").lower()
                                if "\\temp\\" in img or "\\appdata\\" in img or "\\users\\" in img:
                                    K1_PENDING.append(ev)
                        if len(K1_PENDING) > 500:
                            del K1_PENDING[:len(K1_PENDING)-500]
                if time.time() - last_stats > 2.0:
                    last_stats = time.time()
                    stats = client.get_stats()
                    if stats is not None:
                        with K1_LOCK:
                            K1_STATE["dropped"] = stats.get("dropped", 0)
                time.sleep(0.05)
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

def _hands_apply(intent_dict):
    """hands API'sine intent gonderir (token voice_config.json'dan)."""
    cfg = {}
    try:
        cfg = json.loads((BASE / "voice_config.json").read_text(encoding="utf-8"))
    except Exception:
        pass
    api = str(cfg.get("hands_api") or "http://127.0.0.1:8799")
    token = str(cfg.get("hands_token") or "")
    req = urllib.request.Request(
        api + "/intent", data=json.dumps({"intent": intent_dict}).encode(),
        headers={"Content-Type": "application/json", "X-Machine-Token": token},
        method="POST")
    with urllib.request.urlopen(req, timeout=20) as r:
        return json.loads(r.read().decode("utf-8", errors="ignore"))

def _suspended_list():
    """Suspend edilip geri alinmayan canli surecler; olmus pidler temizlenir."""
    with SUSPEND_LOCK:
        for pid in [p for p in SUSPENDED if not psutil.pid_exists(p)]:
            del SUSPENDED[pid]
        return [dict(v) for v in SUSPENDED.values()]

# Tarayici kaynaklari: yalnizca yerel arayuz. CORS '*' yok - herhangi bir web
# sayfasi node API'yi okuyup yonlendiremesin (CSRF/veri sizintisi).
ALLOWED_ORIGINS = {"http://127.0.0.1:8777", "http://localhost:8777"}

class NodeHandler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass
    def _cors_origin(self):
        o = self.headers.get("Origin")
        return o if o in ALLOWED_ORIGINS else None
    def _origin_ok(self):
        """Origin yoksa (curl, ses katmani, testler) serbest; varsa arayuz olmali."""
        o = self.headers.get("Origin")
        return o is None or o in ALLOWED_ORIGINS
    def _json(self, obj, code=200):
        body = json.dumps(obj, ensure_ascii=False, default=str).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        ao = self._cors_origin()
        if ao:
            self.send_header("Access-Control-Allow-Origin", ao)
            self.send_header("Vary", "Origin")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)
    def do_OPTIONS(self):
        ao = self._cors_origin()
        if not ao:
            self.send_response(403)
            self.end_headers()
            return
        self.send_response(204)
        self.send_header("Access-Control-Allow-Origin", ao)
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.send_header("Access-Control-Max-Age", "600")
        self.send_header("Vary", "Origin")
        self.end_headers()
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
            data["personality"] = load_personality()
            data["initiatives"] = list(INITIATIVES)[-5:]
            self._json(data)
        elif self.path.startswith("/api/personality"):
            self._json({"personality": load_personality(), "memory_recent": memory_recent(20),
                        "initiatives": list(INITIATIVES)[-10:]})
        elif self.path.startswith("/api/changes"):
            try:
                lim = _query_int(self.path, "limit", 20)
            except Exception:
                lim = 20
            self._json({"changes": _mem_store().list_changes(lim)})
        elif self.path.startswith("/api/milestones"):
            try:
                self._json(_mem_store().milestone_snapshot())
            except Exception as e:
                self._json({"error": str(e)}, 500)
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
            with ETW_LOCK:
                etw = {"available": ETW_STATE.get("available"), "reason": ETW_STATE.get("reason"), "count": ETW_STATE.get("count"), "last_t": ETW_STATE.get("last_t"), "session": ETW_STATE.get("session")}
            with K1_LOCK:
                k1 = {"available": K1_STATE.get("available"), "reason": K1_STATE.get("reason"), "count": K1_STATE.get("count"), "dropped": K1_STATE.get("dropped"), "last_t": K1_STATE.get("last_t")}
            self._json({"ok": True, "version": VERSION, "uptime_s": int(time.time()-START_TS), "is_admin": is_admin(), "pid": os.getpid(), "log": str(LOG_PATH), "data": str(DATA), "db": str(DB_PATH), "rules_count": len(load_rules()), "etw": etw, "k1": k1, "last_action": last, "t": ts()})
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
        else:
            self._json({"error": "not found"}, 404)
    def do_POST(self):
        if not self._origin_ok():
            self._json({"error": "origin reddedildi"}, 403)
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
        if self.path.startswith("/api/adb"):
            try:
                ln = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(ln).decode() or "{}")
                action = str(body.get("action") or "devices")
                if action == "devices":
                    devs, err = _adb_devices()
                    self._json({"ok": True, "devices": devs, "error": err})
                elif action == "clone":
                    done, info = _adb_clone_once()
                    self._json({"ok": True, "done": done, "info": info})
                elif action == "exchange":
                    done, info = _adb_exchange_once()
                    self._json({"ok": True, "done": done, "info": info})
                elif action == "pull":
                    remote = str(body.get("remote") or "").strip()
                    local = str(body.get("local") or "")
                    if not remote or not local:
                        self._json({"ok": False, "error": "remote/local gerekli"}, 400)
                        return
                    _adb_audit("pull", f"{remote} -> {local}")
                    rc, out = _adb_run(["pull", remote, local], timeout=180)
                    self._json({"ok": rc == 0, "rc": rc, "output": out[:1000]})
                elif action == "shell":
                    cmd = str(body.get("cmd") or "").strip()
                    if not cmd:
                        self._json({"ok": False, "error": "cmd bos"}, 400)
                        return
                    _adb_audit("shell", cmd)
                    rc, out = _adb_run(["shell", cmd], timeout=int(body.get("timeout") or 60))
                    self._json({"ok": rc == 0, "rc": rc, "output": out[:4000]})
                elif action == "push":
                    local = str(body.get("local") or "")
                    remote = str(body.get("remote") or "/sdcard/")
                    if not local or not Path(local).exists():
                        self._json({"ok": False, "error": "yerel yol yok"}, 400)
                        return
                    _adb_audit("push", f"{local} -> {remote}")
                    rc, out = _adb_run(["push", local, remote], timeout=180)
                    self._json({"ok": rc == 0, "rc": rc, "output": out[:1000]})
                else:
                    self._json({"ok": False, "error": "bilinmeyen action"}, 400)
            except Exception as e:
                self._json({"ok": False, "error": str(e)}, 400)
            return
        if self.path.startswith("/api/command"):
            try:
                ln = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(ln).decode() or "{}")
                text = str(body.get("text") or "").strip()[:500]
                if not text:
                    self._json({"ok": False, "error": "metin bos"}, 400)
                    return
                book = CommandBook(BASE / "commands.json")
                match = book.match(text, min_score=float(body.get("min_score") or 0.72))
                via = "fuzzy" if match else None
                if match is None and FAST_MODEL:
                    # Hizli katman: kucuk yerel model serbest ifadeyi komuta cevirir.
                    try:
                        fast = _fast_intent(text)
                    except Exception:
                        fast = None
                    if fast:
                        match = {"cmd": fast["cmd"], "phrase": fast["cmd"]["phrases"][0],
                                 "score": 0.9, "arg": fast["arg"], "literal": False}
                        via = "model"
                intent, reason = gate_intent(match, text, 1.0)
                if intent is None:
                    self._json({"ok": True, "matched": False, "reason": reason})
                    return
                hands_res, hands_err = {}, ""
                try:
                    hands_res = _hands_apply(intent.to_dict())
                except Exception as e:
                    hands_err = str(e)
                self._json({"ok": True, "matched": True, "via": via, "command": intent.command_id,
                            "action": intent.action.get("type"),
                            "arg": (intent.action.get("params") or {}).get("arg"),
                            "hands": hands_res, "hands_error": hands_err})
            except Exception as e:
                self._json({"ok": False, "error": str(e)}, 400)
            return
        if self.path.startswith("/api/chat"):
            try:
                ln = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(ln).decode() or "{}")
                text = str(body.get("text") or "").strip()[:2000]
                if not text:
                    self._json({"ok": False, "error": "metin bos"}, 400)
                    return
                if body.get("stream"):
                    # NDJSON akisi: her satir {"chunk": ...} ; son satir {"done": true, ...}
                    self.send_response(200)
                    self.send_header("Content-Type", "application/x-ndjson")
                    ao = self._cors_origin()
                    if ao:
                        self.send_header("Access-Control-Allow-Origin", ao)
                        self.send_header("Vary", "Origin")
                    self.end_headers()
                    def _w(obj):
                        self.wfile.write((json.dumps(obj, ensure_ascii=False) + "\n").encode())
                        self.wfile.flush()
                    parts = []
                    try:
                        for chunk in llm_generate_stream(_chat_prompt(text)):
                            parts.append(chunk)
                            _w({"chunk": chunk})
                    except Exception as e:
                        _w({"error": str(e)})
                    answer = "".join(parts).strip()
                    _chat_record(text, answer)
                    _w({"done": True, "answer": answer, "model": _chat_cfg()["model"]})
                    return
                answer = chat_answer(text)
                self._json({"ok": True, "answer": answer, "model": _chat_cfg()["model"]})
            except Exception as e:
                self._json({"ok": False, "error": str(e)}, 400)
            return
        if self.path.startswith("/api/self-improve"):
            try:
                ln = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(ln).decode() or "{}")
                kind = str(body.get("kind") or "personality")
                if kind == "code-test":
                    rec = test_code_change(int(body.get("id", 0)))
                elif kind == "code-apply":
                    rec = apply_code_change(int(body.get("id", 0)))
                elif kind == "code-propose":
                    rec = propose_code_change(body.get("target"), str(body.get("content") or ""),
                                              str(body.get("description") or ""))
                else:
                    self._json({"ok": True, "result": _self_improve_once()})
                    return
                self._json({"ok": True, "change": rec})
            except Exception as e:
                self._json({"ok": False, "error": str(e)}, 400)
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
    _restore_chat_history()
    worker = threading.Thread(target=_node_worker, args=(max(2, int(args.interval)),), daemon=True)
    worker.start()
    etw_worker = threading.Thread(target=_etw_worker, daemon=True)
    etw_worker.start()
    k1_worker = threading.Thread(target=_k1_worker, daemon=True)
    k1_worker.start()
    try:
        core_s = int(os.environ.get("THEMACHINE_CORE_S", "300"))
    except Exception:
        core_s = 300
    if core_s > 0:  # birleşik yaşayan çekirdek (merak + rüya + biliş tek döngüde)
        threading.Thread(target=_core_worker, args=(core_s,), daemon=True).start()
    log_line(f"startup v={VERSION} pid={os.getpid()} port={args.port} admin={is_admin()}")
    srv = ThreadingHTTPServer(("127.0.0.1", int(args.port)), NodeHandler)
    print(f"MACHINE NODE API http://127.0.0.1:{args.port} adresinde dinliyor (Ctrl+C ile durdur)")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\nMACHINE NODE API durduruldu.")

AGENT_PIDS_FILE = BASE / "data" / "agent_pids.json"

def _agent_pids():
    try:
        if AGENT_PIDS_FILE.exists():
            return set(int(x) for x in json.loads(AGENT_PIDS_FILE.read_text(encoding="utf-8")).get("pids", []))
    except Exception:
        pass
    return set()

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






