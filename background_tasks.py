"""
Background task management for MCP Tool Commander.
Supports shell commands, Python functions, subprocesses, and NVIDIA AI tasks
with multiple output retrieval methods (polling, blocking wait, callbacks).
"""
import atexit
import json
import os
import signal
import subprocess
import sys
import threading
import time
import uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path
from queue import Queue, Empty
from typing import Any, Callable, Optional
from urllib.parse import urlparse

import requests

import permissions

# Optional import for NVIDIA AI tasks
try:
    from nvidia_ai import run_nvidia_ai_task
    NVIDIA_AI_AVAILABLE = True
except ImportError:
    NVIDIA_AI_AVAILABLE = False
    run_nvidia_ai_task = None

CONFIG_DIR = Path.home() / ".config" / "mcp-tool-commander"
PERSISTENCE_FILE = CONFIG_DIR / "background_tasks.json"
MAX_STORED_TASKS = 1000
DEFAULT_CLEANUP_HOURS = 24
SAVE_THROTTLE_SECONDS = 2.0

_REGISTRY_LOCK = threading.RLock()
_background_tasks: dict[str, "BackgroundTask"] = {}
_last_save_time = 0.0
_python_functions: dict[str, Callable] = {}


@dataclass
class BackgroundTask:
    task_id: str
    task_type: str  # "shell", "python", "subprocess"
    command: str | None
    args: list | dict
    cwd: str
    status: str  # "pending", "running", "completed", "failed", "killed"
    pid: int | None
    stdout: str
    stderr: str
    returncode: int | None
    started_at: float
    completed_at: float | None
    callback_url: str | None
    env: dict | None
    timeout: float
    error: str | None = None

    # Runtime-only fields (not persisted)
    _process: subprocess.Popen | None = field(default=None, repr=False)
    _stdout_thread: threading.Thread | None = field(default=None, repr=False)
    _stderr_thread: threading.Thread | None = field(default=None, repr=False)
    _stdin_thread: threading.Thread | None = field(default=None, repr=False)
    _output_queue: Queue | None = field(default=None, repr=False)
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)
    _completed_event: threading.Event = field(default_factory=threading.Event, repr=False)

    def to_persist_dict(self) -> dict:
        """Return dict with only persistable fields."""
        return {
            "task_id": self.task_id,
            "task_type": self.task_type,
            "command": self.command,
            "args": self.args,
            "cwd": self.cwd,
            "status": self.status,
            "pid": self.pid,
            "stdout": self.stdout,
            "stderr": self.stderr,
            "returncode": self.returncode,
            "started_at": self.started_at,
            "completed_at": self.completed_at,
            "callback_url": self.callback_url,
            "env": self.env,
            "timeout": self.timeout,
            "error": self.error,
        }

    @classmethod
    def from_persist_dict(cls, data: dict) -> "BackgroundTask":
        """Create task from persisted dict (runtime fields will be None)."""
        return cls(
            task_id=data["task_id"],
            task_type=data["task_type"],
            command=data["command"],
            args=data["args"],
            cwd=data["cwd"],
            status=data["status"],
            pid=data["pid"],
            stdout=data["stdout"],
            stderr=data["stderr"],
            returncode=data["returncode"],
            started_at=data["started_at"],
            completed_at=data["completed_at"],
            callback_url=data["callback_url"],
            env=data["env"],
            timeout=data["timeout"],
            error=data.get("error"),
        )

    def append_stdout(self, text: str) -> None:
        with self._lock:
            self.stdout += text

    def append_stderr(self, text: str) -> None:
        with self._lock:
            self.stderr += text

    def set_completed(self, returncode: int, error: str | None = None) -> None:
        with self._lock:
            if returncode < 0:
                self.status = "killed"
            elif returncode != 0 and error:
                self.status = "failed"
            else:
                self.status = "completed"
            self.returncode = returncode
            self.completed_at = time.time()
            self.error = error
            self._completed_event.set()

    def set_killed(self) -> None:
        with self._lock:
            self.status = "killed"
            self.completed_at = time.time()
            self._completed_event.set()

    def is_running(self) -> bool:
        return self.status in ("pending", "running")

    def wait(self, timeout: float | None = None) -> bool:
        """Wait for task completion. Returns True if completed, False if timeout."""
        return self._completed_event.wait(timeout)


def register_python_function(name: str, func: Callable) -> None:
    """Register a Python function that can be run as a background task."""
    _python_functions[name] = func


def _get_persistence_path() -> Path:
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    return PERSISTENCE_FILE


