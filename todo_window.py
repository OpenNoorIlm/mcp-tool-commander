"""
todo_window.py -- Modern PyQt6 WebEngine window for Todo/Goal management.

Usage: python todo_window.py [goal_id] [pinned] [width] [height] [x] [y]

Communication: stdin/stdout JSON messages for MCP integration.
- Receives: state_update, goal_update, todo_update, window_config
- Sends: action messages (create_todo, update_todo, delete_todo, reorder, etc.)
"""
import json
import os
import sys
import threading
import time
from urllib.parse import unquote

try:
    from PyQt6.QtCore import QTimer, QUrl, Qt, QSettings, pyqtSignal, QObject
    from PyQt6.QtWebEngineCore import QWebEnginePage, QWebEngineSettings
    from PyQt6.QtWebEngineWidgets import QWebEngineView
    from PyQt6.QtWidgets import QApplication
except ImportError:
    sys.exit(3)

PREFIX = "MCPRESULT:"
PREFIX_JS = "MCPRESULT:"


class Bridge(QObject):
    """Bridge for receiving messages from JavaScript."""
    message_received = pyqtSignal(str)

    def __init__(self):
        super().__init__()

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
        if title.startswith(PREFIX):
            try:
                data = json.loads(unquote(title[len(PREFIX):]))
                self.bridge.message_received.emit(json.dumps(data))
            except Exception:
                pass

    def javaScriptConsoleMessage(self, level, message, line, source):
        # Forward console.log to stderr for debugging
        print(f"[JS Console] {message}", file=sys.stderr)


