import re, shutil
from pathlib import Path

SRC = Path.home() / "Downloads/mcp-tool-commander/server.py"
shutil.copy(SRC, str(SRC) + ".pre-native-gui.bak")
text = SRC.read_text(encoding="utf-8")

NEW_SHOW_GUI = '''# ---------------------------------------------------------------------------
# GUI display -- render HTML/SVG/CSS/JS in a NATIVE desktop window
# (Qt WebEngine via gui_window.py). Falls back to the default browser only if
# PyQt6-WebEngine is not installed.
# ---------------------------------------------------------------------------

_HERE = Path(__file__).resolve().parent


@mcp.tool()
def show_gui(
    html: str,
    title: str = "mcp-tool-commander GUI",
    output_path: str = "",
    width: int = 960,
    height: int = 720,
) -> str:
    """
    Show an HTML/SVG/CSS/JS visual in a native desktop window (like the
    permission popups -- no browser tabs or address bar). The call returns
    immediately; the window stays open until the user closes it.

    Supports anything a modern web engine can render: SVG diagrams, charts
    (Chart.js/D3/Plotly via CDN script tags), dashboards, forms, calculators,
    CSS animations, Canvas, WebGL, small single-page apps.

    NOTE: this is display-only. To collect the user's choices and get them
    back, use ask_question instead.

    Args:
        html:        complete, self-contained HTML document. Include
                     <!DOCTYPE html>; CSS/JS inline or via CDN tags.
        title:       window title (also used for the temp filename)
        output_path: optional path to also save the HTML permanently
                     (prompts the user for permission)
        width:       initial window width in pixels
        height:      initial window height in pixels
    """
    import sys
    import tempfile
    import webbrowser

    safe_stem = "".join(c if c.isalnum() or c in "-_ " else "_" for c in title)[:60].strip() or "gui"

    if output_path:
        perm = Path(output_path).expanduser()
        allowed, msg = permissions.request_file_permission(
            f"Save GUI file: {perm.name}", str(perm)
        )
        if not allowed:
            return _fmt_denied(msg)
        try:
            perm.parent.mkdir(parents=True, exist_ok=True)
            perm.write_text(html, encoding="utf-8")
        except OSError as e:
            return f"ERROR: could not write output_path: {e}"

    try:
        with tempfile.NamedTemporaryFile(
            mode="w", suffix=".html", prefix=f"{safe_stem}_", dir="/tmp",
            delete=False, encoding="utf-8",
        ) as tmp:
            tmp.write(html)
            tmp_path = tmp.name
    except OSError as e:
        return f"ERROR: could not create temp file: {e}"

    # --- preferred: native window ---
    native_note = ""
    try:
        proc = subprocess.Popen(
            [sys.executable, str(_HERE / "gui_window.py"), tmp_path, title, str(width), str(height)],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        try:
            proc.wait(timeout=2.0)
            native_note = f"native window failed to start (exit {proc.returncode}); "
        except subprocess.TimeoutExpired:
            result = f"Opened native window '{title}' ({len(html)} chars). It stays open until the user closes it."
            if output_path:
                result += f"\\nAlso saved to: {Path(output_path).expanduser()}"
            return result
    except OSError as e:
        native_note = f"native window failed to start ({e}); "

    # --- fallback: default browser ---
    try:
        subprocess.Popen(["xdg-open", tmp_path], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except FileNotFoundError:
        try:
            webbrowser.open(f"file://{tmp_path}")
        except Exception as e:
            return f"ERROR: {native_note}and browser fallback failed: {e}\\nFile written to: {tmp_path}"
    return f"{native_note}opened in the default browser instead: file://{tmp_path}"


'''

NEW_ASK = '''# ---------------------------------------------------------------------------
# ask_question -- native question window; BLOCKS until the user answers and
# returns their selections to the AI as JSON.
# ---------------------------------------------------------------------------

@mcp.tool()
def ask_question(
    title: str,
    questions: list,
    mode: str = "single_select",
    timeout: int = 600,
) -> str:
    """
    Ask the user one or more questions in a native desktop window (same style
    as the permission popups). The call BLOCKS until the user clicks Submit or
    closes the window, then returns their answers as JSON so you can act on
    them. If the question dicts include an "answer" key, each response is also
    graded (is_correct) and a score is included; omit "answer" to simply
    collect preferences/opinions.

    Question types -- set `mode` for all questions, or put a "type" key on an
    individual question to mix types in one window:

      single_select  one choice
        {"question": "Pick a language", "options": ["Python", "Rust"], "answer": "Python"}
      multi_select   several choices
        {"question": "Pick toppings", "options": ["Cheese", "Olives"], "answer": ["Cheese"]}
      fill_blank     short typed answer (graded case-insensitively)
        {"question": "Capital of France?", "answer": "Paris"}
      match          pair each left item with a right item (dropdown per row)
        {"question": "Match", "pairs": [{"left": "France", "right": "Paris"}]}
      text           free-form paragraph, never graded
        {"type": "text", "question": "Any other feedback?"}

    Returns JSON like:
      {"status": "submitted", "score": "2/3",
       "answers": [{"question": "...", "type": "...", "answer": ...,
                    "correct_answer": ..., "is_correct": true}, ...]}
    or {"status": "cancelled"} if the user closed the window.

    Args:
        title:     window title
        questions: list of question dicts (see above)
        mode:      default type for questions without their own "type"
        timeout:   max seconds to wait for the user (default 600)
    """
    import json
    import sys

    valid = {"single_select", "multi_select", "fill_blank", "match", "text"}
    if mode not in valid:
        return f"ERROR: unknown mode '{mode}'. Choose from: {', '.join(sorted(valid))}"
    if not questions:
        return "ERROR: questions list is empty"
    for i, q in enumerate(questions, 1):
        if not isinstance(q, dict):
            return f"ERROR: question {i} must be an object"
        t = q.get("type") or mode
        if t not in valid:
            return f"ERROR: question {i} has unknown type '{t}'"
        if t in ("single_select", "multi_select") and not q.get("options"):
            return f"ERROR: question {i} ({t}) needs an 'options' list"
        if t == "match" and not q.get("pairs"):
            return f"ERROR: question {i} (match) needs a 'pairs' list"

    payload = json.dumps({"title": title, "mode": mode, "questions": questions}, ensure_ascii=False)
    try:
        r = subprocess.run(
            [sys.executable, str(_HERE / "quiz_window.py")],
            input=payload, capture_output=True, text=True, timeout=timeout,
        )
    except subprocess.TimeoutExpired:
        return json.dumps({"status": "timeout", "message": f"user did not respond within {timeout}s"})
    except OSError as e:
        return f"ERROR: could not launch question window: {e}"

    if r.returncode != 0 or not r.stdout.strip():
        return f"ERROR: question window failed (exit {r.returncode}): {r.stderr.strip()[-600:]}"
    return r.stdout.strip()


'''

# --- replace show_gui section ---
a = text.index("# GUI display")
a = text.rfind("# " + "-" * 10, 0, a)           # start of the comment banner
b = text.index("# File writing / creation / editing")
b = text.rfind("# " + "-" * 10, 0, b)
text = text[:a] + NEW_SHOW_GUI + text[b:]

# --- replace ask_question section ---
a = text.index("# Interactive quiz / question tool")
a = text.rfind("# " + "-" * 10, 0, a)
b = text.index('if __name__ == "__main__":')
text = text[:a] + NEW_ASK + text[b:]

SRC.write_text(text, encoding="utf-8")
print("patched OK")
