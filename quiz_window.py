"""
quiz_window.py -- native (tkinter) question window for mcp-tool-commander.

Reads JSON from stdin:  {"title": str, "mode": str, "questions": [...]}
Writes JSON to stdout:  {"status": "submitted"|"cancelled", "answers": [...], ...}

Runs as its own process so Tk gets a clean main thread. Blocks until the user
submits or closes the window.

Question types (per-question "type" overrides the global mode):
  single_select  options + optional answer(str)
  multi_select   options + optional answer(list)
  fill_blank     optional answer(str)
  match          pairs [{left,right}]
  text           free-form paragraph answer (no grading)
"""
import json
import random
import sys
import tkinter as tk
from tkinter import ttk


def main():
    spec = json.loads(sys.stdin.read())
    title = spec.get("title", "Question")
    default_mode = spec.get("mode", "single_select")
    questions = spec.get("questions", [])

    root = tk.Tk()
    root.title(title)
    root.geometry("720x640")
    root.minsize(520, 360)
    try:
        root.attributes("-topmost", True)
        root.after(400, lambda: root.attributes("-topmost", False))
    except tk.TclError:
        pass

    style = ttk.Style(root)
    try:
        style.theme_use("clam")
    except tk.TclError:
        pass
    style.configure("Q.TLabel", font=("TkDefaultFont", 11, "bold"))
    style.configure("N.TLabel", foreground="#666666")

    # ---- scrollable body ----
    outer = ttk.Frame(root)
    outer.pack(fill="both", expand=True)
    canvas = tk.Canvas(outer, highlightthickness=0)
    vbar = ttk.Scrollbar(outer, orient="vertical", command=canvas.yview)
    body = ttk.Frame(canvas, padding=(18, 14))
    body_id = canvas.create_window((0, 0), window=body, anchor="nw")
    canvas.configure(yscrollcommand=vbar.set)
    vbar.pack(side="right", fill="y")
    canvas.pack(side="left", fill="both", expand=True)

    wrap = {"len": 640}

    def on_body_cfg(_e):
        canvas.configure(scrollregion=canvas.bbox("all"))

    def on_canvas_cfg(e):
        canvas.itemconfigure(body_id, width=e.width)
        wrap["len"] = max(300, e.width - 60)
        for w in wrappable:
            w.configure(wraplength=wrap["len"])

    body.bind("<Configure>", on_body_cfg)
    canvas.bind("<Configure>", on_canvas_cfg)

    def wheel(e):
        if e.num == 4:
            canvas.yview_scroll(-2, "units")
        elif e.num == 5:
            canvas.yview_scroll(2, "units")
        else:
            canvas.yview_scroll(-1 if e.delta > 0 else 1, "units")

    for seq in ("<MouseWheel>", "<Button-4>", "<Button-5>"):
        root.bind_all(seq, wheel)

    wrappable = []
    getters = []  # one callable per question -> answer value

    for qi, q in enumerate(questions):
        qtype = q.get("type") or default_mode
        box = ttk.LabelFrame(body, text=f" {qi + 1} / {len(questions)} ", padding=12)
        box.pack(fill="x", pady=(0, 12))

        qtext = q.get("question", "")
        if qtext:
            lbl = ttk.Label(box, text=qtext, style="Q.TLabel", justify="left", wraplength=wrap["len"])
            lbl.pack(anchor="w", pady=(0, 8))
            wrappable.append(lbl)

        if qtype == "single_select":
            var = tk.StringVar(value="")
            for opt in q.get("options", []):
                ttk.Radiobutton(box, text=str(opt), value=str(opt), variable=var).pack(anchor="w", pady=2)
            getters.append(lambda var=var: var.get() or None)

        elif qtype == "multi_select":
            ttk.Label(box, text="Select all that apply", style="N.TLabel").pack(anchor="w")
            vars_ = []
            for opt in q.get("options", []):
                v = tk.BooleanVar(value=False)
                ttk.Checkbutton(box, text=str(opt), variable=v).pack(anchor="w", pady=2)
                vars_.append((str(opt), v))
            getters.append(lambda vars_=vars_: [o for o, v in vars_ if v.get()])

        elif qtype == "fill_blank":
            var = tk.StringVar()
            ttk.Entry(box, textvariable=var).pack(fill="x")
            getters.append(lambda var=var: var.get().strip())

        elif qtype == "text":
            t = tk.Text(box, height=5, wrap="word")
            t.pack(fill="x")
            getters.append(lambda t=t: t.get("1.0", "end").strip())

        elif qtype == "match":
            pairs = q.get("pairs", [])
            rights = [str(p["right"]) for p in pairs]
            choices = rights[:]
            random.shuffle(choices)
            grid = ttk.Frame(box)
            grid.pack(fill="x")
            grid.columnconfigure(1, weight=1)
            rows = []
            for ri, p in enumerate(pairs):
                ttk.Label(grid, text=str(p["left"])).grid(row=ri, column=0, sticky="w", padx=(0, 12), pady=3)
                ttk.Label(grid, text="\u2192").grid(row=ri, column=1, sticky="w")
                v = tk.StringVar(value="")
                cb = ttk.Combobox(grid, textvariable=v, values=choices, state="readonly", width=30)
                cb.grid(row=ri, column=2, sticky="e", pady=3)
                rows.append((str(p["left"]), v))
            getters.append(lambda rows=rows: {l: (v.get() or None) for l, v in rows})

        else:
            ttk.Label(box, text=f"(unsupported question type: {qtype})").pack(anchor="w")
            getters.append(lambda: None)

    result = {"status": "cancelled"}

    def submit():
        result["status"] = "submitted"
        result["values"] = [g() for g in getters]
        root.destroy()

    def cancel():
        root.destroy()

    # ---- footer ----
    footer = ttk.Frame(root, padding=(14, 10))
    footer.pack(side="bottom", fill="x")
    ttk.Button(footer, text="Submit", command=submit).pack(side="right")
    ttk.Button(footer, text="Cancel", command=cancel).pack(side="right", padx=8)
    root.protocol("WM_DELETE_WINDOW", cancel)
    root.bind("<Escape>", lambda e: cancel())

    root.mainloop()

    # ---- build output (grade only where an answer key was supplied) ----
    out = {"status": result["status"], "answers": []}
    if result["status"] == "submitted":
        graded = correct = 0
        for q, val in zip(questions, result["values"]):
            qtype = q.get("type") or default_mode
            item = {"question": q.get("question", ""), "type": qtype, "answer": val}
            key = None
            ok = None
            if qtype == "single_select" and "answer" in q:
                key = q["answer"]
                ok = val == key
            elif qtype == "multi_select" and "answer" in q:
                key = q["answer"] if isinstance(q["answer"], list) else [q["answer"]]
                ok = sorted(val) == sorted(map(str, key))
            elif qtype == "fill_blank" and "answer" in q:
                key = q["answer"]
                ok = str(val).lower() == str(key).strip().lower()
            elif qtype == "match" and q.get("pairs"):
                key = {str(p["left"]): str(p["right"]) for p in q["pairs"]}
                ok = val == key
            if ok is not None:
                item["correct_answer"] = key
                item["is_correct"] = ok
                graded += 1
                correct += 1 if ok else 0
            out["answers"].append(item)
        if graded:
            out["score"] = f"{correct}/{graded}"
    json.dump(out, sys.stdout, ensure_ascii=False)


if __name__ == "__main__":
    main()
