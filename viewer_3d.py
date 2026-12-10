"""
viewer_3d.py — 3D Model Viewer using PyQt6 WebEngine + Three.js.

Usage: python viewer_3d.py [model_path] [pinned] [width] [height] [x] [y]

Communication: stdin/stdout JSON messages for MCP integration.
- Receives: load_model, set_camera, set_model_transform, set_render_settings, capture, close_window
- Sends: model_loaded, screenshot, window_config, close_window
"""
import json
import os
import sys
import threading
import time
from pathlib import Path
from urllib.parse import unquote
from http.server import HTTPServer, SimpleHTTPRequestHandler

try:
    from PyQt6.QtCore import QTimer, QUrl, Qt, QSettings, pyqtSignal, QObject
    from PyQt6.QtWebEngineCore import QWebEnginePage, QWebEngineSettings
    from PyQt6.QtWebEngineWidgets import QWebEngineView
    from PyQt6.QtWidgets import QApplication
except ImportError:
    sys.exit(3)


class Bridge(QObject):
    """Bridge for receiving messages from JavaScript."""
    message_received = pyqtSignal(str)

    def __init__(self):
        super().__init__()
        self.window_pinned = False

    def send_to_ai(self, data):
        """Called from JS via window.sendToAI()"""
        self.message_received.emit(json.dumps(data))


class Page(QWebEnginePage):
    """Custom page to capture console logs and handle navigation."""

    def __init__(self, bridge, parent=None):
        super().__init__(parent)
        self.bridge = bridge
        self.titleChanged.connect(self._on_title_changed)

    def _on_title_changed(self, title):
        if title.startswith("MCPRESULT:"):
            try:
                data = json.loads(unquote(title[len("MCPRESULT:"):]))
                self.bridge.message_received.emit(json.dumps(data))
            except Exception:
                pass

    def javaScriptConsoleMessage(self, level, message, line, source):
        # Forward console.log to stderr for debugging
        print(f"[JS Console] {message}", file=sys.stderr)


def emit_and_exit(obj, code=0):
    sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\n")
    sys.stdout.flush()
    os._exit(code)


class View(QWebEngineView):
    def __init__(self, bridge, on_close):
        super().__init__()
        self.bridge = bridge
        self._on_close = on_close
        self.setContextMenuPolicy(Qt.ContextMenuPolicy.NoContextMenu)

    def closeEvent(self, event):
        if self.bridge and hasattr(self.bridge, 'window_pinned') and self.bridge.window_pinned:
            event.ignore()
            return
        self._on_close()
        super().closeEvent(event)


_heartbeat_timer = None
_view_ref = None