def _save_tasks_throttled() -> None:
    """Save tasks to disk with throttling to avoid excessive I/O."""
    global _last_save_time
    now = time.time()
    if now - _last_save_time < SAVE_THROTTLE_SECONDS:
        return
    _last_save_time = now
    _save_tasks()


def _save_tasks() -> None:
    """Persist all tasks to JSON file."""
    path = _get_persistence_path()
    try:
        with _REGISTRY_LOCK:
            data = [task.to_persist_dict() for task in _background_tasks.values()]
        # Keep only recent tasks to avoid unbounded growth
        if len(data) > MAX_STORED_TASKS:
            data = sorted(data, key=lambda x: x["started_at"], reverse=True)[:MAX_STORED_TASKS]
        path.write_text(json.dumps(data, indent=2))
    except Exception:
        pass  # Best effort


def _load_tasks() -> None:
    """Load tasks from JSON file on startup."""
    path = _get_persistence_path()
    if not path.exists():
        return
    try:
        data = json.loads(path.read_text())
        with _REGISTRY_LOCK:
            for item in data:
                task = BackgroundTask.from_persist_dict(item)
                # Don't restore running tasks - mark them as failed
                if task.is_running():
                    task.status = "failed"
                    task.error = "Server restarted while task was running"
                    task.completed_at = time.time()
                    task._completed_event.set()
                _background_tasks[task.task_id] = task
    except Exception:
        pass  # Corrupted file, start fresh


def _cleanup_old_tasks(max_age_hours: float = DEFAULT_CLEANUP_HOURS) -> int:
    """Remove completed tasks older than max_age_hours. Returns count removed."""
    cutoff = time.time() - (max_age_hours * 3600)
    removed = 0
    with _REGISTRY_LOCK:
        to_remove = [
            tid for tid, task in _background_tasks.items()
            if not task.is_running() and task.completed_at and task.completed_at < cutoff
        ]
        for tid in to_remove:
            del _background_tasks[tid]
            removed += 1
    if removed:
        _save_tasks()
    return removed


def _read_stream(stream, queue: Queue, task: BackgroundTask, is_stdout: bool) -> None:
    """Background thread to read from a process stream."""
    try:
        for line in iter(stream.readline, b''):
            if not line:
                break
            text = line.decode("utf-8", errors="replace")
            if is_stdout:
                task.append_stdout(text)
            else:
                task.append_stderr(text)
            queue.put(("stdout" if is_stdout else "stderr", text))
    except Exception:
        pass
    finally:
        stream.close()


def _run_shell_task(task: BackgroundTask) -> None:
    """Execute a shell command task."""
    resolved_cwd = str(Path(task.cwd).expanduser().resolve())
    allowed, msg = permissions.request_command_permission(task.command or "", resolved_cwd)
    if not allowed:
        task.set_completed(-1, f"Permission denied: {msg}")
        return

    env = os.environ.copy()
    if task.env:
        env.update(task.env)

    try:
        task._process = subprocess.Popen(
            task.command,
            shell=True,
            cwd=resolved_cwd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            stdin=subprocess.PIPE,
            env=env,
            start_new_session=True,
        )
        task.pid = task._process.pid
        task.status = "running"
        _save_tasks_throttled()

        task._output_queue = Queue()
        task._stdout_thread = threading.Thread(
            target=_read_stream, args=(task._process.stdout, task._output_queue, task, True), daemon=True
        )
        task._stderr_thread = threading.Thread(
            target=_read_stream, args=(task._process.stderr, task._output_queue, task, False), daemon=True
        )
        task._stdout_thread.start()
        task._stderr_thread.start()

        # Wait for completion or timeout
        try:
            returncode = task._process.wait(timeout=task.timeout if task.timeout > 0 else None)
            task._stdout_thread.join(timeout=2)
            task._stderr_thread.join(timeout=2)
            task.set_completed(returncode)
        except subprocess.TimeoutExpired:
            # Kill the process group
            if task._process.poll() is None:
                os.killpg(os.getpgid(task._process.pid), signal.SIGTERM)
                time.sleep(1)
                if task._process.poll() is None:
                    os.killpg(os.getpgid(task._process.pid), signal.SIGKILL)
            task.set_completed(-1, f"Task timed out after {task.timeout}s")

    except Exception as e:
        task.set_completed(-1, str(e))
    finally:
        _save_tasks_throttled()
        _maybe_callback(task)


