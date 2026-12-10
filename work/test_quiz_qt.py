import json, os, sys
pass
sys.path.insert(0, os.path.expanduser("~/Downloads/mcp-tool-commander"))
import io
import quiz_qt
from PyQt6.QtCore import QTimer

spec = {"title": "Headless", "mode": "single_select", "questions": [
    {"question": "Pick", "options": ["A", "B"], "answer": "B"},
    {"question": "Multi", "options": ["x", "y", "z"], "answer": ["x", "z"], "type": "multi_select"},
    {"question": "Fill", "answer": "stdio", "type": "fill_blank"},
    {"question": "Match", "type": "match", "pairs": [{"left": "France", "right": "Paris"}, {"left": "Japan", "right": "Tokyo"}]},
    {"question": "Feedback", "type": "text"},
]}

JS = r"""
(function(){
  const cards = document.querySelectorAll('.card');
  const click = (card, txt) => [...card.querySelectorAll('button')].find(b => b.textContent.trim().startsWith(txt)).click();
  click(cards[0], 'B');
  click(cards[1], 'x'); click(cards[1], 'z');
  const inp = cards[2].querySelector('input'); inp.value = 'STDIO'; inp.dispatchEvent(new Event('input'));
  click(cards[3], 'France'); click(cards[3], 'Paris');
  click(cards[3], 'Japan');  click(cards[3], 'Tokyo');
  const ta = cards[4].querySelector('textarea'); ta.value = 'looks <b>great</b>'; ta.dispatchEvent(new Event('input'));
  const prog = document.getElementById('count').textContent;
  document.getElementById('submit').click();
  return prog;
})()
"""

sys.stdin = io.StringIO(json.dumps(spec))
orig_setHtml = quiz_qt.Page.setHtml

def patched(self, html, *a, **k):
    orig_setHtml(self, html, *a, **k)
    self.loadFinished.connect(lambda ok: self.runJavaScript(JS, lambda r: print("progress:", r, file=sys.stderr)))
quiz_qt.Page.setHtml = patched
import traceback, faulthandler
faulthandler.enable()
_orig_anr = quiz_qt.Page.acceptNavigationRequest
def _anr(self, url, t, m):
    print("NAV:", url.scheme(), len(url.toString()), file=sys.stderr, flush=True)
    try:
        return _orig_anr(self, url, t, m)
    except BaseException:
        traceback.print_exc(); raise
quiz_qt.Page.acceptNavigationRequest = _anr
QTimer.singleShot(15000, lambda: (print("TIMEOUT", file=sys.stderr), os._exit(9)))
quiz_qt.main()