def main():
    # Parse arguments
    args = sys.argv[1:]
    model_path = args[0] if len(args) > 0 else None
    pinned = args[1].lower() == 'true' if len(args) > 1 else True
    width = int(args[2]) if len(args) > 2 else 1280
    height = int(args[3]) if len(args) > 3 else 800
    x = int(args[4]) if len(args) > 4 else -1
    y = int(args[5]) if len(args) > 5 else -1

    app = QApplication(sys.argv[:1])
    app.setApplicationName("MCP 3D Viewer")

    # Settings persistence
    settings = QSettings("MCPToolCommander", "Viewer3D")
    geometry = settings.value("geometry")
    if geometry and x == -1 and y == -1:
        try:
            x, y, w, h = geometry
            width, height = w, h
        except Exception:
            pass

    bridge = Bridge()
    bridge.window_pinned = pinned

    def on_message(json_str):
        try:
            msg = json.loads(json_str)
            action = msg.get('action')
            payload = msg.get('payload', {})

            if action == 'load_model':
                view.page().runJavaScript(f"window.loadModel({json.dumps(payload.get('path'))})")
            elif action == 'set_camera':
                view.page().runJavaScript(f"""
                    if (window.applyCameraFromServer) window.applyCameraFromServer({json.dumps(payload)});
                """)
            elif action == 'set_model_transform':
                view.page().runJavaScript(f"""
                    if (window.applyModelFromServer) window.applyModelFromServer({json.dumps(payload)});
                """)
            elif action == 'set_render_settings':
                view.page().runJavaScript(f"""
                    if (window.updateRenderFromServer) window.updateRenderFromServer({json.dumps(payload)});
                """)
            elif action == 'capture':
                view.page().runJavaScript("window.takeScreenshot()")
            elif action == 'close_window':
                emit_and_exit({"status": "closed"})
            elif action == 'get_state':
                pass
            elif action == 'poll':
                pass
        except Exception as e:
            print(f"Error handling message: {e}", file=sys.stderr)

    bridge.message_received.connect(on_message)

    page = Page(bridge)
    view = View(bridge, lambda: emit_and_exit({"status": "closed"}))
    view.setPage(page)

    # Configure WebEngine for local file access
    s = view.settings()
    s.setAttribute(QWebEngineSettings.WebAttribute.LocalContentCanAccessRemoteUrls, True)
    s.setAttribute(QWebEngineSettings.WebAttribute.JavascriptCanOpenWindows, False)
    s.setAttribute(QWebEngineSettings.WebAttribute.JavascriptCanAccessClipboard, True)
    s.setAttribute(QWebEngineSettings.WebAttribute.WebGLEnabled, True)
    s.setAttribute(QWebEngineSettings.WebAttribute.LocalContentCanAccessFileUrls, True)

    # Load HTML
    html_path = Path(__file__).parent / "viewer_3d.html"
    if not html_path.exists():
        print("ERROR: viewer_3d.html not found", file=sys.stderr)
        sys.exit(1)
    
    html = html_path.read_text(encoding='utf-8')
    
    # Start local HTTP server for model if provided
    model_server = None
    model_url = None
    if model_path:
        model_server = ModelHTTPServer(model_path)
        model_server.start()
        model_url = model_server.get_model_url()
        # Inject model URL into HTML
        html = html.replace(
            'const params = new URLSearchParams(window.location.search);',
            f'const params = new URLSearchParams(window.location.search);\n'
            f'if (!params.has("model")) params.set("model", {json.dumps(model_url)});'
        )

    def on_load_finished(ok):
        print(f"[Viewer] on_load_finished: ok={ok}", file=sys.stderr)
        if ok:
            # Window setup
            view.setWindowTitle("3D Model Viewer — MCP Tool Commander")
            view.resize(width, height)
            if x >= 0 and y >= 0:
                view.move(x, y)
            else:
                # Center on screen
                screen = app.primaryScreen().availableGeometry()
                view.move((screen.width() - width) // 2, (screen.height() - height) // 2)

            print("[Viewer] Calling view.show()", file=sys.stderr)
            view.show()
            print("[Viewer] view.show() returned", file=sys.stderr)
            view.raise_()
            print("[Viewer] view.raise_() done", file=sys.stderr)
            view.activateWindow()
            print("[Viewer] view.activateWindow() done", file=sys.stderr)

            # Save geometry on move/resize
            def save_geometry():
                geo = view.geometry()
                settings.setValue("geometry", [geo.x(), geo.y(), geo.width(), geo.height()])
            view.moveEvent = lambda e: (save_geometry(), QWebEngineView.moveEvent(view, e))
            view.resizeEvent = lambda e: (save_geometry(), QWebEngineView.resizeEvent(view, e))

            # Wait for init to complete (viewerApp.isReady = true)
            def wait_for_ready():
                try:
                    view.page().runJavaScript("window.viewerApp?.isReady === true", 
                        lambda result: on_ready(result))
                except Exception as e:
                    print(f"Error checking ready: {e}", file=sys.stderr)

            def on_ready(is_ready):
                if is_ready:
                    print("[Viewer] init completed, viewer ready", file=sys.stderr)
                    # Start stdin reader thread for server messages
                    def read_stdin():
                        for line in sys.stdin:
                            line = line.strip()
                            if line:
                                try:
                                    msg = json.loads(line)
                                    js = f"window.handleServerMessage({json.dumps(msg)})"
                                    view.page().runJavaScript(js)
                                except Exception as e:
                                    print(f"Error parsing stdin: {e}", file=sys.stderr)

                    stdin_thread = threading.Thread(target=read_stdin, daemon=True)
                    stdin_thread.start()
                else:
                    # Check again in 100ms
                    QTimer.singleShot(100, wait_for_ready)

            # Start checking for readiness
            QTimer.singleShot(100, wait_for_ready)
            
            # Heartbeat to keep app alive - store as global to prevent GC
            global _heartbeat_timer
            _heartbeat_timer = QTimer()
            _heartbeat_timer.timeout.connect(lambda: print(f"[Viewer] Heartbeat - process alive, pid={os.getpid()}", file=sys.stderr))
            print("[Viewer] Starting heartbeat timer", file=sys.stderr)
            _heartbeat_timer.start(5000)
        else:
            print("Failed to load HTML", file=sys.stderr)
            emit_and_exit({"status": "error", "message": "Failed to load window"})

    page.loadFinished.connect(on_load_finished)
    page.setHtml(html)

    # Keep reference to view to prevent GC
    global _view_ref
    _view_ref = view

    print("[Viewer] Starting app.exec()", file=sys.stderr)
    try:
        sys.exit(app.exec())
    except Exception as e:
        print(f"[Viewer] Exception in app.exec(): {e}", file=sys.stderr)
        import traceback
        traceback.print_exc()
        sys.exit(1)


class CORSRequestHandler(SimpleHTTPRequestHandler):
    """HTTP request handler with CORS headers."""
    def end_headers(self):
        self.send_header('Access-Control-Allow-Origin', '*')
        self.send_header('Access-Control-Allow-Methods', 'GET, OPTIONS')
        self.send_header('Access-Control-Allow-Headers', 'Content-Type')
        super().end_headers()
    
    def do_OPTIONS(self):
        self.send_response(200)
        self.end_headers()


class ModelHTTPServer:
    """Simple HTTP server to serve model files with CORS support."""
    def __init__(self, model_path: str):
        self.model_path = Path(model_path).resolve()
        self.model_dir = self.model_path.parent
        self.port = 0
        self.server = None
        self.thread = None
        self.base_url = ""
        
    def start(self):
        """Start the HTTP server in a background thread."""
        os.chdir(self.model_dir)
        self.server = HTTPServer(('localhost', 0), CORSRequestHandler)
        self.port = self.server.server_port
        self.base_url = f"http://localhost:{self.port}"
        
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        print(f"[Viewer] Model server started at {self.base_url}", file=sys.stderr)
        
    def get_model_url(self) -> str:
        """Get the URL for the model file."""
        return f"{self.base_url}/{self.model_path.name}"
    
    def stop(self):
        if self.server:
            self.server.shutdown()
            self.server.server_close()


if __name__ == "__main__":
    main()