def _run_python_task(task: BackgroundTask) -> None:
    """Execute a Python function task."""
    func = _python_functions.get(task.command or "")
    if not func:
        task.set_completed(-1, f"Python function not registered: {task.command}")
        return

    task.status = "running"
    task.pid = os.getpid()
    _save_tasks_throttled()

    def run_func():
        try:
            kwargs = task.args if isinstance(task.args, dict) else {}
            result = func(**kwargs)
            task.append_stdout(str(result) + "\n")
            task.set_completed(0)
        except Exception as e:
            task.append_stderr(f"Error: {e}\n")
            task.set_completed(-1, str(e))
        finally:
            _save_tasks_throttled()
            _maybe_callback(task)

    thread = threading.Thread(target=run_func, daemon=True)
    thread.start()

    # Monitor for timeout
    def monitor():
        thread.join(timeout=task.timeout if task.timeout > 0 else None)
        if thread.is_alive():
            # Can't really kill a Python thread, but we can mark it
            task.set_completed(-1, f"Python task timed out after {task.timeout}s")
            _save_tasks_throttled()
            _maybe_callback(task)

    threading.Thread(target=monitor, daemon=True).start()


def _run_subprocess_task(task: BackgroundTask) -> None:
    """Execute a subprocess task with full Popen control."""
    resolved_cwd = str(Path(task.cwd).expanduser().resolve())
    # For subprocess: command is the executable, args are the arguments
    if isinstance(task.args, list):
        cmd = [task.command] + task.args
    elif task.args is not None:
        cmd = [task.command] + list(task.args)
    else:
        cmd = [task.command]

    allowed, msg = permissions.request_command_permission(" ".join(cmd), resolved_cwd)
    if not allowed:
        task.set_completed(-1, f"Permission denied: {msg}")
        return

    env = os.environ.copy()
    if task.env:
        env.update(task.env)

    try:
        task._process = subprocess.Popen(
            cmd,
            cwd=resolved_cwd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            stdin=subprocess.PIPE,
            env=env,
            start_new_session=True,
        )
        task.pid = task._process.pid
        task.status = "running"
        _save_tasks_throttled()

        task._output_queue = Queue()
        task._stdout_thread = threading.Thread(
            target=_read_stream, args=(task._process.stdout, task._output_queue, task, True), daemon=True
        )
        task._stderr_thread = threading.Thread(
            target=_read_stream, args=(task._process.stderr, task._output_queue, task, False), daemon=True
        )
        task._stdout_thread.start()
        task._stderr_thread.start()

        try:
            returncode = task._process.wait(timeout=task.timeout if task.timeout > 0 else None)
            task._stdout_thread.join(timeout=2)
            task._stderr_thread.join(timeout=2)
            task.set_completed(returncode)
        except subprocess.TimeoutExpired:
            if task._process.poll() is None:
                os.killpg(os.getpgid(task._process.pid), signal.SIGTERM)
                time.sleep(1)
                if task._process.poll() is None:
                    os.killpg(os.getpgid(task._process.pid), signal.SIGKILL)
            task.set_completed(-1, f"Task timed out after {task.timeout}s")

    except Exception as e:
        task.set_completed(-1, str(e))
    finally:
        _save_tasks_throttled()
        _maybe_callback(task)


def _run_nvidia_ai_task(task: BackgroundTask) -> None:
    """Execute a NVIDIA AI task asynchronously."""
    import asyncio

    task.status = "running"
    task.pid = os.getpid()
    _save_tasks_throttled()

    def run_async():
        try:
            # task.command = model name (e.g., "trillis3d", "flux3", "chatterbox", "whisper")
            # task.args = dict with "operation" and parameters
            model = task.command or ""
            operation = task.args.get("operation", "") if isinstance(task.args, dict) else ""
            params = {k: v for k, v in task.args.items() if k != "operation"} if isinstance(task.args, dict) else {}

            if not model or not operation:
                raise ValueError("nvidia_ai task requires 'command' (model) and 'operation' in args")

            # Run the async function
            loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)
            try:
                result = loop.run_until_complete(run_nvidia_ai_task(model, operation, params))
            finally:
                loop.close()

            if result.get("success"):
                task.append_stdout(json.dumps(result.get("result", {})))
                task.set_completed(0)
            else:
                task.append_stderr(result.get("error", "Unknown error"))
                task.set_completed(-1, result.get("error", "Unknown error"))

        except Exception as e:
            task.append_stderr(f"Error: {e}\n")
            task.set_completed(-1, str(e))
        finally:
            _save_tasks_throttled()
            _maybe_callback(task)

    thread = threading.Thread(target=run_async, daemon=True)
    thread.start()

    # Monitor for timeout
    def monitor():
        thread.join(timeout=task.timeout if task.timeout > 0 else None)
        if thread.is_alive():
            task.set_completed(-1, f"NVIDIA AI task timed out after {task.timeout}s")
            _save_tasks_throttled()
            _maybe_callback(task)

    threading.Thread(target=monitor, daemon=True).start()


