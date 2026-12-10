"""
gui_window.py -- native window that renders HTML/SVG/CSS/JS (Qt WebEngine).

Usage: python gui_window.py <html_file> [title] [width] [height] [--back-input]

--back-input: the page can send data back to the caller. The window injects
  window.sendToAI(data)        -> sends any JSON-serialisable value and closes
  <form> submit (unhandled)    -> sends {"form": {...fields}} and closes
and this process prints one JSON line to stdout:
  {"status": "submitted", "data": ...}   or   {"status": "closed"}

Exits 3 if PyQt6-WebEngine is unavailable so the caller can fall back.
"""
import json
import os
import sys
from urllib.parse import unquote

try:
    from PyQt6.QtCore import QUrl
    from PyQt6.QtWebEngineCore import QWebEngineScript, QWebEngineSettings
    from PyQt6.QtWebEngineWidgets import QWebEngineView
    from PyQt6.QtWidgets import QApplication
except ImportError:
    sys.exit(3)

PREFIX = "MCPRESULT:"

BRIDGE_JS = r"""
(function () {
  if (window.sendToAI) return;
  const send = d => {
    document.title = "MCPRESULT:" + encodeURIComponent(JSON.stringify(d === undefined ? null : d));
  };
  window.sendToAI = send;
  // Plain <form> support: if the page did not handle the submit itself,
  // collect the fields and send them.
  document.addEventListener("submit", e => {
    if (e.defaultPrevented) return;
    e.preventDefault();
    const data = {};
    new FormData(e.target).forEach((v, k) => {
      if (typeof File !== "undefined" && v instanceof File) v = v.name;
      data[k] = (k in data) ? [].concat(data[k], v) : v;
    });
    send({ form: data });
  }, false);
})();
"""


def emit_and_exit(obj, code=0):
    # Exit without Qt teardown (WebEngine can crash during shutdown).
    sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\n")
    sys.stdout.flush()
    os._exit(code)


class View(QWebEngineView):
    def __init__(self, back_input):
        super().__init__()
        self.back_input = back_input

    def closeEvent(self, event):
        if self.back_input:
            emit_and_exit({"status": "closed"})
        os._exit(0)


def main():
    args = [a for a in sys.argv[1:] if a != "--back-input"]
    back_input = "--back-input" in sys.argv[1:]
    path = args[0]
    title = args[1] if len(args) > 1 else "mcp-tool-commander"
    width = int(args[2]) if len(args) > 2 else 960
    height = int(args[3]) if len(args) > 3 else 720

    app = QApplication(sys.argv[:1])
    view = View(back_input)
    s = view.settings()
    # Allow file:// pages to pull CDN scripts (Chart.js, D3, Three.js, ...)
    s.setAttribute(QWebEngineSettings.WebAttribute.LocalContentCanAccessRemoteUrls, True)
    s.setAttribute(QWebEngineSettings.WebAttribute.JavascriptCanOpenWindows, False)

    if back_input:
        script = QWebEngineScript()
        script.setName("mcp-bridge")
        script.setSourceCode(BRIDGE_JS)
        script.setInjectionPoint(QWebEngineScript.InjectionPoint.DocumentCreation)
        script.setWorldId(QWebEngineScript.ScriptWorldId.MainWorld)
        script.setRunsOnSubFrames(False)
        view.page().scripts().insert(script)

        def on_title(t):
            if t.startswith(PREFIX):
                try:
                    data = json.loads(unquote(t[len(PREFIX):]))
                except ValueError:
                    return
                emit_and_exit({"status": "submitted", "data": data})

        view.titleChanged.connect(on_title)

    view.setWindowTitle(title)
    view.resize(width, height)
    view.load(QUrl.fromLocalFile(path))
    view.show()
    view.raise_()
    view.activateWindow()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
