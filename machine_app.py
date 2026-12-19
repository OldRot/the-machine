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
    threading.Thread(target=mn._node_worker, args=(4,), daemon=True).start()
    threading.Thread(target=mn._face_worker, daemon=True).start()
    threading.Thread(target=mn._etw_worker, daemon=True).start()
    threading.Thread(target=mn._k1_worker, daemon=True).start()
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


def main():
    mn = load_node()
    if getattr(sys, "frozen", False):
        mn.FACE_MODEL = Path(sys._MEIPASS) / "models" / "face_landmarker.task"
        mn.ADMIN_TEMPLATE_PATH = Path(sys.executable).resolve().parent / "admin_template.json"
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