HTML = r'''<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<style>
:root{
  --bg:#f8f9fc; --card:#ffffff; --text:#1a1d2e; --sub:#6e7491; --line:#e4e7f0;
  --accent:#5c6bc0; --accent-soft:#eef0fb; --accent-text:#ffffff;
  --success:#2e7d32; --success-soft:#e8f5e9; --warning:#f57f17; --warning-soft:#fff8e1;
  --danger:#c62828; --danger-soft:#fdeaea; --shadow:0 4px 24px rgba(30,35,80,.08);
  --radius:12px; --radius-sm:8px; --transition:all .15s ease;
  --sidebar-w:280px; --header-h:56px;
}
@media (prefers-color-scheme: dark){
  :root{ --bg:#0f111a; --card:#181b28; --text:#eef0fb; --sub:#9aa3c0; --line:#2a2f45;
         --accent:#7986cb; --accent-soft:#1f2338; --success:#4caf50; --success-soft:#1b3d1c;
         --warning:#ffb300; --warning-soft:#3d2f00; --danger:#ef5350; --danger-soft:#3d1a1a;
         --shadow:0 4px 24px rgba(0,0,0,.4); }
}
*{box-sizing:border-box;margin:0;padding:0}
html,body{height:100%;overflow:hidden}
body{
  font-family:system-ui,-apple-system,"Segoe UI",Roboto,"Noto Sans",sans-serif;
  background:var(--bg);color:var(--text);font-size:14px;line-height:1.5;
  display:flex;flex-direction:column;
}
.hidden{display:none!important}

/* Header */
header{
  height:var(--header-h);display:flex;align-items:center;justify-content:space-between;
  padding:0 16px;background:var(--card);border-bottom:1px solid var(--line);
  position:relative;z-index:10;flex-shrink:0;
}
header h1{font-size:15px;font-weight:700;letter-spacing:-.01em;display:flex;align-items:center;gap:8px}
header h1::before{content:"📋";font-size:18px}
.header-actions{display:flex;align-items:center;gap:8px}
.icon-btn{
  width:32px;height:32px;border:none;border-radius:8px;background:transparent;color:var(--sub);
  cursor:pointer;display:flex;align-items:center;justify-content:center;font-size:16px;transition:var(--transition);
}
.icon-btn:hover{background:var(--line);color:var(--text)}
.icon-btn.active{background:var(--accent-soft);color:var(--accent)}
.icon-btn:focus-visible{outline:2px solid var(--accent);outline-offset:2px}
.icon-btn[disabled]{opacity:.4;cursor:not-allowed}

/* Main Layout */
main{flex:1;display:flex;overflow:hidden;position:relative}

/* Sidebar - Goals */
.sidebar{
  width:var(--sidebar-w);min-width:240px;max-width:360px;background:var(--card);
  border-right:1px solid var(--line);display:flex;flex-direction:column;flex-shrink:0;
  transition:width .2s ease;
}
.sidebar.collapsed{width:0;min-width:0;border-right:none;overflow:hidden}
.sidebar-header{padding:12px 16px;border-bottom:1px solid var(--line);display:flex;align-items:center;justify-content:space-between}
.sidebar-title{font-weight:600;font-size:13px;text-transform:uppercase;letter-spacing:.08em;color:var(--sub)}
.sidebar-search{padding:12px 16px;border-bottom:1px solid var(--line)}
.search-input{
  width:100%;padding:10px 12px;border:1.5px solid var(--line);border-radius:var(--radius-sm);
  background:var(--bg);color:var(--text);font:inherit;outline:none;transition:var(--transition);
}
.search-input:focus{border-color:var(--accent);box-shadow:0 0 0 3px var(--accent-soft)}
.sidebar-content{flex:1;overflow-y:auto;padding:8px}
.goal-list{display:flex;flex-direction:column;gap:6px}
.goal-item{
  background:var(--bg);border:1.5px solid var(--line);border-radius:var(--radius);
  padding:12px;cursor:pointer;transition:var(--transition);position:relative;
  animation:rise .3s ease both;
}
@keyframes rise{from{opacity:0;transform:translateY(6px)}to{opacity:1;transform:none}}
.goal-item:hover{border-color:var(--accent);transform:translateY(-1px);box-shadow:var(--shadow)}
.goal-item.active{border-color:var(--accent);background:var(--accent-soft);box-shadow:0 0 0 3px var(--accent-soft)}
.goal-item.dragging{opacity:.5;transform:rotate(2deg)}
.goal-header{display:flex;align-items:flex-start;justify-content:space-between;gap:8px;margin-bottom:8px}
.goal-title{font-weight:600;font-size:14px;line-height:1.3;word-break:break-word}
.goal-priority{
  width:8px;height:8px;border-radius:50%;flex-shrink:0;margin-top:3px;
  background:var(--priority-color,var(--accent));
}
.goal-meta{display:flex;align-items:center;gap:12px;font-size:12px;color:var(--sub)}
.goal-progress{flex:1;height:4px;background:var(--line);border-radius:99px;overflow:hidden;position:relative}
.goal-progress::after{
  content:"";display:block;height:100%;width:var(--progress,0%);background:var(--accent);
  border-radius:99px;transition:width .3s ease;
}
.goal-tags{display:flex;flex-wrap:wrap;gap:4px;margin-top:8px}
.tag{font-size:11px;padding:2px 8px;background:var(--line);border-radius:99px;color:var(--sub)}
.goal-menu{position:absolute;top:8px;right:8px;opacity:0;transition:opacity .15s}
.goal-item:hover .goal-menu{opacity:1}

/* Main Content - Todos */
.content{flex:1;display:flex;flex-direction:column;overflow:hidden;background:var(--bg)}
.content-header{
  padding:16px 20px;background:var(--card);border-bottom:1px solid var(--line);flex-shrink:0;
  display:flex;align-items:center;justify-content:space-between;gap:16px;
}
.content-title{font-size:16px;font-weight:700;letter-spacing:-.01em}
.content-actions{display:flex;align-items:center;gap:8px}
.btn{
  padding:8px 16px;border:1.5px solid var(--line);border-radius:var(--radius-sm);
  background:transparent;color:var(--text);font:inherit;font-weight:600;cursor:pointer;
  transition:var(--transition);display:flex;align-items:center;gap:6px;
}
.btn:hover{border-color:var(--accent)}
.btn.primary{background:var(--accent);border-color:var(--accent);color:var(--accent-text)}
.btn.primary:hover{filter:brightness(1.05);transform:translateY(-1px)}
.btn.small{padding:6px 12px;font-size:13px}
.todo-search{flex:1;max-width:400px}
.todo-search input{
  width:100%;padding:8px 12px;border:1.5px solid var(--line);border-radius:var(--radius-sm);
  background:var(--bg);color:var(--text);font:inherit;font-size:13px;outline:none;
  transition:var(--transition);
}
.todo-search input:focus{border-color:var(--accent);box-shadow:0 0 0 3px var(--accent-soft)}

/* Todo List */
.todo-list-container{flex:1;overflow-y:auto;padding:16px 20px}
.todo-list{display:flex;flex-direction:column;gap:8px}
.todo-item{
  background:var(--card);border:1.5px solid var(--line);border-radius:var(--radius);
  padding:14px 16px;display:flex;align-items:flex-start;gap:12px;transition:var(--transition);
  animation:rise .3s ease both;
}
.todo-item:hover{border-color:var(--accent);box-shadow:var(--shadow)}
.todo-item.dragging{opacity:.5;transform:rotate(2deg)}
.todo-item.completed .todo-title{text-decoration:line-through;color:var(--sub)}
.todo-checkbox{
  width:22px;height:22px;border:2px solid var(--line);border-radius:6px;flex-shrink:0;
  display:grid;place-items:center;cursor:pointer;transition:var(--transition);
  background:var(--bg);margin-top:2px;
}
.todo-item:not(.completed):hover .todo-checkbox{border-color:var(--accent)}
.todo-checkbox.checked{border-color:var(--success);background:var(--success);color:white}
.todo-checkbox.checked::after{content:"✓";font-size:12px;font-weight:bold}
.todo-content{flex:1;min-width:0}
.todo-title{font-weight:600;font-size:14px;line-height:1.4;word-break:break-word}
.todo-desc{font-size:13px;color:var(--sub);margin-top:4px;line-height:1.4}
.todo-meta{display:flex;align-items:center;gap:10px;margin-top:10px;flex-wrap:wrap}
.priority-badge{
  font-size:11px;padding:3px 8px;border-radius:99px;font-weight:600;text-transform:uppercase;
}
.priority-0{background:#fee;color:#c00;border:1px solid #fcc}
.priority-1{background:#ffe8e8;color:#b00;border:1px solid #fcc}
.priority-2{background:#fff8e1;color:#b80;border:1px solid #ffe082}
.priority-3{background:#e8f5e9;color:#2e7d32;border:1px solid #a5d6a7}
.todo-tags{display:flex;flex-wrap:wrap;gap:4px}
.todo-tag{font-size:11px;padding:2px 8px;background:var(--line);border-radius:99px;color:var(--sub)}
.due-date{font-size:12px;color:var(--sub);display:flex;align-items:center;gap:4px}
.due-date.overdue{color:var(--danger);font-weight:600}
.progress-bar{flex:1;max-width:200px;height:4px;background:var(--line);border-radius:99px;overflow:hidden}
.progress-bar>i{display:block;height:100%;width:var(--progress,0%);background:var(--accent);transition:width .3s ease}
.todo-menu{opacity:0;transition:opacity .15s}
.todo-item:hover .todo-menu{opacity:1}

/* Empty States */
.empty-state{
  flex:1;display:flex;flex-direction:column;align-items:center;justify-content:center;
  color:var(--sub);text-align:center;padding:40px 20px;
}
.empty-state svg{width:64px;height:64px;margin-bottom:16px;opacity:.5}
.empty-state h3{font-size:16px;font-weight:600;margin-bottom:8px;color:var(--text)}
.empty-state p{font-size:13px;max-width:300px}

/* Modal */
.modal-overlay{
  position:fixed;inset:0;background:rgba(0,0,0,.4);display:flex;align-items:center;justify-content:center;
  z-index:100;opacity:0;pointer-events:none;transition:opacity .2s ease;
}
.modal-overlay.visible{opacity:1;pointer-events:auto}
.modal{
  background:var(--card);border:1px solid var(--line);border-radius:16px;padding:24px;
  width:100%;max-width:480px;max-height:90vh;overflow-y:auto;
  transform:scale(.95);transition:transform .2s ease;box-shadow:var(--shadow);
}
.modal-overlay.visible .modal{transform:scale(1)}
.modal-header{display:flex;align-items:center;justify-content:space-between;margin-bottom:20px}
.modal-title{font-size:18px;font-weight:700}
.modal-close{width:32px;height:32px;border:none;border-radius:8px;background:var(--line);color:var(--sub);cursor:pointer;font-size:18px;line-height:1}
.modal-close:hover{background:var(--accent);color:white}
.form-group{margin-bottom:16px}
.form-label{display:block;font-size:12.5px;font-weight:600;color:var(--sub);margin-bottom:6px;text-transform:uppercase;letter-spacing:.04em}
.form-input,.form-textarea,.form-select{
  width:100%;padding:10px 12px;border:1.5px solid var(--line);border-radius:var(--radius-sm);
  background:var(--bg);color:var(--text);font:inherit;outline:none;transition:var(--transition);
}
.form-input:focus,.form-textarea:focus,.form-select:focus{border-color:var(--accent);box-shadow:0 0 0 3px var(--accent-soft)}
.form-textarea{min-height:100px;resize:vertical}
.form-row{display:flex;gap:12px}
.form-row .form-group{flex:1}
.tag-input{display:flex;flex-wrap:wrap;gap:6px;align-items:center}
.tag-chip{display:flex;align-items:center;gap:4px;padding:4px 10px;background:var(--accent-soft);color:var(--accent);border-radius:99px;font-size:12px}
.tag-chip button{background:none;border:none;color:inherit;cursor:pointer;padding:0;line-height:1;font-size:14px}
.tag-input input{flex:1;min-width:120px;padding:8px 10px;border:1.5px solid var(--line);border-radius:var(--radius-sm);background:var(--bg);color:var(--text);font:inherit;outline:none}
.modal-footer{display:flex;justify-content:flex-end;gap:10px;margin-top:24px;padding-top:16px;border-top:1px solid var(--line)}

/* Toast */
.toast-container{position:fixed;bottom:20px;right:20px;z-index:200;display:flex;flex-direction:column;gap:8px}
.toast{
  background:var(--card);border:1px solid var(--line);border-radius:var(--radius);padding:12px 16px;
  display:flex;align-items:center;gap:10px;box-shadow:var(--shadow);animation:slideIn .3s ease;
  max-width:360px;
}
@keyframes slideIn{from{opacity:0;transform:translateX(100%)}to{opacity:1;transform:none}}
.toast.success{border-left:4px solid var(--success)}
.toast.error{border-left:4px solid var(--danger)}
.toast.info{border-left:4px solid var(--accent)}

/* Settings Panel */
.settings-panel{
  position:fixed;top:var(--header-h);right:0;bottom:0;width:320px;background:var(--card);
  border-left:1px solid var(--line);z-index:50;transform:translateX(100%);transition:transform .3s ease;
  display:flex;flex-direction:column;overflow-y:auto;padding:20px;
}
.settings-panel.visible{transform:translateX(0)}
.settings-title{font-size:16px;font-weight:700;margin-bottom:20px;padding-bottom:12px;border-bottom:1px solid var(--line)}
.setting-item{margin-bottom:16px}
.setting-label{display:flex;align-items:center;justify-content:space-between;font-size:13px}
.toggle{width:44px;height:24px;border-radius:99px;background:var(--line);border:none;position:relative;cursor:pointer;transition:background .2s}
.toggle::after{content:"";position:absolute;top:2px;left:2px;width:20px;height:20px;border-radius:50%;background:white;transition:left .2s;box-shadow:0 1px 3px rgba(0,0,0,.2)}
.toggle.active{background:var(--accent)}
.toggle.active::after{left:22px}

/* Resize Handle */
.resize-handle{
  position:absolute;top:0;right:0;width:8px;height:100%;cursor:col-resize;opacity:0;transition:opacity .15s;
}
.sidebar:hover .resize-handle{opacity:.3}
.resize-handle:hover,.resize-handle.dragging{opacity:1;background:var(--accent-soft)}

/* Scrollbars */
::-webkit-scrollbar{width:8px;height:8px}
::-webkit-scrollbar-track{background:transparent}
::-webkit-scrollbar-thumb{background:var(--line);border-radius:99px;border:2px solid transparent;background-clip:content-box}
::-webkit-scrollbar-thumb:hover{background:var(--sub);border-radius:99px;border:2px solid transparent;background-clip:content-box}

/* Reduced motion */
@media (prefers-reduced-motion: reduce){
  *,*::before,*::after{animation-duration:.01ms!important;transition-duration:.01ms!important}
}
</style></head>
<body>
<header>
  <h1 id="windowTitle">Goals & Todos</h1>
  <div class="header-actions">
    <button class="icon-btn" id="pinBtn" title="Pinned (click to unpin)" aria-pressed="true">📌</button>
    <button class="icon-btn" id="settingsBtn" title="Settings">⚙</button>
    <button class="icon-btn hidden" id="closeBtn" title="Close window">✕</button>
  </div>
</header>
<main>
  <aside class="sidebar" id="sidebar" role="complementary">
    <div class="sidebar-header">
      <span class="sidebar-title">Goals</span>
      <button class="icon-btn" id="addGoalBtn" title="New Goal (G)" aria-label="New Goal">+</button>
    </div>
    <div class="sidebar-search">
      <input class="search-input" id="goalSearch" placeholder="Search goals..." aria-label="Search goals">
    </div>
    <div class="sidebar-content">
      <div class="goal-list" id="goalList" role="list"></div>
      <div class="empty-state hidden" id="noGoals">
        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.5"><path d="M9 12h6m-6 4h6m2 5H7a2 2 0 01-2-2V5a2 2 0 012-2h5.586a1 1 0 01.707.293l5.414 5.414a1 1 0 01.293.707V19a2 2 0 01-2 2z"/><path d="M9 12v4m0-4h6"/></svg>
        <h3>No goals yet</h3>
        <p>Create your first goal to start organizing your work</p>
      </div>
    </div>
  </aside>
  <div class="resize-handle" id="resizeHandle"></div>
  <section class="content" id="content" role="main">
    <div class="content-header">
      <div>
        <div class="content-title" id="contentTitle">Select a goal</div>
        <div class="content-subtitle" id="contentSubtitle" style="font-size:12px;color:var(--sub);margin-top:2px">Choose a goal from the sidebar or create a new one</div>
      </div>
      <div class="content-actions">
        <div class="todo-search">
          <input type="text" id="todoSearch" placeholder="Filter todos..." aria-label="Filter todos">
        </div>
        <button class="btn primary" id="addTodoBtn" disabled>+ New Todo (N)</button>
      </div>
    </div>
    <div class="todo-list-container">
      <div class="todo-list" id="todoList" role="list"></div>
      <div class="empty-state hidden" id="noTodos">
        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.5"><path d="M9 5H7a2 2 0 00-2 2v12a2 2 0 002 2h10a2 2 0 002-2V7a2 2 0 00-2-2h-2M9 5a2 2 0 002 2h2a2 2 0 002-2M9 5a2 2 0 012-2h2a2 2 0 012 2m-6 9l2 2 4-4"/></svg>
        <h3>No todos yet</h3>
        <p>Add your first todo to start tracking progress</p>
      </div>
    </div>
  </section>
</main>

<!-- Settings Panel -->
<aside class="settings-panel" id="settingsPanel" role="dialog" aria-label="Settings">
  <div class="settings-title">Settings</div>
  <div class="setting-item">
    <label class="setting-label">Always on Top <button class="toggle" id="alwaysOnTopToggle" role="switch" aria-checked="false"></button></label>
  </div>
  <div class="setting-item">
    <label class="setting-label">Show Completed Todos <button class="toggle" id="showCompletedToggle" role="switch" aria-checked="true"></button></label>
  </div>
  <div class="setting-item">
    <label class="setting-label">Compact Mode <button class="toggle" id="compactToggle" role="switch" aria-checked="false"></button></label>
  </div>
  <div class="setting-item">
    <label class="setting-label">Auto-refresh (seconds) <input class="form-input" id="refreshInterval" type="number" min="0" max="60" value="2" style="width:80px"></label>
  </div>
  <div class="setting-item">
    <label class="setting-label">Theme <select class="form-select" id="themeSelect"><option value="auto">Auto</option><option value="light">Light</option><option value="dark">Dark</option></select></label>
  </div>
</aside>

<!-- Modals -->
<div class="modal-overlay" id="goalModal" role="dialog" aria-modal="true" aria-labelledby="goalModalTitle">
  <div class="modal">
    <div class="modal-header"><h3 class="modal-title" id="goalModalTitle">New Goal</h3><button class="modal-close" aria-label="Close">×</button></div>
    <form id="goalForm">
      <div class="form-group"><label class="form-label">Title *</label><input class="form-input" id="goalTitle" required placeholder="Enter goal title"></div>
      <div class="form-group"><label class="form-label">Description</label><textarea class="form-textarea" id="goalDesc" placeholder="Optional description"></textarea></div>
      <div class="form-row">
        <div class="form-group"><label class="form-label">Priority</label><select class="form-select" id="goalPriority"><option value="0">Critical</option><option value="1" selected>High</option><option value="2">Medium</option><option value="3">Low</option></select></div>
        <div class="form-group"><label class="form-label">Target Date</label><input class="form-input" id="goalTargetDate" type="date"></div>
      </div>
      <div class="form-group"><label class="form-label">Tags</label><div class="tag-input" id="goalTags"><input type="text" placeholder="Add tag, press Enter" aria-label="Add tag"></div></div>
      <div class="modal-footer"><button class="btn" type="button" id="goalCancel">Cancel</button><button class="btn primary" type="submit" id="goalSubmit">Create Goal</button></div>
    </form>
  </div>
</div>

<div class="modal-overlay" id="todoModal" role="dialog" aria-modal="true" aria-labelledby="todoModalTitle">
  <div class="modal">
    <div class="modal-header"><h3 class="modal-title" id="todoModalTitle">New Todo</h3><button class="modal-close" aria-label="Close">×</button></div>
    <form id="todoForm">
      <input type="hidden" id="todoId">
      <div class="form-group"><label class="form-label">Title *</label><input class="form-input" id="todoTitle" required placeholder="Enter todo title"></div>
      <div class="form-group"><label class="form-label">Description</label><textarea class="form-textarea" id="todoDesc" placeholder="Optional description"></textarea></div>
      <div class="form-row">
        <div class="form-group"><label class="form-label">Status</label><select class="form-select" id="todoStatus"><option value="pending">Pending</option><option value="in_progress">In Progress</option><option value="completed">Completed</option><option value="cancelled">Cancelled</option></select></div>
        <div class="form-group"><label class="form-label">Priority</label><select class="form-select" id="todoPriority"><option value="0">Critical</option><option value="1">High</option><option value="2" selected>Medium</option><option value="3">Low</option></select></div>
      </div>
      <div class="form-row">
        <div class="form-group"><label class="form-label">Progress</label><input class="form-input" id="todoProgress" type="number" min="0" max="100" value="0"></div>
        <div class="form-group"><label class="form-label">Due Date</label><input class="form-input" id="todoDueDate" type="date"></div>
      </div>
      <div class="form-group"><label class="form-label">Tags</label><div class="tag-input" id="todoTags"><input type="text" placeholder="Add tag, press Enter" aria-label="Add tag"></div></div>
      <div class="modal-footer"><button class="btn" type="button" id="todoCancel">Cancel</button><button class="btn primary" type="submit" id="todoSubmit">Save Todo</button></div>
    </form>
  </div>
</div>

<!-- Toast Container -->
<div class="toast-container" id="toastContainer"></div>

<script>
// ===== STATE =====
const state = {
  goals: [],
  todos: [],
  activeGoalId: null,
  pinned: true,
  alwaysOnTop: false,
  showCompleted: true,
  compact: false,
  refreshInterval: 2000,
  theme: 'auto',
  dragSource: null,
  dragType: null, // 'goal' | 'todo'
};

// ===== UTILITIES =====
const $ = (sel, root=document) => root.querySelector(sel);
const $$ = (sel, root=document) => Array.from(root.querySelectorAll(sel));
const el = (tag, cls, html) => { const e = document.createElement(tag); if (cls) e.className = cls; if (html != null) e.innerHTML = html; return e; };
const escapeHtml = (s) => String(s).replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const formatDate = (ts) => ts ? new Date(ts * 1000).toLocaleDateString() : '';
const isOverdue = (ts) => ts && ts * 1000 < Date.now();
const priorityLabel = (p) => ['Critical','High','Medium','Low'][p] || 'Medium';
const priorityClass = (p) => `priority-${p}`;
const statusLabel = (s) => ({pending:'⏳',in_progress:'🔄',completed:'✅',cancelled:'❌'}[s] || s);
const debounce = (fn, ms) => { let t; return (...args) => { clearTimeout(t); t = setTimeout(() => fn(...args), ms); }; };

// ===== TOAST =====
function showToast(message, type='info') {
  const container = $('#toastContainer');
  const toast = el('div', `toast ${type}`, `<span>${escapeHtml(message)}</span>`);
  container.appendChild(toast);
  setTimeout(() => { toast.style.animation = 'slideIn .3s ease reverse'; setTimeout(() => toast.remove(), 300); }, 4000);
}

// ===== SEND TO SERVER =====
function sendAction(action, payload) {
  document.title = "__PREFIX__" + encodeURIComponent(JSON.stringify({action, payload}));
}

// ===== RENDER GOALS =====
function renderGoals() {
  const list = $('#goalList');
  const empty = $('#noGoals');
  const search = $('#goalSearch').value.toLowerCase();

  const filtered = state.goals.filter(g =>
    g.title.toLowerCase().includes(search) ||
    g.description.toLowerCase().includes(search) ||
    g.tags.some(t => t.toLowerCase().includes(search))
  );

  if (!filtered.length) {
    list.innerHTML = '';
    empty.classList.remove('hidden');
    return;
  }
  empty.classList.add('hidden');

  list.innerHTML = filtered.map(goal => {
    const todos = state.todos.filter(t => t.goal_id === goal.id);
    const activeTodos = todos.filter(t => t.is_active?.() ?? t.status !== 'completed');
    const completedTodos = todos.filter(t => t.is_completed?.() ?? t.status === 'completed');
    const progress = goal.compute_progress?.() ?? (todos.length ? Math.round(completedTodos.length / todos.length * 100) : 0);
    const isActive = goal.id === state.activeGoalId;
    const priorityColors = ['#ef4444','#f97316','#f59e0b','#22c55e'];
    return `
      <article class="goal-item${isActive ? ' active' : ''}" data-id="${goal.id}" draggable="true" role="listitem" style="--priority-color:${priorityColors[goal.priority]}">
        <div class="goal-menu">
          <button class="icon-btn edit-goal" aria-label="Edit goal" title="Edit">✏️</button>
          <button class="icon-btn delete-goal" aria-label="Delete goal" title="Delete">🗑</button>
        </div>
        <div class="goal-header">
          <h3 class="goal-title">${escapeHtml(goal.title)}</h3>
          <span class="goal-priority"></span>
        </div>
        ${goal.description ? `<p style="font-size:12px;color:var(--sub);margin-bottom:8px;line-height:1.4">${escapeHtml(goal.description)}</p>` : ''}
        <div class="goal-meta">
          <span>${todos.length} todo${todos.length!==1?'s':''}</span>
          <span>${activeTodos.length} active</span>
          <span>${completedTodos.length} done</span>
        </div>
        <div class="goal-progress" style="--progress:${progress}%"></div>
        ${goal.tags.length ? `<div class="goal-tags">${goal.tags.map(t => `<span class="tag">${escapeHtml(t)}</span>`).join('')}</div>` : ''}
        ${goal.target_date ? `<div style="font-size:11px;color:var(--sub);margin-top:6px">🎯 Target: ${formatDate(goal.target_date)}</div>` : ''}
      </article>
    `;
  }).join('');

  // Add event listeners
  $$('.goal-item', list).forEach(item => {
    item.addEventListener('click', e => {
      if (e.target.closest('.goal-menu')) return;
      setActiveGoal(item.dataset.id);
    });
    item.addEventListener('dragstart', handleDragStart);
    item.addEventListener('dragend', handleDragEnd);
    item.addEventListener('dragover', handleDragOver);
    item.addEventListener('drop', handleDrop);
    item.querySelector('.edit-goal')?.addEventListener('click', e => { e.stopPropagation(); openGoalModal(item.dataset.id); });
    item.querySelector('.delete-goal')?.addEventListener('click', e => { e.stopPropagation(); confirmDeleteGoal(item.dataset.id); });
  });
}

// ===== RENDER TODOS =====
function renderTodos() {
  const list = $('#todoList');
  const empty = $('#noTodos');
  const search = $('#todoSearch').value.toLowerCase();

  if (!state.activeGoalId) {
    list.innerHTML = '';
    empty.classList.remove('hidden');
    $('#addTodoBtn').disabled = true;
    $('#contentTitle').textContent = 'Select a goal';
    $('#contentSubtitle').textContent = 'Choose a goal from the sidebar or create a new one';
    return;
  }

  const goal = state.goals.find(g => g.id === state.activeGoalId);
  $('#contentTitle').textContent = goal?.title || 'Unknown Goal';
  $('#contentSubtitle').textContent = `${goal?.todo_ids?.length || 0} todo${(goal?.todo_ids?.length || 0) !== 1 ? 's' : ''}`;
  $('#addTodoBtn').disabled = false;

  let todos = state.todos.filter(t => t.goal_id === state.activeGoalId);
  if (search) {
    todos = todos.filter(t =>
      t.title.toLowerCase().includes(search) ||
      t.description.toLowerCase().includes(search) ||
      t.tags.some(tag => tag.toLowerCase().includes(search))
    );
  }
  if (!state.showCompleted) {
    todos = todos.filter(t => t.status !== 'completed');
  }

  if (!todos.length) {
    list.innerHTML = '';
    empty.classList.remove('hidden');
    return;
  }
  empty.classList.add('hidden');

  // Sort: in_progress first, then pending, then completed, then cancelled
  const statusOrder = {in_progress: 0, pending: 1, completed: 2, cancelled: 3};
  todos.sort((a, b) => (statusOrder[a.status] - statusOrder[b.status]) || (b.priority - a.priority) || (a.created_at - b.created_at));

  list.innerHTML = todos.map(todo => `
    <article class="todo-item${todo.status === 'completed' ? ' completed' : ''}" data-id="${todo.id}" draggable="true" role="listitem">
      <button class="todo-checkbox${todo.status === 'completed' ? ' checked' : ''}" aria-label="${todo.status === 'completed' ? 'Mark incomplete' : 'Mark complete'}" aria-pressed="${todo.status === 'completed'}"></button>
      <div class="todo-content">
        <h4 class="todo-title">${escapeHtml(todo.title)}</h4>
        ${todo.description ? `<p class="todo-desc">${escapeHtml(todo.description)}</p>` : ''}
        <div class="todo-meta">
          ${todo.priority !== undefined ? `<span class="priority-badge ${priorityClass(todo.priority)}">${priorityLabel(todo.priority)}</span>` : ''}
          ${todo.due_date ? `<span class="due-date${isOverdue(todo.due_date) ? ' overdue' : ''}">📅 ${formatDate(todo.due_date)}${isOverdue(todo.due_date) ? ' (overdue)' : ''}</span>` : ''}
          ${todo.progress > 0 && todo.status === 'in_progress' ? `<div class="progress-bar" style="--progress:${todo.progress}%"><i></i></div>` : ''}
          ${todo.tags.length ? `<div class="todo-tags">${todo.tags.map(t => `<span class="todo-tag">${escapeHtml(t)}</span>`).join('')}</div>` : ''}
        </div>
      </div>
      <div class="todo-menu">
        <button class="icon-btn edit-todo" aria-label="Edit todo" title="Edit">✏️</button>
        <button class="icon-btn delete-todo" aria-label="Delete todo" title="Delete">🗑</button>
      </div>
    </article>
  `).join('');

  // Event listeners
  $$('.todo-item', list).forEach(item => {
    const id = item.dataset.id;
    const todo = state.todos.find(t => t.id === id);
    if (!todo) return;
    item.querySelector('.todo-checkbox').addEventListener('click', () => toggleTodo(id));
    item.querySelector('.edit-todo').addEventListener('click', e => { e.stopPropagation(); openTodoModal(id); });
    item.querySelector('.delete-todo').addEventListener('click', e => { e.stopPropagation(); confirmDeleteTodo(id); });
    item.addEventListener('dragstart', handleDragStart);
    item.addEventListener('dragend', handleDragEnd);
    item.addEventListener('dragover', handleDragOver);
    item.addEventListener('drop', handleDrop);
  });
}

// ===== DRAG & DROP =====
function handleDragStart(e) {
  if (e.target.closest('.todo-menu,.goal-menu')) { e.preventDefault(); return; }
  const item = e.target.closest('.todo-item,.goal-item');
  if (!item) return;
  state.dragSource = item.dataset.id;
  state.dragType = item.classList.contains('goal-item') ? 'goal' : 'todo';
  item.classList.add('dragging');
  e.dataTransfer.effectAllowed = 'move';
  e.dataTransfer.setData('text/plain', state.dragSource);
}

function handleDragEnd(e) {
  const item = e.target.closest('.todo-item,.goal-item');
  if (item) item.classList.remove('dragging');
  state.dragSource = null;
  state.dragType = null;
}

function handleDragOver(e) {
  e.preventDefault();
  e.dataTransfer.dropEffect = 'move';
  const target = e.target.closest('.todo-item,.goal-item');
  if (target && target.dataset.id !== state.dragSource) {
    target.style.borderTop = '2px solid var(--accent)';
  }
}

function handleDrop(e) {
  e.preventDefault();
  const target = e.target.closest('.todo-item,.goal-item');
  $$('.todo-item,.goal-item').forEach(i => i.style.borderTop = '');
  if (!target || target.dataset.id === state.dragSource) return;

  const sourceId = state.dragSource;
  const targetId = target.dataset.id;
  const type = state.dragType;

  if (type === 'goal') {
    reorderGoals(sourceId, targetId);
  } else if (type === 'todo' && state.activeGoalId) {
    reorderTodos(sourceId, targetId);
  }
}

function reorderGoals(sourceId, targetId) {
  const sourceIndex = state.goals.findIndex(g => g.id === sourceId);
  const targetIndex = state.goals.findIndex(g => g.id === targetId);
  if (sourceIndex === -1 || targetIndex === -1) return;
  const [removed] = state.goals.splice(sourceIndex, 1);
  state.goals.splice(targetIndex, 0, removed);
  sendAction('reorder', {type: 'goals', items: state.goals.map(g => g.id)});
  renderGoals();
}

function reorderTodos(sourceId, targetId) {
  const goal = state.goals.find(g => g.id === state.activeGoalId);
  if (!goal) return;
  const sourceIndex = goal.todo_ids.indexOf(sourceId);
  const targetIndex = goal.todo_ids.indexOf(targetId);
  if (sourceIndex === -1 || targetIndex === -1) return;
  const [removed] = goal.todo_ids.splice(sourceIndex, 1);
  goal.todo_ids.splice(targetIndex, 0, removed);
  sendAction('reorder', {type: 'todos', goal_id: state.activeGoalId, items: goal.todo_ids});
  renderTodos();
}

// ===== GOAL ACTIONS =====
function setActiveGoal(goalId) {
  state.activeGoalId = goalId;
  renderGoals();
  renderTodos();
}

function openGoalModal(goalId = null) {
  const modal = $('#goalModal');
  const form = $('#goalForm');
  const title = $('#goalModalTitle');
  const submitBtn = $('#goalSubmit');

  form.reset();
  $('#goalTags').innerHTML = '<input type="text" placeholder="Add tag, press Enter" aria-label="Add tag">';

  if (goalId) {
    const goal = state.goals.find(g => g.id === goalId);
    if (!goal) return;
    form.dataset.editId = goalId;
    title.textContent = 'Edit Goal';
    submitBtn.textContent = 'Save Goal';
    $('#goalTitle').value = goal.title;
    $('#goalDesc').value = goal.description || '';
    $('#goalPriority').value = goal.priority;
    $('#goalTargetDate').value = goal.target_date ? new Date(goal.target_date * 1000).toISOString().split('T')[0] : '';
    goal.tags.forEach(tag => addTagChip('#goalTags', tag));
  } else {
    delete form.dataset.editId;
    title.textContent = 'New Goal';
    submitBtn.textContent = 'Create Goal';
  }
  modal.classList.add('visible');
  $('#goalTitle').focus();
}

function closeGoalModal() {
  $('#goalModal').classList.remove('visible');
}

function confirmDeleteGoal(goalId) {
  const goal = state.goals.find(g => g.id === goalId);
  if (!goal) return;
  if (confirm(`Delete goal "${goal.title}"? This will also remove its ${goal.todo_ids.length} todo${goal.todo_ids.length!==1?'s':''}.`)) {
    sendAction('delete_goal', {goal_id: goalId, cascade: true});
  }
}

// ===== TODO ACTIONS =====
function toggleTodo(todoId) {
  const todo = state.todos.find(t => t.id === todoId);
  if (!todo) return;
  const newStatus = todo.status === 'completed' ? 'pending' : 'completed';
  sendAction('update_todo', {todo_id: todoId, status: newStatus, progress: newStatus === 'completed' ? 100 : 0});
}

function openTodoModal(todoId = null) {
  const modal = $('#todoModal');
  const form = $('#todoForm');
  const title = $('#todoModalTitle');
  const submitBtn = $('#todoSubmit');

  form.reset();
  $('#todoTags').innerHTML = '<input type="text" placeholder="Add tag, press Enter" aria-label="Add tag">';

  if (todoId) {
    const todo = state.todos.find(t => t.id === todoId);
    if (!todo) return;
    form.dataset.editId = todoId;
    title.textContent = 'Edit Todo';
    submitBtn.textContent = 'Save Todo';
    $('#todoId').value = todoId;
    $('#todoTitle').value = todo.title;
    $('#todoDesc').value = todo.description || '';
    $('#todoStatus').value = todo.status;
    $('#todoPriority').value = todo.priority;
    $('#todoProgress').value = todo.progress;
    $('#todoDueDate').value = todo.due_date ? new Date(todo.due_date * 1000).toISOString().split('T')[0] : '';
    todo.tags.forEach(tag => addTagChip('#todoTags', tag));
  } else {
    delete form.dataset.editId;
    title.textContent = 'New Todo';
    submitBtn.textContent = 'Create Todo';
    $('#todoStatus').value = 'pending';
    $('#todoProgress').value = 0;
  }
  modal.classList.add('visible');
  $('#todoTitle').focus();
}

function closeTodoModal() {
  $('#todoModal').classList.remove('visible');
}

function confirmDeleteTodo(todoId) {
  if (confirm('Delete this todo?')) {
    sendAction('delete_todo', {todo_id: todoId});
  }
}

// ===== TAG CHIPS =====
function addTagChip(containerSel, tag) {
  const container = $(containerSel);
  const input = $('input', container);
  const chip = el('span', 'tag-chip', `${escapeHtml(tag)} <button type="button" aria-label="Remove tag">×</button>`);
  chip.querySelector('button').addEventListener('click', () => chip.remove());
  container.insertBefore(chip, input);
}

function getTags(containerSel) {
  return Array.from($(containerSel).querySelectorAll('.tag-chip')).map(c => c.textContent.replace('×','').trim());
}

function setupTagInput(containerSel) {
  const container = $(containerSel);
  const input = $('input', container);
  input.addEventListener('keydown', e => {
    if (e.key === 'Enter' && input.value.trim()) {
      e.preventDefault();
      addTagChip(containerSel, input.value.trim());
      input.value = '';
    }
  });
}

// ===== SETTINGS =====
function openSettings() {
  $('#settingsPanel').classList.add('visible');
  loadSettingsUI();
}

function closeSettings() {
  $('#settingsPanel').classList.remove('visible');
}

function loadSettingsUI() {
  $('#alwaysOnTopToggle').classList.toggle('active', state.alwaysOnTop);
  $('#alwaysOnTopToggle').setAttribute('aria-checked', state.alwaysOnTop);
  $('#showCompletedToggle').classList.toggle('active', state.showCompleted);
  $('#showCompletedToggle').setAttribute('aria-checked', state.showCompleted);
  $('#compactToggle').classList.toggle('active', state.compact);
  $('#compactToggle').setAttribute('aria-checked', state.compact);
  $('#refreshInterval').value = Math.round(state.refreshInterval / 1000);
  $('#themeSelect').value = state.theme;
}

function saveSettings() {
  state.alwaysOnTop = $('#alwaysOnTopToggle').classList.contains('active');
  state.showCompleted = $('#showCompletedToggle').classList.contains('active');
  state.compact = $('#compactToggle').classList.contains('active');
  state.refreshInterval = Math.max(0, Math.min(60, parseInt($('#refreshInterval').value) || 2)) * 1000;
  state.theme = $('#themeSelect').value;
  applyTheme();
  applyCompactMode();
  sendAction('window_config', {pinned: state.pinned, alwaysOnTop: state.alwaysOnTop, showCompleted: state.showCompleted, compact: state.compact, refreshInterval: state.refreshInterval, theme: state.theme});
  closeSettings();
}

function applyTheme() {
  if (state.theme === 'dark') document.documentElement.setAttribute('data-theme', 'dark');
  else if (state.theme === 'light') document.documentElement.setAttribute('data-theme', 'light');
  else document.documentElement.removeAttribute('data-theme');
}

function applyCompactMode() {
  document.body.classList.toggle('compact', state.compact);
}

// ===== PIN/CLOSE =====
function togglePin() {
  state.pinned = !state.pinned;
  $('#pinBtn').setAttribute('aria-pressed', state.pinned);
  $('#pinBtn').title = state.pinned ? 'Pinned (click to unpin)' : 'Unpinned (click to pin)';
  $('#pinBtn').textContent = state.pinned ? '📌' : '📍';
  $('#closeBtn').classList.toggle('hidden', state.pinned);
  sendAction('window_config', {pinned: state.pinned});
}

function requestClose() {
  if (!state.pinned) {
    sendAction('close_window', {});
  }
}

// ===== SERVER MESSAGE HANDLING =====
function handleServerMessage(msg) {
  console.log('[handleServerMessage] type:', msg.type, 'goals:', (msg.goals||[]).length, 'todos:', (msg.todos||[]).length);
  switch (msg.type) {
    case 'state_update':
      state.goals = msg.goals || [];
      state.todos = msg.todos || [];
      if (msg.active_goal_id) state.activeGoalId = msg.active_goal_id;
      console.log('[handleServerMessage] state updated, calling renderGoals/renderTodos');
      renderGoals();
      renderTodos();
      break;
    case 'goal_update':
      updateGoalInState(msg.goal);
      renderGoals();
      if (msg.goal.id === state.activeGoalId) renderTodos();
      break;
    case 'todo_update':
      updateTodoInState(msg.todo);
      if (msg.todo.goal_id === state.activeGoalId) renderTodos();
      renderGoals(); // progress may have changed
      break;
    case 'delete_goal':
      state.goals = state.goals.filter(g => g.id !== msg.goal_id);
      state.todos = state.todos.filter(t => t.goal_id !== msg.goal_id);
      if (state.activeGoalId === msg.goal_id) state.activeGoalId = null;
      renderGoals();
      renderTodos();
      break;
    case 'delete_todo':
      state.todos = state.todos.filter(t => t.id !== msg.todo_id);
      if (state.activeGoalId) renderTodos();
      renderGoals();
      break;
    case 'window_config':
      if (msg.pinned !== undefined) {
        state.pinned = msg.pinned;
        $('#pinBtn').setAttribute('aria-pressed', state.pinned);
        $('#closeBtn').classList.toggle('hidden', state.pinned);
      }
      if (msg.alwaysOnTop !== undefined) state.alwaysOnTop = msg.alwaysOnTop;
      if (msg.showCompleted !== undefined) state.showCompleted = msg.showCompleted;
      if (msg.compact !== undefined) { state.compact = msg.compact; applyCompactMode(); }
      if (msg.refreshInterval !== undefined) state.refreshInterval = msg.refreshInterval;
      if (msg.theme !== undefined) { state.theme = msg.theme; applyTheme(); }
      loadSettingsUI();
      break;
  }
}

function updateGoalInState(goal) {
  const idx = state.goals.findIndex(g => g.id === goal.id);
  if (idx >= 0) state.goals[idx] = goal;
  else state.goals.push(goal);
}

function updateTodoInState(todo) {
  const idx = state.todos.findIndex(t => t.id === todo.id);
  if (idx >= 0) state.todos[idx] = todo;
  else state.todos.push(todo);
}

// ===== POLLING =====
let pollTimer = null;
function startPolling() {
  if (pollTimer) clearInterval(pollTimer);
  if (state.refreshInterval > 0) {
    pollTimer = setInterval(() => sendAction('poll', {}), state.refreshInterval);
  }
}

// ===== INIT =====
function init() {
  // Setup tag inputs
  setupTagInput('#goalTags');
  setupTagInput('#todoTags');

  // Modal form submissions
  $('#goalForm').addEventListener('submit', e => {
    e.preventDefault();
    const goalId = e.target.dataset.editId;
    const tags = getTags('#goalTags');
    const payload = {
      title: $('#goalTitle').value.trim(),
      description: $('#goalDesc').value.trim(),
      priority: parseInt($('#goalPriority').value),
      tags,
      target_date: $('#goalTargetDate').value ? new Date($('#goalTargetDate').value).getTime() / 1000 : null,
    };
    if (goalId) {
      sendAction('update_goal', {goal_id: goalId, ...payload});
    } else {
      sendAction('create_goal', payload);
    }
    closeGoalModal();
  });

  $('#todoForm').addEventListener('submit', e => {
    e.preventDefault();
    const todoId = e.target.dataset.editId;
    const tags = getTags('#todoTags');
    const payload = {
      title: $('#todoTitle').value.trim(),
      description: $('#todoDesc').value.trim(),
      status: $('#todoStatus').value,
      priority: parseInt($('#todoPriority').value),
      progress: parseInt($('#todoProgress').value),
      due_date: $('#todoDueDate').value ? new Date($('#todoDueDate').value).getTime() / 1000 : null,
      tags,
      goal_id: state.activeGoalId,
    };
    if (todoId) {
      sendAction('update_todo', {todo_id: todoId, ...payload});
    } else {
      sendAction('create_todo', payload);
    }
    closeTodoModal();
  });

  // Modal cancel/close
  $$('.modal-close, #goalCancel, #todoCancel').forEach(btn => btn.addEventListener('click', () => {
    closeGoalModal();
    closeTodoModal();
  }));
  $$('.modal-overlay').forEach(overlay => overlay.addEventListener('click', e => {
    if (e.target === overlay) { closeGoalModal(); closeTodoModal(); closeSettings(); }
  }));

  // Header buttons
  $('#pinBtn').addEventListener('click', togglePin);
  $('#closeBtn').addEventListener('click', requestClose);
  $('#settingsBtn').addEventListener('click', openSettings);
  $('#addGoalBtn').addEventListener('click', () => openGoalModal());
  $('#addTodoBtn').addEventListener('click', () => openTodoModal());

  // Settings
  $$('#alwaysOnTopToggle, #showCompletedToggle, #compactToggle').forEach(btn => {
    btn.addEventListener('click', () => {
      btn.classList.toggle('active');
      btn.setAttribute('aria-checked', btn.classList.contains('active'));
    });
  });
  $('#refreshInterval, #themeSelect').addEventListener('change', saveSettings);
  // Settings panel has no close button - closed via overlay click or settingsBtn

  // Search
  $('#goalSearch').addEventListener('input', debounce(renderGoals, 150));
  $('#todoSearch').addEventListener('input', debounce(renderTodos, 150));

  // Sidebar resize
  const sidebar = $('#sidebar');
  const handle = $('#resizeHandle');
  let dragging = false;
  handle.addEventListener('mousedown', e => {
    dragging = true;
    handle.classList.add('dragging');
    document.body.style.cursor = 'col-resize';
    e.preventDefault();
  });
  document.addEventListener('mousemove', e => {
    if (!dragging) return;
    const rect = sidebar.getBoundingClientRect();
    const newWidth = Math.max(240, Math.min(360, rect.right - e.clientX));
    sidebar.style.width = newWidth + 'px';
    document.documentElement.style.setProperty('--sidebar-w', newWidth + 'px');
  });
  document.addEventListener('mouseup', () => {
    if (dragging) { dragging = false; handle.classList.remove('dragging'); document.body.style.cursor = ''; }
  });

  // Keyboard shortcuts
  document.addEventListener('keydown', e => {
    if (e.target.tagName === 'INPUT' || e.target.tagName === 'TEXTAREA' || e.target.tagName === 'SELECT') return;
    if (e.key === 'Escape') { closeGoalModal(); closeTodoModal(); closeSettings(); $('#goalSearch').blur(); $('#todoSearch').blur(); }
    if (e.key === 'n' || e.key === 'N') { if (state.activeGoalId) openTodoModal(); }
    if (e.key === 'g' || e.key === 'G') { openGoalModal(); }
    if (e.key === '/') { e.preventDefault(); $('#todoSearch').focus(); }
    if (e.key === 'p' || e.key === 'P') { togglePin(); }
  });

  // Receive initial config from URL hash or query
  const params = new URLSearchParams(window.location.search);
  if (params.has('pinned')) state.pinned = params.get('pinned') === 'true';
  if (params.has('goal')) state.activeGoalId = params.get('goal');
  $('#pinBtn').setAttribute('aria-pressed', state.pinned);
  $('#closeBtn').classList.toggle('hidden', state.pinned);

  // Start polling
  startPolling();

  // Request initial state
  sendAction('get_state', {});
}
// init() is called from Python after loadFinished
</script></body></html>
'''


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


