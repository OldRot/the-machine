import functools
import importlib.util
import sys
import threading
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent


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


def main():
    mn = load_node()
    if getattr(sys, "frozen", False):
        mn.FACE_MODEL = Path(sys._MEIPASS) / "models" / "face_landmarker.task"
        mn.ADMIN_TEMPLATE_PATH = Path(sys.executable).resolve().parent / "admin_template.json"
    threading.Thread(target=mn._node_worker, args=(4,), daemon=True).start()
    threading.Thread(target=mn._face_worker, daemon=True).start()
    threading.Thread(target=mn._etw_worker, daemon=True).start()
    threading.Thread(target=mn._k1_worker, daemon=True).start()
    api_srv = mn.ThreadingHTTPServer(("127.0.0.1", 8798), mn.NodeHandler)
    threading.Thread(target=api_srv.serve_forever, daemon=True).start()
    handler = functools.partial(QuietHandler, directory=str(frontend_dir()))
    web_srv = ThreadingHTTPServer(("127.0.0.1", 8777), handler)
    threading.Thread(target=web_srv.serve_forever, daemon=True).start()
    import webview

    webview.create_window(
        f"THE MACHINE v{mn.VERSION}",
        "http://127.0.0.1:8777/",
        width=1600,
        height=1000,
        background_color="#050607",
    )
    webview.start()


if __name__ == "__main__":
    main()
