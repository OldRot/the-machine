import functools
import importlib.util
import socket
import sys
import threading
import urllib.request
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent
API_PORT = 8798
WEB_PORT = 8777


class QuietHandler(SimpleHTTPRequestHandler):
    def log_message(self, format, *args):
        pass


def load_node():
    try:
        import machine_node

        return machine_node
    except ImportError:
        spec = importlib.util.spec_from_file_location("machine_node", HERE / "machine_node.py")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod


def frontend_dir():
    if getattr(sys, "frozen", False):
        return Path(sys._MEIPASS) / "frontend"
    local = HERE / "frontend"
    if local.exists():
        return local
    return HERE.parent / "the-machine"


def fatal(msg):
    try:
        print(msg, file=sys.stderr)
    except Exception:
        pass
    if getattr(sys, "frozen", False):
        # pencere modunda (console=False) konsol yok; hatayi yine de goster
        try:
            import ctypes

            ctypes.windll.user32.MessageBoxW(None, msg, "THE MACHINE", 0x10)
        except Exception:
            pass
    raise SystemExit(1)


_LOCAL_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))  # localhost: sistem proxy'sini atla


def http_probe(url, needle):
    """Yerel adres yanit veriyor ve icerigi beklenen metni tasiyor mu?"""
    try:
        with _LOCAL_OPENER.open(url, timeout=1.5) as res:
            return res.status == 200 and needle in res.read(4096)
    except Exception:
        return False


def port_open(port):
    """127.0.0.1:port uzerinde bir sey dinliyor mu?"""
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=0.5):
            return True
    except OSError:
        return False


def start_api(mn):
    """API sunucusunu baslatir; port doluysa calisan dugumu yeniden kullanir."""
    if port_open(API_PORT):
        if http_probe(f"http://127.0.0.1:{API_PORT}/health", b"MACHINE"):
            print(f"MACHINE NODE API zaten calisiyor (:{API_PORT}) - mevcut dugum kullanilacak.")
            return None
        fatal(f"MACHINE NODE API :{API_PORT} portu baska bir uygulama tarafindan kullaniliyor.")
    try:
        srv = mn.ThreadingHTTPServer(("127.0.0.1", API_PORT), mn.NodeHandler)
    except OSError as exc:
        fatal(f"MACHINE NODE API :{API_PORT} baslatilamadi: {exc}")
    try:
        mn._restore_chat_history()
    except Exception:
        pass
    threading.Thread(target=mn._node_worker, args=(4,), daemon=True).start()
    threading.Thread(target=mn._etw_worker, daemon=True).start()
    threading.Thread(target=mn._k1_worker, daemon=True).start()
    import os as _os
    try:
        _core = int(_os.environ.get("THEMACHINE_CORE_S", "300"))
    except Exception:
        _core = 300
    if _core > 0:  # birleşik yaşayan çekirdek (merak + rüya + biliş tek döngüde)
        threading.Thread(target=mn._core_worker, args=(_core,), daemon=True).start()
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


def service_action(argv):
    """Komut satırından mod seçimi (test edilebilir yönlendirme)."""
    args = [str(a) for a in (argv or [])]
    if "--install-service" in args:
        return "install"
    if "--uninstall-service" in args:
        return "uninstall"
    if "--service" in args:
        return "service"
    return "gui"


def start_web():
    """Tarayıcı arayüzünü (8777) başlatır; port doluysa mevcut sunucuyu kullanır."""
    root = frontend_dir()
    if not root.exists():
        return None
    if port_open(WEB_PORT):
        return None
    try:
        handler = functools.partial(QuietHandler, directory=str(root))
        web_srv = ThreadingHTTPServer(("127.0.0.1", WEB_PORT), handler)
    except OSError:
        return None
    threading.Thread(target=web_srv.serve_forever, daemon=True).start()
    return web_srv


def serve_headless(mn, stop_event=None):
    """Oturumsuz çalışma: penceresiz API + web arayüzü + workers; stop_event gelince kapanır."""
    srv = start_api(mn)
    web_srv = start_web()
    try:
        mn.log_line(f"service modu basladi pid={__import__('os').getpid()} "
                    f"api={'mevcut dugum' if srv is None else 'yeni'} web={'acik' if web_srv else 'mevcut/kapali'}")
    except Exception:
        pass
    ev = stop_event or threading.Event()
    ev.wait()
    if srv is not None:
        try:
            srv.shutdown()
        except Exception:
            pass
    if web_srv is not None:
        try:
            web_srv.shutdown()
        except Exception:
            pass


