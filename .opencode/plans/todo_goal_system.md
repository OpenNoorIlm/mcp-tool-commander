# Todo/Goal System with PyQt6 Modern UI/UX - Implementation Plan

## Overview
Add a complete todo and goal management system with persistent PyQt6 WebEngine windows featuring modern UI/UX. Windows are "hybrid" - non-closable by default (pinned) but user can unpin to allow closing. Data persists to JSON file (like background_tasks.py). Goals contain todos hierarchically with flexible tagging.

---

## Architecture

### Data Model

```python
@dataclass
class Todo:
    id: str                    # UUID short (8 chars)
    title: str
    description: str = ""
    status: str = "pending"    # pending, in_progress, completed, cancelled
    priority: int = 2          # 0=critical, 1=high, 2=medium, 3=low
    tags: list[str] = []       # flexible tagging
    goal_id: str | None = None # parent goal (optional)
    created_at: float
    updated_at: float
    completed_at: float | None = None
    due_date: float | None = None
    progress: int = 0          # 0-100 for in_progress items

@dataclass
class Goal:
    id: str
    title: str
    description: str = ""
    status: str = "active"     # active, completed, archived
    priority: int = 1
    tags: list[str] = []
    created_at: float
    updated_at: float
    completed_at: float | None = None
    target_date: float | None = None
    progress: int = 0          # computed from child todos
    todo_ids: list[str] = []   # direct children
```

### Storage
- **File**: `~/.config/mcp-tool-commander/todos_goals.json`
- **Format**: JSON with `todos` and `goals` arrays
- **Load on startup**, **save on every change** (with throttling like background_tasks)

---

## PyQt6 GUI Window (`todo_window.py`)

### Window Features (Hybrid Behavior)
- **Pinned by default** - no close button, `Qt.WindowStaysOnTopHint` optional
- **Pin/Unpin toggle** in header - when unpinned, shows close button, allows normal close
- **Always-on-top option** in settings
- **Position/size persistence** per window
- **Dark/Light theme** (auto-detect system preference)

### UI Layout (Modern, Cool UX)

```
┌─────────────────────────────────────────────────────────────┐
│  📋 My Goals & Todos                    📌  🔧  ✕ (when unpinned) │
├─────────────────────────────────────────────────────────────┤
│  ┌─────────────────────────────┐  ┌───────────────────────┐  │
│  │ GOALS (sidebar)             │  │ TODOS (main)          │  │
│  │ ┌─────────────────────────┐ │  │ 🔍 Search...          │  │
│  │ │ 🎯 Learn PyQt6          │ │  │ ├───────────────────┤  │
│  │ │    ████████░░ 80%       │ │  │ │ 📌 Finish plan     │  │
│  │ │    [3/5 todos]          │ │  │ │    #planning #high │  │
│  │ ├─────────────────────────┤ │  │ ├───────────────────┤  │
│  │ │ 🎯 Build MCP Tools      │ │  │ │ 🔄 Write code      │  │
│  │ │    ████░░░░░░ 40%       │ │  │ │    #coding         │  │
│  │ │    [2/5 todos]          │ │  │ ├───────────────────┤  │
│  │ └─────────────────────────┘ │  │ │ ✓ Design UI        │  │
│  │  + New Goal                 │  │ │    #design ✓       │  │
│  └─────────────────────────────┘  └───────────────────────┘  │
├─────────────────────────────────────────────────────────────┤
│  Status: 5/12 tasks • 2 goals active • 67% overall progress   │
└─────────────────────────────────────────────────────────────┘
```

### Interactive Features
- **Drag-to-reorder** todos within goal / goals in list
- **Inline editing** - click title to edit
- **Keyboard shortcuts**: `n`=new todo, `g`=new goal, `/`=search, `Esc`=clear search
- **Context menus** (right-click): edit, duplicate, delete, change status, set priority, add tags
- **Progress rings** for goals (animated)
- **Real-time updates** - window polls server every 2s via WebSocket or periodic fetch

### Technical Implementation
- **Single HTML file** embedded in Python (like `quiz_qt.py`)
- **Alpine.js or vanilla JS** for reactivity (lightweight)
- **CSS Custom Properties** for theming
- **WebChannel** or `document.title` bridge for MCP communication
- **Responsive design** - works at 400px to 1600px width

---

## MCP Tools (12 tools)

### Goal Tools
| Tool | Description |
|------|-------------|
| `create_goal(title, description, priority, tags, target_date)` | Create new goal, returns goal_id |
| `get_goals(status_filter, include_todos, limit)` | List goals with progress |
| `get_goal(goal_id, include_todos)` | Full goal details + child todos |
| `update_goal(goal_id, title, description, status, priority, tags, target_date)` | Update goal fields |
| `delete_goal(goal_id, cascade)` | Delete goal; if cascade=true, delete child todos |

### Todo Tools
| Tool | Description |
|------|-------------|
| `create_todo(title, description, goal_id, priority, tags, due_date)` | Create todo, optionally under goal |
| `get_todos(goal_id, status_filter, tag_filter, limit)` | List todos (filterable) |
| `get_todo(todo_id)` | Full todo details |
| `update_todo(todo_id, title, description, status, priority, tags, progress, due_date)` | Update todo |
| `delete_todo(todo_id)` | Delete single todo |
| `bulk_update_todos(todo_ids, updates)` | Update multiple todos at once |

### Window Control Tools
| Tool | Description |
|------|-------------|
| `show_todo_window(goal_id, pinned, width, height, x, y)` | Open/show todo window for specific goal or all |
| `close_todo_window()` | Close the persistent window |

---

