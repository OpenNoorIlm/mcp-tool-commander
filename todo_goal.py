"""
Todo/Goal management core module for MCP Tool Commander.
Provides hierarchical goals with todos, JSON persistence, and thread-safe operations.
"""
import atexit
import json
import os
import threading
import time
import uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Optional

CONFIG_DIR = Path.home() / ".config" / "mcp-tool-commander"
PERSISTENCE_FILE = CONFIG_DIR / "todos_goals.json"
MAX_ITEMS = 5000
SAVE_THROTTLE_SECONDS = 1.0

_REGISTRY_LOCK = threading.RLock()
_todos: dict[str, "Todo"] = {}
_goals: dict[str, "Goal"] = {}
_last_save_time = 0.0


@dataclass
class Todo:
    id: str
    title: str
    description: str = ""
    status: str = "pending"  # pending, in_progress, completed, cancelled
    priority: int = 2        # 0=critical, 1=high, 2=medium, 3=low
    tags: list[str] = field(default_factory=list)
    goal_id: str | None = None
    created_at: float = field(default_factory=time.time)
    updated_at: float = field(default_factory=time.time)
    completed_at: float | None = None
    due_date: float | None = None
    progress: int = 0        # 0-100

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict) -> "Todo":
        return cls(**data)

    def is_completed(self) -> bool:
        return self.status == "completed"

    def is_active(self) -> bool:
        return self.status in ("pending", "in_progress")


@dataclass
class Goal:
    id: str
    title: str
    description: str = ""
    status: str = "active"   # active, completed, archived
    priority: int = 1        # 0=critical, 1=high, 2=medium, 3=low
    tags: list[str] = field(default_factory=list)
    created_at: float = field(default_factory=time.time)
    updated_at: float = field(default_factory=time.time)
    completed_at: float | None = None
    target_date: float | None = None
    todo_ids: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict) -> "Goal":
        return cls(**data)

    def get_todos(self) -> list[Todo]:
        return [_todos[tid] for tid in self.todo_ids if tid in _todos]

    def get_active_todos(self) -> list[Todo]:
        return [t for t in self.get_todos() if t.is_active()]

    def get_completed_todos(self) -> list[Todo]:
        return [t for t in self.get_todos() if t.is_completed()]

    def compute_progress(self) -> int:
        todos = self.get_todos()
        if not todos:
            return 0
        completed = sum(1 for t in todos if t.is_completed())
        return int((completed / len(todos)) * 100)

    def is_completed(self) -> bool:
        return self.status == "completed"


def _get_persistence_path() -> Path:
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    return PERSISTENCE_FILE


def _save_throttled() -> None:
    global _last_save_time
    now = time.time()
    if now - _last_save_time < SAVE_THROTTLE_SECONDS:
        return
    _last_save_time = now
    _save()


def _save() -> None:
    path = _get_persistence_path()
    try:
        with _REGISTRY_LOCK:
            data = {
                "todos": [t.to_dict() for t in _todos.values()],
                "goals": [g.to_dict() for g in _goals.values()],
                "version": 1,
                "saved_at": time.time(),
            }
        # Trim if too many items
        if len(data["todos"]) > MAX_ITEMS:
            data["todos"] = sorted(data["todos"], key=lambda x: x["updated_at"], reverse=True)[:MAX_ITEMS]
        if len(data["goals"]) > MAX_ITEMS:
            data["goals"] = sorted(data["goals"], key=lambda x: x["updated_at"], reverse=True)[:MAX_ITEMS]
        path.write_text(json.dumps(data, indent=2))
    except Exception:
        pass  # Best effort


def _load() -> None:
    path = _get_persistence_path()
    if not path.exists():
        return
    try:
        data = json.loads(path.read_text())
        with _REGISTRY_LOCK:
            for item in data.get("todos", []):
                todo = Todo.from_dict(item)
                _todos[todo.id] = todo
            for item in data.get("goals", []):
                goal = Goal.from_dict(item)
                _goals[goal.id] = goal
            # Rebuild goal.todo_ids from todos (in case they were saved before todos were added)
            for goal in _goals.values():
                goal.todo_ids = [tid for tid in goal.todo_ids if tid in _todos]
            for todo in _todos.values():
                if todo.goal_id and todo.goal_id in _goals:
                    if todo.id not in _goals[todo.goal_id].todo_ids:
                        _goals[todo.goal_id].todo_ids.append(todo.id)
    except Exception:
        pass  # Corrupted file, start fresh