try:
    import servicemanager as _sm
    import win32event as _we
    import win32service as _ws
    import win32serviceutil as _wsu

    class TheMachineSvc(_wsu.ServiceFramework):
        _svc_name_ = "TheMachine"
        _svc_display_name_ = "THE MACHINE"
        _svc_description_ = "THE MACHINE yerel zeka dugumu (API + telemetri + hafiza, oturumsuz calisir)"

        def __init__(self, args):
            super().__init__(args)
            self._stop_evt = threading.Event()
            self._hwait = _we.CreateEvent(None, 0, 0, None)

        def SvcStop(self):
            self.ReportServiceStatus(_ws.SERVICE_STOP_PENDING)
            self._stop_evt.set()
            _we.SetEvent(self._hwait)

        def SvcDoRun(self):
            _sm.LogMsg(_sm.EVENTLOG_INFORMATION_TYPE, 0xF000,
                       "THE MACHINE servisi basliyor (headless).")
            serve_headless(load_node(), stop_event=self._stop_evt)
            _sm.LogMsg(_sm.EVENTLOG_INFORMATION_TYPE, 0xF001,
                       "THE MACHINE servisi durdu.")

    HAS_PYWIN32 = True
except Exception:
    HAS_PYWIN32 = False
    TheMachineSvc = None


def _service_binpath():
    if getattr(sys, "frozen", False):
        return f'"{sys.executable}" --service'
    return f'"{sys.executable}" "{HERE / "machine_app.py"}" --service'


def _set_service_env(data_dir, pythonpath=None):
    """Servis surecine ortam degiskenleri kayit defteri uzerinden verilir.

    PYTHONPATH: pythonservice.exe (host) machine_app modulunu buradan bulur.
    """
    try:
        import winreg
        lines = [f"THEMACHINE_DATA_DIR={data_dir}"]
        if pythonpath:
            lines.append(f"PYTHONPATH={pythonpath}")
        key = winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE,
                             r"SYSTEM\CurrentControlSet\Services\TheMachine", 0,
                             winreg.KEY_SET_VALUE)
        winreg.SetValueEx(key, "Environment", 0, winreg.REG_MULTI_SZ, lines)
        winreg.CloseKey(key)
        return True
    except Exception:
        return False


def install_service():
    if not HAS_PYWIN32:
        fatal("pywin32 yok - servis kurulamaz (pip install pywin32).")
    import os
    data_dir = str(Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "TheMachine" / "data")
    _wsu.InstallService("machine_app.TheMachineSvc", "TheMachine", "THE MACHINE",
                       startType=_ws.SERVICE_AUTO_START,
                       description=TheMachineSvc._svc_description_)
    _set_service_env(data_dir, None if getattr(sys, "frozen", False) else str(HERE))
    print(f"Servis kuruldu (otomatik baslangic). THEMACHINE_DATA_DIR={data_dir}")


def uninstall_service():
    if not HAS_PYWIN32:
        fatal("pywin32 yok - servis kaldirilamaz.")
    try:
        _wsu.StopService("TheMachine")
    except Exception:
        pass
    _wsu.RemoveService("TheMachine")
    print("Servis kaldirildi.")


def main():
    action = service_action(sys.argv[1:])
    if action == "install":
        install_service()
        return
    if action == "uninstall":
        uninstall_service()
        return
    if action == "service":
        if HAS_PYWIN32:
            _sm.PrepareToHostSingle(TheMachineSvc)
            _sm.Initialize()
            _sm.StartServiceCtrlDispatcher()
        else:  # duz surec olarak (zamanlanmis gorev vb. ile de calisir)
            serve_headless(load_node())
        return
    mn = load_node()
    start_api(mn)

    root = frontend_dir()
    if not root.exists():
        fatal(f"Arayuz klasoru bulunamadi: {root}")
    web_srv = None
    if port_open(WEB_PORT):
        if not http_probe(f"http://127.0.0.1:{WEB_PORT}/", b"THE MACHINE"):
            fatal(f"Arayuz portu :{WEB_PORT} kullanimda ve THE MACHINE arayuzu yanit vermiyor.")
    else:
        try:
            handler = functools.partial(QuietHandler, directory=str(root))
            web_srv = ThreadingHTTPServer(("127.0.0.1", WEB_PORT), handler)
        except OSError as exc:
            fatal(f"Arayuz :{WEB_PORT} portunda baslatilamadi: {exc}")
    if web_srv is not None:
        threading.Thread(target=web_srv.serve_forever, daemon=True).start()

    try:
        import webview
    except ImportError:
        fatal("pywebview bulunamadi - arayuz penceresi acilamaz (pip install pywebview).")

    webview.create_window(
        f"THE MACHINE v{mn.VERSION}",
        f"http://127.0.0.1:{WEB_PORT}/",
        width=1600,
        height=1000,
        background_color="#050607",
    )
    try:
        webview.start()
    except Exception as exc:  # WebView2 yoksa vb. ham traceback yerine mesaj goster
        fatal(f"Pencere baslatilamadi: {exc}")


if __name__ == "__main__":
    main()
