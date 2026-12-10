"""
quiz_qt.py -- modern (HTML/CSS in Qt WebEngine) question window.

Same contract as quiz_window.py: JSON spec on stdin -> JSON result on stdout.
Exits 3 if PyQt6-WebEngine is unavailable so the caller can fall back to the
tkinter window.
"""
import json
import os
import sys
from urllib.parse import unquote

try:
    from PyQt6.QtCore import QTimer, QUrl
    from PyQt6.QtWebEngineCore import QWebEnginePage
    from PyQt6.QtWebEngineWidgets import QWebEngineView
    from PyQt6.QtWidgets import QApplication
except ImportError:
    sys.exit(3)

HTML = r'''<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<style>
:root{
  --bg:#f5f6fb; --card:#ffffff; --text:#1b1f33; --sub:#6b7190; --line:#e3e6f2;
  --accent:#5b5bf0; --accent-soft:#ecebff; --accent-text:#ffffff; --shadow:0 4px 24px rgba(30,35,80,.08);
}
@media (prefers-color-scheme: dark){
  :root{ --bg:#12141f; --card:#1c1f2e; --text:#eceefa; --sub:#9aa0c0; --line:#2b2f45;
         --accent:#7c7cff; --accent-soft:#272a4d; --accent-text:#10111c; --shadow:0 4px 24px rgba(0,0,0,.35); }
}
*{box-sizing:border-box;margin:0;padding:0}
html,body{height:100%}
body{font-family:system-ui,-apple-system,"Segoe UI",Roboto,"Noto Sans",sans-serif;background:var(--bg);color:var(--text);
     display:flex;flex-direction:column;overflow:hidden;font-size:15px;line-height:1.45}
header{padding:18px 28px 12px}
header h1{font-size:19px;font-weight:700;letter-spacing:-.01em}
.prog{display:flex;align-items:center;gap:12px;margin-top:10px}
.bar{flex:1;height:6px;border-radius:99px;background:var(--line);overflow:hidden}
.bar>i{display:block;height:100%;width:0;background:var(--accent);border-radius:99px;transition:width .25s ease}
.prog span{font-size:12.5px;color:var(--sub);white-space:nowrap}
main{flex:1;overflow-y:auto;padding:6px 28px 24px;display:flex;flex-direction:column;gap:16px}
.card{background:var(--card);border:1px solid var(--line);border-radius:16px;padding:20px 22px;box-shadow:var(--shadow);
      animation:rise .35s ease both}
@keyframes rise{from{opacity:0;transform:translateY(8px)}to{opacity:1;transform:none}}
.qn{font-size:11.5px;font-weight:700;letter-spacing:.08em;text-transform:uppercase;color:var(--accent)}
.qt{font-size:16.5px;font-weight:650;margin:6px 0 4px}
.hint{font-size:12.5px;color:var(--sub);margin-bottom:6px}
.opts{display:flex;flex-direction:column;gap:9px;margin-top:12px}
.opt{display:flex;align-items:center;gap:12px;padding:12px 14px;border:1.5px solid var(--line);border-radius:12px;cursor:pointer;
     background:transparent;color:var(--text);font:inherit;text-align:left;transition:all .15s ease}
.opt:hover{border-color:var(--accent);transform:translateY(-1px)}
.opt.on{border-color:var(--accent);background:var(--accent-soft)}
.mark{width:20px;height:20px;flex:none;border:2px solid var(--sub);border-radius:50%;display:grid;place-items:center;transition:all .15s}
.multi .mark{border-radius:6px}
.opt.on .mark{border-color:var(--accent);background:var(--accent)}
.opt.on .mark::after{content:"";width:7px;height:7px;border-radius:50%;background:var(--accent-text)}
.multi .opt.on .mark::after{width:5px;height:10px;border-radius:0;background:none;border:solid var(--accent-text);
     border-width:0 2.5px 2.5px 0;transform:rotate(45deg) translate(-1px,-1px)}
input[type=text],textarea{width:100%;margin-top:12px;padding:12px 14px;border:1.5px solid var(--line);border-radius:12px;
     background:transparent;color:var(--text);font:inherit;outline:none;transition:border .15s,box-shadow .15s}
textarea{min-height:110px;resize:vertical}
input[type=text]:focus,textarea:focus{border-color:var(--accent);box-shadow:0 0 0 4px var(--accent-soft)}
.mgrid{display:grid;grid-template-columns:1fr 1fr;gap:10px 22px;margin-top:12px}
.mcol{display:flex;flex-direction:column;gap:9px}
.mi{position:relative;padding:11px 14px;border:1.5px solid var(--line);border-radius:12px;cursor:pointer;background:transparent;
    color:var(--text);font:inherit;text-align:left;transition:all .15s;display:flex;align-items:center;justify-content:space-between;gap:8px}
.mi:hover{border-color:var(--accent)}
.mi.active{border-color:var(--accent);background:var(--accent-soft);box-shadow:0 0 0 4px var(--accent-soft)}
.mi.paired{border-color:var(--pc);background:color-mix(in srgb,var(--pc) 14%,transparent)}
.mi small{font-size:12px;color:var(--sub)}
.dot{width:12px;height:12px;border-radius:50%;background:var(--pc);flex:none}
footer{display:flex;justify-content:flex-end;gap:10px;padding:14px 28px;border-top:1px solid var(--line);background:var(--card)}
button.btn{font:inherit;font-weight:650;padding:10px 22px;border-radius:11px;border:1.5px solid var(--line);cursor:pointer;
     background:transparent;color:var(--text);transition:all .15s}
button.btn:hover{border-color:var(--accent)}
button.primary{background:var(--accent);border-color:var(--accent);color:var(--accent-text)}
button.primary:hover{filter:brightness(1.08);transform:translateY(-1px)}
</style></head>
<body>
<header><h1 id="title"></h1><div class="prog"><div class="bar"><i id="fill"></i></div><span id="count"></span></div></header>
<main id="main"></main>
<footer><button class="btn" id="cancel">Cancel</button><button class="btn primary" id="submit">Submit</button></footer>
<script>
const SPEC = __DATA__;
const COLORS = ["#5b5bf0","#e0457b","#16a34a","#f59e0b","#0ea5e9","#a855f7","#ef4444","#14b8a6"];
const T = q => q.type || SPEC.mode;
const el = (tag, cls, text) => { const e = document.createElement(tag); if (cls) e.className = cls; if (text != null) e.textContent = text; return e; };
const shuffle = a => { a = a.slice(); for (let i = a.length - 1; i > 0; i--) { const j = Math.floor(Math.random() * (i + 1)); [a[i], a[j]] = [a[j], a[i]]; } return a; };

const S = SPEC.questions.map(q => {
  const t = T(q);
  if (t === "multi_select") return { v: [] };
  if (t === "match") { const m = {}; (q.pairs || []).forEach(p => m[String(p.left)] = null);
                       return { map: m, active: null, rights: shuffle((q.pairs || []).map(p => String(p.right))) }; }
  if (t === "fill_blank" || t === "text") return { v: "" };
  return { v: null };
});

function answered(i) {
  const q = SPEC.questions[i], s = S[i], t = T(q);
  if (t === "multi_select") return s.v.length > 0;
  if (t === "match") return Object.values(s.map).some(x => x);
  if (t === "fill_blank" || t === "text") return s.v.trim() !== "";
  return s.v !== null;
}
function progress() {
  const n = SPEC.questions.filter((_, i) => answered(i)).length, tot = SPEC.questions.length;
  document.getElementById("fill").style.width = (tot ? n / tot * 100 : 0) + "%";
  document.getElementById("count").textContent = n + " of " + tot + " answered";
}

function render(i, card) {
  const q = SPEC.questions[i], s = S[i], t = T(q);
  card.replaceChildren();
  card.appendChild(el("div", "qn", "Question " + (i + 1) + " of " + SPEC.questions.length));
  if (q.question) card.appendChild(el("div", "qt", q.question));

  if (t === "single_select" || t === "multi_select") {
    if (t === "multi_select") card.appendChild(el("div", "hint", "Select all that apply"));
    const box = el("div", "opts" + (t === "multi_select" ? " multi" : ""));
    (q.options || []).forEach(o => {
      o = String(o);
      const on = t === "multi_select" ? s.v.includes(o) : s.v === o;
      const b = el("button", "opt" + (on ? " on" : "")); b.type = "button";
      b.appendChild(el("span", "mark")); b.appendChild(el("span", null, o));
      b.onclick = () => {
        if (t === "multi_select") s.v = s.v.includes(o) ? s.v.filter(x => x !== o) : s.v.concat(o);
        else s.v = o;
        render(i, card); progress();
      };
      box.appendChild(b);
    });
    card.appendChild(box);
  } else if (t === "fill_blank") {
    const inp = el("input"); inp.type = "text"; inp.placeholder = "Type your answer…"; inp.value = s.v;
    inp.oninput = () => { s.v = inp.value; progress(); };
    card.appendChild(inp);
  } else if (t === "text") {
    const ta = el("textarea"); ta.placeholder = "Type here…"; ta.value = s.v;
    ta.oninput = () => { s.v = ta.value; progress(); };
    card.appendChild(ta);
  } else if (t === "match") {
    card.appendChild(el("div", "hint", "Click an item on the left, then its match on the right. Click a paired item to undo."));
    const lefts = (q.pairs || []).map(p => String(p.left));
    const grid = el("div", "mgrid"), lc = el("div", "mcol"), rc = el("div", "mcol");
    const colorOf = l => COLORS[lefts.indexOf(l) % COLORS.length];
    const rightOwner = r => lefts.find(l => s.map[l] === r);
    lefts.forEach(l => {
      const paired = s.map[l];
      const b = el("button", "mi" + (s.active === l ? " active" : "") + (paired ? " paired" : "")); b.type = "button";
      if (paired) b.style.setProperty("--pc", colorOf(l));
      b.appendChild(el("span", null, l));
      if (paired) { b.appendChild(el("small", null, "→ " + paired)); }
      b.onclick = () => { if (paired) s.map[l] = null; else s.active = (s.active === l ? null : l); render(i, card); progress(); };
      lc.appendChild(b);
    });
    s.rights.forEach(r => {
      const owner = rightOwner(r);
      const b = el("button", "mi" + (owner ? " paired" : "")); b.type = "button";
      if (owner) b.style.setProperty("--pc", colorOf(owner));
      b.appendChild(el("span", null, r));
      if (owner) b.appendChild(el("span", "dot"));
      b.onclick = () => {
        if (s.active) { const prev = rightOwner(r); if (prev) s.map[prev] = null; s.map[s.active] = r; s.active = null; }
        else if (owner) { s.map[owner] = null; }
        render(i, card); progress();
      };
      rc.appendChild(b);
    });
    grid.appendChild(lc); grid.appendChild(rc); card.appendChild(grid);
  }
}

function values() {
  return SPEC.questions.map((q, i) => {
    const s = S[i], t = T(q);
    if (t === "multi_select") return (q.options || []).map(String).filter(o => s.v.includes(o));
    if (t === "match") return s.map;
    if (t === "fill_blank" || t === "text") return s.v.trim();
    return s.v;
  });
}
function send(obj) { document.title = "MCPRESULT:" + encodeURIComponent(JSON.stringify(obj)); }

document.getElementById("title").textContent = SPEC.title;
const main = document.getElementById("main");
SPEC.questions.forEach((_, i) => { const c = el("div", "card"); c.style.animationDelay = (i * 60) + "ms"; main.appendChild(c); render(i, c); });
progress();
document.getElementById("submit").onclick = () => send({ status: "submitted", values: values() });
document.getElementById("cancel").onclick = () => send({ status: "cancelled" });
document.addEventListener("keydown", e => { if (e.key === "Escape") send({ status: "cancelled" }); });
</script></body></html>
'''