def _generate_id() -> str:
    return str(uuid.uuid4())[:8]


# --- Goal CRUD ---

def create_goal(
    title: str,
    description: str = "",
    priority: int = 1,
    tags: list[str] | None = None,
    target_date: float | None = None,
) -> Goal:
    """Create a new goal."""
    goal = Goal(
        id=_generate_id(),
        title=title,
        description=description,
        priority=max(0, min(3, priority)),
        tags=tags or [],
        target_date=target_date,
    )
    with _REGISTRY_LOCK:
        _goals[goal.id] = goal
    _save_throttled()
    return goal


def get_goal(goal_id: str) -> Goal | None:
    """Get a goal by ID."""
    with _REGISTRY_LOCK:
        return _goals.get(goal_id)


def get_goals(
    status_filter: str | None = None,
    include_todos: bool = False,
    limit: int = 100,
) -> list[Goal]:
    """List goals with optional filtering."""
    with _REGISTRY_LOCK:
        goals = list(_goals.values())
    if status_filter:
        goals = [g for g in goals if g.status == status_filter]
    goals.sort(key=lambda g: (g.status != "active", -g.priority, g.created_at))
    return goals[:limit]


def update_goal(
    goal_id: str,
    title: str | None = None,
    description: str | None = None,
    status: str | None = None,
    priority: int | None = None,
    tags: list[str] | None = None,
    target_date: float | None = None,
) -> Goal | None:
    """Update goal fields."""
    with _REGISTRY_LOCK:
        goal = _goals.get(goal_id)
        if not goal:
            return None
        if title is not None:
            goal.title = title
        if description is not None:
            goal.description = description
        if status is not None:
            if status not in ("active", "completed", "archived"):
                raise ValueError(f"Invalid status: {status}")
            old_status = goal.status
            goal.status = status
            if status == "completed" and old_status != "completed":
                goal.completed_at = time.time()
            elif status != "completed":
                goal.completed_at = None
        if priority is not None:
            goal.priority = max(0, min(3, priority))
        if tags is not None:
            goal.tags = tags
        if target_date is not None:
            goal.target_date = target_date
        goal.updated_at = time.time()
    _save_throttled()
    return goal


def delete_goal(goal_id: str, cascade: bool = False) -> bool:
    """Delete a goal. If cascade=True, also delete its todos."""
    with _REGISTRY_LOCK:
        goal = _goals.get(goal_id)
        if not goal:
            return False
        if cascade:
            for tid in goal.todo_ids:
                _todos.pop(tid, None)
        else:
            # Orphan todos - remove goal_id reference
            for tid in goal.todo_ids:
                if tid in _todos:
                    _todos[tid].goal_id = None
        del _goals[goal_id]
    _save_throttled()
    return True


# --- Todo CRUD ---

def create_todo(
    title: str,
    description: str = "",
    goal_id: str | None = None,
    priority: int = 2,
    tags: list[str] | None = None,
    due_date: float | None = None,
) -> Todo:
    """Create a new todo, optionally linked to a goal."""
    todo = Todo(
        id=_generate_id(),
        title=title,
        description=description,
        priority=max(0, min(3, priority)),
        tags=tags or [],
        goal_id=goal_id,
        due_date=due_date,
    )
    with _REGISTRY_LOCK:
        _todos[todo.id] = todo
        if goal_id and goal_id in _goals:
            _goals[goal_id].todo_ids.append(todo.id)
            _goals[goal_id].updated_at = time.time()
    _save_throttled()
    return todo


def get_todo(todo_id: str) -> Todo | None:
    """Get a todo by ID."""
    with _REGISTRY_LOCK:
        return _todos.get(todo_id)


def get_todos(
    goal_id: str | None = None,
    status_filter: str | None = None,
    tag_filter: str | None = None,
    limit: int = 100,
) -> list[Todo]:
    """List todos with optional filtering."""
    with _REGISTRY_LOCK:
        todos = list(_todos.values())
    if goal_id:
        todos = [t for t in todos if t.goal_id == goal_id]
    if status_filter:
        todos = [t for t in todos if t.status == status_filter]
    if tag_filter:
        todos = [t for t in todos if tag_filter in t.tags]
    todos.sort(key=lambda t: (t.status != "in_progress", t.status != "pending", -t.priority, t.created_at))
    return todos[:limit]