def _maybe_callback(task: BackgroundTask) -> None:
    """Fire callback/webhook if configured."""
    if not task.callback_url:
        return
    try:
        payload = {
            "task_id": task.task_id,
            "status": task.status,
            "returncode": task.returncode,
            "stdout": task.stdout,
            "stderr": task.stderr,
            "duration_seconds": (task.completed_at - task.started_at) if task.completed_at else 0,
            "error": task.error,
        }
        requests.post(task.callback_url, json=payload, timeout=10)
    except Exception:
        pass  # Best effort


def create_task(
    task_type: str,
    command: str | None,
    args: list | dict,
    cwd: str = ".",
    timeout: float = 3600,
    callback_url: str | None = None,
    env: dict | None = None,
) -> BackgroundTask:
    """Create and register a new background task."""
    task_id = str(uuid.uuid4())[:8]
    now = time.time()

    task = BackgroundTask(
        task_id=task_id,
        task_type=task_type,
        command=command,
        args=args,
        cwd=cwd,
        status="pending",
        pid=None,
        stdout="",
        stderr="",
        returncode=None,
        started_at=now,
        completed_at=None,
        callback_url=callback_url,
        env=env,
        timeout=timeout,
    )

    with _REGISTRY_LOCK:
        _background_tasks[task_id] = task
    _save_tasks()

    # Start execution in background
    if task_type == "shell":
        threading.Thread(target=_run_shell_task, args=(task,), daemon=True).start()
    elif task_type == "python":
        threading.Thread(target=_run_python_task, args=(task,), daemon=True).start()
    elif task_type == "subprocess":
        threading.Thread(target=_run_subprocess_task, args=(task,), daemon=True).start()
    elif task_type == "nvidia_ai":
        if not NVIDIA_AI_AVAILABLE:
            task.set_completed(-1, "NVIDIA AI support not available. Install nvidia_ai dependencies.")
            return task
        threading.Thread(target=_run_nvidia_ai_task, args=(task,), daemon=True).start()
    else:
        task.set_completed(-1, f"Unknown task_type: {task_type}")
        return task

    return task


def get_task(task_id: str) -> BackgroundTask | None:
    """Get a task by ID."""
    with _REGISTRY_LOCK:
        return _background_tasks.get(task_id)


def list_tasks(status_filter: str | None = None, limit: int = 50) -> list[BackgroundTask]:
    """List tasks, optionally filtered by status."""
    with _REGISTRY_LOCK:
        tasks = list(_background_tasks.values())
    if status_filter and status_filter != "all":
        tasks = [t for t in tasks if t.status == status_filter]
    tasks.sort(key=lambda t: t.started_at, reverse=True)
    return tasks[:limit]


def kill_task(task_id: str, sig: int = signal.SIGTERM) -> bool:
    """Kill a running task. Returns True if task was found and signal sent."""
    task = get_task(task_id)
    if not task or not task.is_running() or not task._process:
        return False

    try:
        if task._process.poll() is None:
            os.killpg(os.getpgid(task._process.pid), sig)
        return True
    except Exception:
        return False


def wait_for_task(task_id: str, timeout: float | None = None, poll_interval: float = 0.5) -> BackgroundTask | None:
    """Wait for a task to complete. Returns the task or None if timeout."""
    task = get_task(task_id)
    if not task:
        return None
    if not task.is_running():
        return task
    task.wait(timeout)
    return task


def cleanup_tasks(max_age_hours: float = DEFAULT_CLEANUP_HOURS) -> int:
    """Remove old completed tasks."""
    return _cleanup_old_tasks(max_age_hours)


def get_all_tasks() -> dict[str, BackgroundTask]:
    """Get all tasks (for persistence/debugging)."""
    with _REGISTRY_LOCK:
        return dict(_background_tasks)


# Load persisted tasks on module import
_load_tasks()

# Cleanup on exit
def _on_exit():
    _save_tasks()
    # Don't kill running tasks - let them continue or be cleaned up on next startup

atexit.register(_on_exit)