## Window Communication Protocol

### Server → Window (Polling or WebSocket)
```json
{
  "type": "state_update",
  "goals": [...],
  "todos": [...],
  "active_goal_id": "abc123"
}
```

### Window → Server (via `sendToAI` bridge)
```json
{
  "action": "create_todo",
  "payload": { "title": "...", "goal_id": "..." }
}
{
  "action": "update_todo",
  "payload": { "todo_id": "...", "status": "completed" }
}
{
  "action": "reorder",
  "payload": { "items": ["id1", "id2", ...], "type": "todos" }
}
{
  "action": "window_state",
  "payload": { "pinned": false, "geometry": {x, y, w, h} }
}
```

---

## File Structure

```
/home/bismillah/Downloads/mcp-tool-commander/
├── todo_goal.py           # Core logic: registry, persistence, CRUD
├── todo_window.py         # PyQt6 WebEngine window (HTML/JS embedded)
├── server.py              # Add 12 @mcp.tool() functions
└── background_tasks.py    # (existing)
```

---

## Implementation Steps

### Phase 1: Core Data Layer (`todo_goal.py`)
1. `Todo` and `Goal` dataclasses with `to_dict()`/`from_dict()`
2. In-memory registry with thread-safe locks
3. JSON persistence (`~/.config/mcp-tool-commander/todos_goals.json`)
4. CRUD functions: create, read, update, delete, list
5. Computed properties: goal progress from todos
6. Search/filter helpers
7. Auto-save with throttling
8. Load on import, cleanup on exit

### Phase 2: PyQt6 Window (`todo_window.py`)
1. Embedded HTML/CSS/JS (single string like `quiz_qt.py`)
2. Modern responsive layout with CSS Grid/Flexbox
3. Pin/unpin toggle, always-on-top checkbox
4. Real-time polling (2s interval) or Server-Sent Events
5. `sendToAI` bridge for user actions
6. Geometry persistence
7. Theme detection (system preference)
8. Keyboard shortcuts
9. Context menus
10. Drag-and-drop (SortableJS or native HTML5 DnD)

### Phase 3: MCP Tools (`server.py`)
1. Import `todo_goal` module
2. Add 12 `@mcp.tool()` functions with full docstrings
3. Register window management tools
4. Add permission gating for file writes (persistence)

### Phase 4: Integration & Polish
1. Test all tools end-to-end
2. Add window auto-show on first todo/goal creation
3. Handle window close events gracefully
4. Add notification on task completion
5. Performance optimization for large lists

---

## Example Usage

```python
# Create a goal with todos
goal = create_goal(
    title="Build MCP Todo System",
    description="Add todo/goal management with PyQt6 UI",
    priority=1,
    tags=["mcp", "python", "gui"]
)

# Add todos to goal
create_todo(title="Design data model", goal_id=goal["goal_id"], priority=1, tags=["design"])
create_todo(title="Build persistence layer", goal_id=goal["goal_id"], priority=1, tags=["backend"])
create_todo(title="Create PyQt6 window", goal_id=goal["goal_id"], priority=0, tags=["frontend", "pyqt6"])
create_todo(title="Add MCP tools", goal_id=goal["goal_id"], priority=1, tags=["backend"])
create_todo(title="Test & polish", goal_id=goal["goal_id"], priority=2, tags=["qa"])

# Show the persistent window
show_todo_window(goal_id=goal["goal_id"], pinned=True)

# Update progress
update_todo(todo_id="...", status="in_progress", progress=50)
update_todo(todo_id="...", status="completed", progress=100)

# List all
get_goals(status_filter="active", include_todos=True)
get_todos(goal_id=goal["goal_id"], status_filter="pending")
```

---

## UI/UX Details

### Color Scheme (CSS Custom Properties)
```css
:root {
  --bg: #f8f9fc; --card: #ffffff; --text: #1a1d2e; --sub: #6e7491;
  --line: #e4e7f0; --accent: #5c6bc0; --accent-soft: #eef0fb;
  --accent-text: #ffffff; --success: #2e7d32; --warning: #f57f17;
  --danger: #c62828; --shadow: 0 4px 24px rgba(30,35,80,.08);
}
@media (prefers-color-scheme: dark) {
  --bg: #0f111a; --card: #181b28; --text: #eef0fb; --sub: #9aa3c0;
  --line: #2a2f45; --accent: #7986cb; --accent-soft: #1f2338;
  --shadow: 0 4px 24px rgba(0,0,0,.4);
}
```

### Priority Indicators
- 🔴 Critical (0) - red dot, bold
- 🟠 High (1) - orange dot
- 🟡 Medium (2) - yellow dot
- 🟢 Low (3) - green dot

### Status Badges
- ⏳ Pending - gray
- 🔄 In Progress - blue (animated pulse)
- ✅ Completed - green (strikethrough title)
- ❌ Cancelled - red (dimmed)

### Animations
- Card entrance: `slide-up + fade-in` (staggered 60ms)
- Progress ring: `stroke-dashoffset` transition
- Hover: `translateY(-2px) + shadow`
- Drag: `opacity: 0.8 + rotate(2deg)`

---

## Dependencies
- PyQt6 (already required)
- PyQt6-WebEngine (already required)
- No additional Python packages needed
- Frontend: vanilla JS + CSS (no frameworks)

---

## Future Enhancements (Post-MVP)
- Recurring todos
- Sub-tasks (nested todos)
- Attachments/notes per todo
- Time tracking / Pomodoro
- Calendar view
- Export to markdown/CSV
- Sync with external services (Notion, Obsidian, etc.)
- Team collaboration (shared goals)