def update_todo(
    todo_id: str,
    title: str | None = None,
    description: str | None = None,
    status: str | None = None,
    priority: int | None = None,
    tags: list[str] | None = None,
    progress: int | None = None,
    due_date: float | None = None,
    goal_id: str | None = None,
) -> Todo | None:
    """Update todo fields."""
    with _REGISTRY_LOCK:
        todo = _todos.get(todo_id)
        if not todo:
            return None
        old_goal_id = todo.goal_id
        old_status = todo.status

        if title is not None:
            todo.title = title
        if description is not None:
            todo.description = description
        if status is not None:
            if status not in ("pending", "in_progress", "completed", "cancelled"):
                raise ValueError(f"Invalid status: {status}")
            todo.status = status
            if status == "completed" and old_status != "completed":
                todo.completed_at = time.time()
                todo.progress = 100
            elif status in ("pending", "in_progress"):
                todo.completed_at = None
        if priority is not None:
            todo.priority = max(0, min(3, priority))
        if tags is not None:
            todo.tags = tags
        if progress is not None:
            todo.progress = max(0, min(100, progress))
            if progress == 100 and todo.status != "completed":
                todo.status = "completed"
                todo.completed_at = time.time()
        if due_date is not None:
            todo.due_date = due_date
        if goal_id is not None:
            todo.goal_id = goal_id

        todo.updated_at = time.time()

        # Handle goal association change
        if goal_id != old_goal_id:
            if old_goal_id and old_goal_id in _goals:
                _goals[old_goal_id].todo_ids = [tid for tid in _goals[old_goal_id].todo_ids if tid != todo_id]
                _goals[old_goal_id].updated_at = time.time()
            if goal_id and goal_id in _goals:
                if todo_id not in _goals[goal_id].todo_ids:
                    _goals[goal_id].todo_ids.append(todo_id)
                _goals[goal_id].updated_at = time.time()

    _save_throttled()
    return todo


def delete_todo(todo_id: str) -> bool:
    """Delete a single todo."""
    with _REGISTRY_LOCK:
        todo = _todos.get(todo_id)
        if not todo:
            return False
        if todo.goal_id and todo.goal_id in _goals:
            _goals[todo.goal_id].todo_ids = [tid for tid in _goals[todo.goal_id].todo_ids if tid != todo_id]
            _goals[todo.goal_id].updated_at = time.time()
        del _todos[todo_id]
    _save_throttled()
    return True


def bulk_update_todos(todo_ids: list[str], updates: dict) -> int:
    """Update multiple todos with the same changes. Returns count updated."""
    count = 0
    for tid in todo_ids:
        if update_todo(tid, **updates):
            count += 1
    return count


# --- Utility Functions ---

def get_all_data() -> dict:
    """Get all todos and goals (for window polling)."""
    with _REGISTRY_LOCK:
        return {
            "todos": [t.to_dict() for t in _todos.values()],
            "goals": [g.to_dict() for g in _goals.values()],
        }


def get_stats() -> dict:
    """Get overall statistics."""
    with _REGISTRY_LOCK:
        total_todos = len(_todos)
        total_goals = len(_goals)
        completed_todos = sum(1 for t in _todos.values() if t.is_completed())
        active_goals = sum(1 for g in _goals.values() if g.status == "active")
        in_progress_todos = sum(1 for t in _todos.values() if t.status == "in_progress")
    return {
        "total_todos": total_todos,
        "completed_todos": completed_todos,
        "in_progress_todos": in_progress_todos,
        "pending_todos": total_todos - completed_todos - in_progress_todos,
        "total_goals": total_goals,
        "active_goals": active_goals,
        "overall_progress": int((completed_todos / total_todos * 100)) if total_todos else 0,
    }


def search(query: str, limit: int = 50) -> dict:
    """Search todos and goals by title/description/tags."""
    query = query.lower()
    with _REGISTRY_LOCK:
        todos = [t for t in _todos.values()
                 if query in t.title.lower() or query in t.description.lower()
                 or any(query in tag.lower() for tag in t.tags)]
        goals = [g for g in _goals.values()
                 if query in g.title.lower() or query in g.description.lower()
                 or any(query in tag.lower() for tag in g.tags)]
    return {
        "todos": [t.to_dict() for t in todos[:limit]],
        "goals": [g.to_dict() for g in goals[:limit]],
    }


# Load on import
_load()

# Save on exit
def _on_exit():
    _save()
atexit.register(_on_exit)