def grade(spec, values):
    mode = spec.get("mode", "single_select")
    out_answers, graded, correct = [], 0, 0
    for q, val in zip(spec["questions"], values):
        qtype = q.get("type") or mode
        item = {"question": q.get("question", ""), "type": qtype, "answer": val}
        key, ok = None, None
        if qtype == "single_select" and "answer" in q:
            key, ok = q["answer"], val == q["answer"]
        elif qtype == "multi_select" and "answer" in q:
            key = q["answer"] if isinstance(q["answer"], list) else [q["answer"]]
            ok = sorted(val) == sorted(map(str, key))
        elif qtype == "fill_blank" and "answer" in q:
            key, ok = q["answer"], str(val).lower() == str(q["answer"]).strip().lower()
        elif qtype == "match" and q.get("pairs"):
            key = {str(p["left"]): str(p["right"]) for p in q["pairs"]}
            ok = val == key
        if ok is not None:
            item["correct_answer"], item["is_correct"] = key, ok
            graded += 1
            correct += 1 if ok else 0
        out_answers.append(item)
    out = {"status": "submitted", "answers": out_answers}
    if graded:
        out["score"] = f"{correct}/{graded}"
    return out


class Page(QWebEnginePage):
    """The page reports its result by setting document.title to
    'MCPRESULT:<urlencoded json>'; we pick it up via titleChanged."""

    PREFIX = "MCPRESULT:"

    def __init__(self, parent, on_result):
        super().__init__(parent)
        self.on_result = on_result
        self.titleChanged.connect(self._title)

    def _title(self, title):
        if title.startswith(self.PREFIX):
            self.on_result(json.loads(unquote(title[len(self.PREFIX):])))


class View(QWebEngineView):
    def __init__(self, on_close):
        super().__init__()
        self._on_close = on_close

    def closeEvent(self, event):
        self._on_close()
        super().closeEvent(event)


def main():
    spec = json.loads(sys.stdin.read())
    app = QApplication(sys.argv[:1])

    def emit_and_exit(res):
        # Write the result, then leave without Qt teardown: WebEngine can
        # crash when torn down, which would lose the answer.
        sys.stdout.write(json.dumps(res, ensure_ascii=False))
        sys.stdout.flush()
        os._exit(0)

    def finish(payload):
        if payload.get("status") == "submitted":
            emit_and_exit(grade(spec, payload.get("values", [])))
        emit_and_exit({"status": "cancelled"})

    view = View(lambda: emit_and_exit({"status": "cancelled"}))
    page = Page(view, finish)
    view.setPage(page)
    view.setWindowTitle(spec.get("title", "Question"))
    view.resize(780, 740)
    page.setHtml(HTML.replace("__DATA__", json.dumps(spec, ensure_ascii=False).replace("</", "<\\/")))
    view.show()
    view.raise_()
    view.activateWindow()
    app.exec()


if __name__ == "__main__":
    main()