def main():
    # Parse arguments
    args = sys.argv[1:]
    goal_id = args[0] if len(args) > 0 else None
    pinned = args[1].lower() == 'true' if len(args) > 1 else True
    width = int(args[2]) if len(args) > 2 else 1100
    height = int(args[3]) if len(args) > 3 else 780
    x = int(args[4]) if len(args) > 4 else -1
    y = int(args[5]) if len(args) > 5 else -1

    app = QApplication(sys.argv[:1])
    app.setApplicationName("MCP Todo/Goal")

    # Settings persistence
    settings = QSettings("MCPToolCommander", "TodoWindow")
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
            # Forward window actions to server via stdout
            # The server reads from this process's stdout
            sys.stdout.write(json_str + "\n")
            sys.stdout.flush()
        except Exception as e:
            print(f"Error forwarding message: {e}", file=sys.stderr)

    bridge.message_received.connect(on_message)

    page = Page(bridge)
    view = View(bridge, lambda: emit_and_exit({"status": "closed"}))
    view.setPage(page)

    # Configure WebEngine
    s = view.settings()
    s.setAttribute(QWebEngineSettings.WebAttribute.LocalContentCanAccessRemoteUrls, True)
    s.setAttribute(QWebEngineSettings.WebAttribute.JavascriptCanOpenWindows, False)
    s.setAttribute(QWebEngineSettings.WebAttribute.JavascriptCanAccessClipboard, True)

    # Load HTML
    html = HTML.replace('__PREFIX__', PREFIX_JS)
    if goal_id:
        html = html.replace('state.activeGoalId = null', f'state.activeGoalId = "{goal_id}"')

    def on_load_finished(ok):
        if ok:
            # Window setup
            view.setWindowTitle("Goals & Todos — MCP Tool Commander")
            
            # Set minimum size first to prevent Wayland issues with 0 height
            view.setMinimumSize(400, 300)
            view.resize(width, height)
            if x >= 0 and y >= 0:
                view.move(x, y)
            else:
                # Center on screen
                screen = app.primaryScreen().availableGeometry()
                view.move((screen.width() - width) // 2, (screen.height() - height) // 2)

            # Defer show() to allow Wayland compositor to allocate proper size
            def show_window():
                view.show()
                view.raise_()
                view.activateWindow()
                
                # Save geometry on move/resize
                def save_geometry():
                    geo = view.geometry()
                    settings.setValue("geometry", [geo.x(), geo.y(), geo.width(), geo.height()])
                view.moveEvent = lambda e: (save_geometry(), QWebEngineView.moveEvent(view, e))
                view.resizeEvent = lambda e: (save_geometry(), QWebEngineView.resizeEvent(view, e))

                # Call init() explicitly
                QTimer.singleShot(100, lambda: view.page().runJavaScript("init()"))

            QTimer.singleShot(0, show_window)

            # Start stdin reader thread for server messages
            def read_stdin():
                for line in sys.stdin:
                    line = line.strip()
                    if line:
                        try:
                            msg = json.loads(line)
                            # Forward the entire message to the JS handler
                            js = f"window.handleServerMessage({json.dumps(msg)})"
                            view.page().runJavaScript(js)
                        except Exception as e:
                            print(f"Error parsing stdin: {e}", file=sys.stderr)

            stdin_thread = threading.Thread(target=read_stdin, daemon=True)
            stdin_thread.start()
        else:
            print("Failed to load HTML", file=sys.stderr)
            emit_and_exit({"status": "error", "message": "Failed to load window"})

    page.loadFinished.connect(on_load_finished)
    page.setHtml(html)

    sys.exit(app.exec())


if __name__ == "__main__":
    main()