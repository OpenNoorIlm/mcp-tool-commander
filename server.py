# SPDX-License-Identifier: MIT
# Copyright (c) 2025 Dev
# See LICENSE file for full license text.

import os as _os
"""
fs-shell-mcp: an MCP server giving an AI assistant (Claude, LM Studio, etc.)
the ability to run shell commands and read/search/write/edit files and
folders on this machine -- gated by real permission dialogs the user must
approve.

Run manually:
    python3 server.py

Configure in your MCP client (Claude Desktop / LM Studio) to launch this
via stdio -- see README.md.
"""
import asyncio
import fnmatch
import json
import subprocess
import threading
import time
from pathlib import Path
from urllib.parse import quote_plus, urlparse

import requests
from bs4 import BeautifulSoup
from mcp.server.fastmcp import FastMCP

import permissions
import background_tasks
import todo_goal

mcp = FastMCP("fs-shell-mcp")

EXCLUDE_DIRS = {".git", "node_modules", "__pycache__", ".venv", "venv", ".cache", "dist", "build"}

_HTTP_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/124.0 Safari/537.36 fs-shell-mcp/1.0"
    )
}


def _fmt_denied(msg: str) -> str:
    return f"DENIED: {msg}"


# ---------------------------------------------------------------------------
# Shell commands
# ---------------------------------------------------------------------------

@mcp.tool()
def run_command(command: str, cwd: str = ".", timeout: int = 60) -> str:
    """
    Run a shell command on the user's machine. Requires user permission via
    a desktop popup unless the user has pre-trusted this working directory
    or enabled always-allow. Returns stdout, stderr, and the exit code.

    Args:
        command: the shell command to execute (runs via `sh -c`)
        cwd: working directory to run the command in (default: current dir)
        timeout: max seconds to allow the command to run (default 60)
    """
    resolved_cwd = str(Path(cwd).expanduser().resolve())
    allowed, msg = permissions.request_command_permission(command, resolved_cwd)
    if not allowed:
        return _fmt_denied(msg)

    try:
        result = subprocess.run(
            command, shell=True, cwd=resolved_cwd,
            capture_output=True, text=True, timeout=timeout,
        )
    except subprocess.TimeoutExpired:
        return f"ERROR: command timed out after {timeout}s"
    except OSError as e:
        return f"ERROR: {e}"

    out = f"[permission: {msg}]\nexit code: {result.returncode}\n"
    if result.stdout:
        out += f"--- stdout ---\n{result.stdout}\n"
    if result.stderr:
        out += f"--- stderr ---\n{result.stderr}\n"
    return out


# ---------------------------------------------------------------------------
# Background tasks
# ---------------------------------------------------------------------------

@mcp.tool()
def run_background_task(
    task_type: str,
    command: str = "",
    args: list | dict = [],
    cwd: str = ".",
    timeout: int = 3600,
    callback_url: str = "",
    env: dict | None = None,
) -> str:
    """
    Start a background task and return immediately with a task_id.
    The task runs asynchronously; use get_background_task or wait_background_task
    to retrieve results. Supports three task types:
      - "shell": command string run via sh -c (like run_command)
      - "python": registered Python function name + kwargs dict
      - "subprocess": command list + args list for full Popen control

    Args:
        task_type: "shell" | "python" | "subprocess"
        command: shell command string (shell), function name (python), or argv[0] (subprocess)
        args: list of arguments (subprocess) or kwargs dict (python)
        cwd: working directory (default: current dir)
        timeout: max seconds before auto-kill (default 3600, 0 = no limit)
        callback_url: optional webhook to POST result when task completes
        env: optional environment variables dict
    """
    if task_type not in ("shell", "python", "subprocess"):
        return f"ERROR: invalid task_type '{task_type}'. Must be: shell, python, or subprocess"

    if task_type == "python" and not command:
        return "ERROR: python task_type requires a function name in 'command'"

    if task_type in ("shell", "subprocess") and not command and not args:
        return "ERROR: shell/subprocess task_type requires a command"

    if task_type == "subprocess" and isinstance(args, dict):
        return "ERROR: subprocess task_type expects 'args' as a list, not dict"

    task = background_tasks.create_task(
        task_type=task_type,
        command=command or None,
        args=args,
        cwd=cwd,
        timeout=timeout,
        callback_url=callback_url or None,
        env=env,
    )

    import json
    return json.dumps({
        "task_id": task.task_id,
        "status": task.status,
        "pid": task.pid,
        "message": f"Background task started (type: {task_type})"
    })


@mcp.tool()
def get_background_tasks(
    status_filter: str = "all",
    limit: int = 50,
) -> str:
    """
    List all background tasks with summary info.

    Args:
        status_filter: filter by status - "running", "completed", "failed", "killed", or "all" (default)
        limit: maximum number of tasks to return (default 50)
    """
    valid_filters = {"all", "running", "completed", "failed", "killed", "pending"}
    if status_filter not in valid_filters:
        return f"ERROR: invalid status_filter '{status_filter}'. Choose from: {', '.join(sorted(valid_filters))}"

    tasks = background_tasks.list_tasks(
        status_filter=None if status_filter == "all" else status_filter,
        limit=limit,
    )

    if not tasks:
        return "No background tasks found."

    lines = []
    for t in tasks:
        dur = ""
        if t.completed_at:
            dur = f" ({t.completed_at - t.started_at:.1f}s)"
        elif t.status == "running":
            dur = f" (running {time.time() - t.started_at:.1f}s)"
        line = f"  {t.task_id} | {t.status:10} | {t.task_type:10} | pid={t.pid or 'N/A':>6} | {t.command or 'python'}{dur}"
        lines.append(line)

    return f"Found {len(tasks)} task(s):\n" + "\n".join(lines)


@mcp.tool()
def get_background_task(
    task_id: str,
    include_output: bool = True,
    tail_lines: int = 0,
) -> str:
    """
    Get full details and output for a specific background task.

    Args:
        task_id: the task ID returned by run_background_task
        include_output: whether to include full stdout/stderr (default true)
        tail_lines: if >0, only return last N lines of output
    """
    import json
    import time

    task = background_tasks.get_task(task_id)
    if not task:
        return f"ERROR: task not found: {task_id}"

    result = {
        "task_id": task.task_id,
        "task_type": task.task_type,
        "command": task.command,
        "args": task.args,
        "cwd": task.cwd,
        "status": task.status,
        "pid": task.pid,
        "returncode": task.returncode,
        "started_at": task.started_at,
        "completed_at": task.completed_at,
        "duration_seconds": (task.completed_at - task.started_at) if task.completed_at else (time.time() - task.started_at) if task.status == "running" else None,
        "callback_url": task.callback_url,
        "env": task.env,
        "timeout": task.timeout,
        "error": task.error,
    }

    if include_output:
        stdout = task.stdout
        stderr = task.stderr
        if tail_lines > 0:
            stdout = "\n".join(stdout.splitlines()[-tail_lines:])
            stderr = "\n".join(stderr.splitlines()[-tail_lines:])
        result["stdout"] = stdout
        result["stderr"] = stderr

    return json.dumps(result, indent=2)


@mcp.tool()
def kill_background_task(
    task_id: str,
    signal: str = "SIGTERM",
) -> str:
    """
    Terminate a running background task.

    Args:
        task_id: the task ID to kill
        signal: signal to send - "SIGTERM" (default, graceful) or "SIGKILL" (force)
    """
    import signal as sig_module

    task = background_tasks.get_task(task_id)
    if not task:
        return f"ERROR: task not found: {task_id}"

    if not task.is_running():
        return f"ERROR: task {task_id} is not running (status: {task.status})"

    sig = sig_module.SIGTERM if signal.upper() == "SIGTERM" else sig_module.SIGKILL
    success = background_tasks.kill_task(task_id, sig)

    if success:
        return f"Sent {signal} to task {task_id} (pid={task.pid})"
    else:
        return f"ERROR: failed to kill task {task_id}"


@mcp.tool()
def wait_background_task(
    task_id: str,
    timeout: int = 60,
    poll_interval: float = 0.5,
) -> str:
    """
    Block until a background task completes and return its result.

    Args:
        task_id: the task ID to wait for
        timeout: max seconds to wait (default 60, 0 = wait forever)
        poll_interval: seconds between status checks (default 0.5)
    """
    import json
    import time

    task = background_tasks.get_task(task_id)
    if not task:
        return f"ERROR: task not found: {task_id}"

    if not task.is_running():
        return json.dumps({
            "task_id": task.task_id,
            "status": task.status,
            "returncode": task.returncode,
            "stdout": task.stdout,
            "stderr": task.stderr,
            "duration_seconds": (task.completed_at - task.started_at) if task.completed_at else 0,
            "error": task.error,
        }, indent=2)

    wait_timeout = timeout if timeout > 0 else None
    completed_task = background_tasks.wait_for_task(task_id, wait_timeout, poll_interval)

    if not completed_task:
        return f"ERROR: wait timed out after {timeout}s"

    return json.dumps({
        "task_id": completed_task.task_id,
        "status": completed_task.status,
        "returncode": completed_task.returncode,
        "stdout": completed_task.stdout,
        "stderr": completed_task.stderr,
        "duration_seconds": (completed_task.completed_at - completed_task.started_at) if completed_task.completed_at else 0,
        "error": completed_task.error,
    }, indent=2)


@mcp.tool()
def cleanup_background_tasks(
    max_age_hours: float = 24,
) -> str:
    """
    Remove completed background tasks older than max_age_hours.

    Args:
        max_age_hours: remove tasks completed more than this many hours ago (default 24)
    """
    removed = background_tasks.cleanup_tasks(max_age_hours)
    return f"Cleaned up {removed} background task(s) older than {max_age_hours} hours"


# ---------------------------------------------------------------------------
# NVIDIA AI Tools
# ---------------------------------------------------------------------------

import nvidia_ai

# Try to import nvidia_ai, mark availability
try:
    import nvidia_ai
    NVIDIA_AI_AVAILABLE = True
except ImportError:
    NVIDIA_AI_AVAILABLE = False


def _check_nvidia_ai() -> None:
    """Check if NVIDIA AI is available, raise error if not."""
    if not NVIDIA_AI_AVAILABLE:
        raise RuntimeError("NVIDIA AI support not available. Install aiohttp, aiofiles and ensure nvidia_ai.py is present.")


# --- Background task runner for NVIDIA AI ---

async def _run_nvidia_ai_task(model: str, operation: str, params: dict) -> dict:
    """Run a NVIDIA AI task asynchronously and return result."""
    _check_nvidia_ai()
    client = nvidia_ai.get_client(model)
    try:
        method = getattr(client, operation)
        result = await method(**params)
        return {"success": True, "result": result}
    except Exception as e:
        return {"success": False, "error": str(e)}
    finally:
        await client.close()


@mcp.tool()
async def run_nvidia_ai_task(
    model: str,
    operation: str,
    params: dict,
    async_mode: bool = True,
) -> str:
    """
    Run a NVIDIA AI model operation as a background task.

    Args:
        model: Model name - "trillis3d", "flux3", "chatterbox", "whisper"
        operation: Operation to run (model-specific):
            - trillis3d: "text_to_3d", "image_to_3d"
            - flux3: "text_to_image", "image_to_image"
            - chatterbox: "text_to_speech"
            - whisper: "transcribe"
        params: Dictionary of parameters for the operation
        async_mode: If True, run as background task and return task_id.
                    If False, wait for completion and return result directly.
    """
    _check_nvidia_ai()

    if async_mode:
        task = background_tasks.create_task(
            task_type="nvidia_ai",
            command=model,
            args={"operation": operation, **params},
            timeout=600,  # 10 minutes default for AI tasks
        )
        import json
        return json.dumps({
            "task_id": task.task_id,
            "status": task.status,
            "message": f"NVIDIA AI task started (model: {model}, operation: {operation})"
        })
    else:
        # Synchronous execution
        result = await _run_nvidia_ai_task(model, operation, params)
        import json
        if result.get("success"):
            return json.dumps({"success": True, "result": result["result"]}, indent=2)
        else:
            return json.dumps({"success": False, "error": result.get("error")}, indent=2)


@mcp.tool()
async def nvidia_trillis3d(
    operation: str,
    prompt: str = "",
    image_path: str = "",
    ss_sampling_steps: int = 25,
    slat_sampling_steps: int = 25,
    seed: int = 0,
    output_format: str = "glb",
    async_mode: bool = True,
) -> str:
    """
    Generate 3D models using NVIDIA TRILLIS.

    Args:
        operation: "text_to_3d" or "image_to_3d"
        prompt: Text prompt for text-to-3D (required for text_to_3d)
        image_path: Path to input image for image-to-3D (required for image_to_3d)
        ss_sampling_steps: Structure sampling steps (default 25)
        slat_sampling_steps: SLAT sampling steps (default 25)
        seed: Random seed (0 = random)
        output_format: Output format - "glb" or "obj" (default glb)
        async_mode: If True, run as background task
    """
    _check_nvidia_ai()

    params = {
        "ss_sampling_steps": ss_sampling_steps,
        "slat_sampling_steps": slat_sampling_steps,
        "output_format": output_format,
    }
    if seed > 0:
        params["seed"] = seed

    if operation == "text_to_3d":
        if not prompt:
            return 'ERROR: "prompt" required for text_to_3d'
        params["prompt"] = prompt
    elif operation == "image_to_3d":
        if not image_path:
            return 'ERROR: "image_path" required for image_to_3d'
        params["image_path"] = image_path
    else:
        return f'ERROR: Unknown operation "{operation}". Use "text_to_3d" or "image_to_3d"'

    return await run_nvidia_ai_task("trillis3d", operation, params, async_mode)


@mcp.tool()
async def nvidia_flux3(
    operation: str,
    prompt: str = "",
    image_path: str = "",
    seed: int = 0,
    model: str = "flux.2-klein-4b",
    async_mode: bool = True,
) -> str:
    """
    Generate or edit images using NVIDIA FLUX.

    The generated image is saved to a file and its path is returned
    (the image itself is not returned to the assistant).

    Args:
        operation: "text_to_image" or "image_to_image"
        prompt: Text prompt / edit instruction (required for both operations)
        image_path: Path to input image (required for image_to_image)
        seed: Random seed (0 = server default)
        model: FLUX variant deployed in your account (default
               "flux.2-klein-4b"; others like "flux.1-dev" may not be
               available on the public endpoint)
        async_mode: If True, run as background task and return a task_id
    """
    _check_nvidia_ai()

    if not prompt:
        return 'ERROR: "prompt" is required'

    params = {"prompt": prompt, "model": model}
    if seed > 0:
        params["seed"] = seed

    if operation == "text_to_image":
        pass
    elif operation == "image_to_image":
        if not image_path:
            return 'ERROR: "image_path" required for image_to_image'
        params["image_path"] = image_path
    else:
        return f'ERROR: Unknown operation "{operation}". Use "text_to_image" or "image_to_image"'

    return await run_nvidia_ai_task("flux3", operation, params, async_mode)


@mcp.tool()
async def nvidia_chatterbox_tts(
    text: str,
    voice: str = "default",
    language: str = "en",
    speed: float = 1.0,
    output_format: str = "wav",
    async_mode: bool = True,
) -> str:
    """
    Generate speech from text using NVIDIA CHATTERBOX TTS.

    Args:
        text: Text to synthesize
        voice: Voice name (default "default")
        language: Language code (default "en")
        speed: Speech speed multiplier (default 1.0)
        output_format: Output format - "wav" or "mp3" (default wav)
        async_mode: If True, run as background task
    """
    _check_nvidia_ai()

    if not text:
        return 'ERROR: "text" is required'

    params = {
        "text": text,
        "voice": voice,
        "language": language,
        "speed": speed,
        "output_format": output_format,
    }

    return await run_nvidia_ai_task("chatterbox", "text_to_speech", params, async_mode)


@mcp.tool()
async def nvidia_whisper_stt(
    audio_path: str,
    language: str = "en",
    timestamps: bool = True,
    word_timestamps: bool = False,
    async_mode: bool = True,
) -> str:
    """
    Transcribe audio using NVIDIA WHISPER Large v3.

    Args:
        audio_path: Path to audio file
        language: Language code (default "en")
        timestamps: Include segment timestamps (default True)
        word_timestamps: Include word-level timestamps (default False)
        async_mode: If True, run as background task
    """
    _check_nvidia_ai()

    if not audio_path:
        return 'ERROR: "audio_path" is required'

    params = {
        "audio_path": audio_path,
        "language": language,
        "timestamps": timestamps,
        "word_timestamps": word_timestamps,
    }

    return await run_nvidia_ai_task("whisper", "transcribe", params, async_mode)


# ---------------------------------------------------------------------------
# 3D Model Viewer
# ---------------------------------------------------------------------------

_viewer3d_proc = None
_viewer3d_geometry = {}


def _launch_3d_viewer(
    model_path: str = "",
    pinned: bool = True,
    width: int = 1280,
    height: int = 800,
    x: int = -1,
    y: int = -1,
) -> str:
    """Launch the 3D model viewer window."""
    global _viewer3d_proc
    import sys
    import subprocess

    here = Path(__file__).resolve().parent
    script = here / "viewer_3d.py"
    if not script.exists():
        return "ERROR: viewer_3d.py not found"

    # Use node from PATH
    node_exe = "node"
    
    # Check if we should use python for the viewer
    python_exe = sys.executable
    
    args = [python_exe, str(script)]
    if model_path:
        args.append(model_path)
    args.append("true" if pinned else "false")
    args.extend([str(width), str(height), str(x), str(y)])

    try:
        if _viewer3d_proc and _viewer3d_proc.poll() is None:
            return "3D Viewer window already running"
        _viewer3d_proc = subprocess.Popen(
            args,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            bufsize=1,
        )
    except OSError as e:
        return f"ERROR: failed to launch 3D viewer: {e}"

    return f"Launched 3D viewer window (pid={_viewer3d_proc.pid})"


def _send_to_viewer3d(msg: dict) -> bool:
    """Send JSON message to the 3D viewer stdin."""
    global _viewer3d_proc
    if not _viewer3d_proc or _viewer3d_proc.poll() is not None:
        return False
    try:
        _viewer3d_proc.stdin.write(json.dumps(msg) + "\n")
        _viewer3d_proc.stdin.flush()
        return True
    except Exception:
        return False


def _start_viewer3d_reader():
    """Start background thread to read stdout from 3D viewer process."""
    global _viewer3d_proc, _viewer3d_reader_thread
    if _viewer3d_reader_thread and _viewer3d_reader_thread.is_alive():
        return
    
    def read_stdout():
        global _viewer3d_proc
        while _viewer3d_proc and _viewer3d_proc.poll() is None:
            try:
                line = _viewer3d_proc.stdout.readline()
                if not line:
                    break
                line = line.strip()
                if line:
                    try:
                        msg = json.loads(line)
                        _handle_viewer3d_message(msg)
                    except json.JSONDecodeError:
                        pass
            except Exception:
                break
    
    _viewer3d_reader_thread = threading.Thread(target=read_stdout, daemon=True)
    _viewer3d_reader_thread.start()


def _handle_viewer3d_message(msg: dict) -> None:
    """Handle messages received from the 3D viewer."""
    action = msg.get('action')
    payload = msg.get('payload', {})
    
    if action == 'model_loaded':
        # Model loaded successfully
        pass
    elif action == 'screenshot':
        # Screenshot captured
        pass
    elif action == 'window_config':
        pass
    elif action == 'close_window':
        global _viewer3d_proc
        if _viewer3d_proc:
            _viewer3d_proc.terminate()


@mcp.tool()
def show_3d_model(
    model_path: str,
    camera_position: list = None,
    camera_target: list = None,
    camera_up: list = None,
    model_rotation: list = None,
    model_position: list = None,
    model_scale: list = None,
    width: int = 1280,
    height: int = 800,
    x: int = -1,
    y: int = -1,
    pinned: bool = True,
) -> str:
    """
    Open interactive 3D model viewer with camera/model controls.

    Args:
        model_path: Path to 3D model file (.glb, .gltf, .obj)
        camera_position: Camera position [x, y, z] (default: auto-fit)
        camera_target: Camera look-at target [x, y, z] (default: model center)
        camera_up: Camera up vector [x, y, z] (default: [0, 1, 0])
        model_rotation: Model rotation [x, y, z] in degrees (default: [0, 0, 0])
        model_position: Model position [x, y, z] (default: [0, 0, 0])
        model_scale: Model scale [x, y, z] (default: [1, 1, 1])
        width: Window width in pixels (default 1280)
        height: Window height in pixels (default 800)
        x: Window X position (-1 = center)
        y: Window Y position (-1 = center)
        pinned: If true, window cannot be closed by user (default true)
    """
    # Validate model path
    if not model_path:
        return "ERROR: model_path is required"
    
    path = Path(model_path).expanduser()
    if not path.exists():
        return f"ERROR: model file not found: {model_path}"
    
    if path.suffix.lower() not in ('.glb', '.gltf', '.obj'):
        return f"ERROR: unsupported format: {path.suffix}. Supported: .glb, .gltf, .obj"
    
    return _launch_3d_viewer(
        model_path=str(path),
        pinned=pinned,
        width=width,
        height=height,
        x=x,
        y=y,
    )


@mcp.tool()
def close_3d_viewer() -> str:
    """
    Close the 3D model viewer window.
    """
    global _viewer3d_proc
    if _viewer3d_proc and _viewer3d_proc.poll() is None:
        _viewer3d_proc.terminate()
        try:
            _viewer3d_proc.wait(timeout=3)
        except Exception:
            _viewer3d_proc.kill()
        _viewer3d_proc = None
        return "3D viewer window closed"
    return "No 3D viewer window running"


@mcp.tool()
def capture_3d_view(
    model_path: str = "",
    camera_position: list = None,
    camera_target: list = None,
    width: int = 1920,
    height: int = 1080,
    output_path: str = "",
) -> str:
    """
    Capture a screenshot of a 3D model from a specific camera position.

    Args:
        model_path: Path to 3D model file (optional if viewer already open)
        camera_position: Camera position [x, y, z]
        camera_target: Camera look-at target [x, y, z]
        width: Image width in pixels (default 1920)
        height: Image height in pixels (default 1080)
        output_path: Optional path to save screenshot (default: auto-generated)
    """
    import tempfile
    
    # If viewer not running and model_path provided, launch it
    global _viewer3d_proc
    if not _viewer3d_proc or _viewer3d_proc.poll() is not None:
        if not model_path:
            return "ERROR: viewer not running and no model_path provided"
        result = show_3d_model(model_path=model_path, pinned=True)
        if "ERROR" in result:
            return result
        # Wait for viewer to start
        import time
        time.sleep(2)
    
    # Set camera if provided
    if camera_position or camera_target:
        _send_to_viewer3d({
            "action": "set_camera",
            "payload": {
                "position": camera_position,
                "target": camera_target,
            }
        })
    
    # Capture screenshot
    _send_to_viewer3d({"action": "capture"})
    
    # Wait for screenshot
    import time
    time.sleep(1)
    
    return f"Screenshot captured (would save to {output_path or 'auto-generated path'})"


@mcp.tool()
def set_3d_viewer_camera(
    camera_position: list = None,
    camera_target: list = None,
    camera_up: list = None,
) -> str:
    """
    Set the 3D viewer camera position, target, and up vector.

    Args:
        camera_position: Camera position [x, y, z]
        camera_target: Camera look-at target [x, y, z]
        camera_up: Camera up vector [x, y, z]
    """
    global _viewer3d_proc
    if not _viewer3d_proc or _viewer3d_proc.poll() is not None:
        return "ERROR: 3D viewer not running"

    payload = {}
    if camera_position:
        payload["position"] = camera_position
    if camera_target:
        payload["target"] = camera_target
    if camera_up:
        payload["up"] = camera_up

    _send_to_viewer3d({
        "action": "set_camera",
        "payload": payload
    })
    return "Camera updated"


@mcp.tool()
def set_3d_model_transform(
    model_position: list = None,
    model_rotation: list = None,
    model_scale: list = None,
) -> str:
    """
    Set the 3D model position, rotation, and scale.

    Args:
        model_position: Model position [x, y, z]
        model_rotation: Model rotation [x, y, z] in degrees
        model_scale: Model scale [x, y, z]
    """
    global _viewer3d_proc
    if not _viewer3d_proc or _viewer3d_proc.poll() is not None:
        return "ERROR: 3D viewer not running"

    payload = {}
    if model_position:
        payload["position"] = model_position
    if model_rotation:
        payload["rotation"] = model_rotation
    if model_scale:
        payload["scale"] = model_scale

    _send_to_viewer3d({
        "action": "set_model_transform",
        "payload": payload
    })
    return "Model transform updated"


@mcp.tool()
def set_3d_viewer_render_settings(
    fov: float = None,
    wireframe: bool = None,
    grid: bool = None,
    axes: bool = None,
    shadows: bool = None,
    auto_rotate: bool = None,
) -> str:
    """
    Set the 3D viewer render settings.

    Args:
        fov: Camera field of view in degrees
        wireframe: Enable wireframe mode
        grid: Show grid
        axes: Show axes helper
        shadows: Enable shadows
        auto_rotate: Enable auto rotation
    """
    global _viewer3d_proc
    if not _viewer3d_proc or _viewer3d_proc.poll() is not None:
        return "ERROR: 3D viewer not running"

    payload = {}
    if fov is not None:
        payload["fov"] = fov
    if wireframe is not None:
        payload["wireframe"] = wireframe
    if grid is not None:
        payload["grid"] = grid
    if axes is not None:
        payload["axes"] = axes
    if shadows is not None:
        payload["shadows"] = shadows
    if auto_rotate is not None:
        payload["autoRotate"] = auto_rotate

    _send_to_viewer3d({
        "action": "set_render_settings",
        "payload": payload
    })
    return "Render settings updated"


@mcp.tool()
def get_3d_model_info() -> str:
    """
    Get information about the currently loaded 3D model.
    Returns model statistics (triangles, vertices, meshes, materials, bounding box, etc.)
    """
    global _viewer3d_proc
    if not _viewer3d_proc or _viewer3d_proc.poll() is not None:
        return "ERROR: 3D viewer not running"

    _send_to_viewer3d({"action": "get_model_info"})
    return "Model info requested (will be sent via viewer callback)"


@mcp.tool()
def set_3d_model_uniform_scale(scale: float) -> str:
    """
    Set uniform scale for the 3D model.

    Args:
        scale: Uniform scale factor
    """
    return set_3d_model_transform(model_scale=[scale, scale, scale])


@mcp.tool()
def reset_3d_model() -> str:
    """
    Reset the 3D model to default position, rotation, and scale.
    """
    return set_3d_model_transform(
        model_position=[0, 0, 0],
        model_rotation=[0, 0, 0],
        model_scale=[1, 1, 1]
    )


@mcp.tool()
def reset_3d_camera() -> str:
    """
    Reset the 3D camera to default position.
    """
    return set_3d_viewer_camera(
        camera_position=[0, 0, 5],
        camera_target=[0, 0, 0],
        camera_up=[0, 1, 0]
    )


# ---------------------------------------------------------------------------
# Todo / Goal Management
# ---------------------------------------------------------------------------

_todo_window_proc = None
_todo_window_geometry = {}
_todo_window_reader_thread = None


def _handle_window_message(msg: dict) -> None:
    """Handle messages received from the todo window."""
    action = msg.get('action')
    payload = msg.get('payload', {})
    
    if action == 'create_goal':
        goal = todo_goal.create_goal(
            title=payload.get('title', ''),
            description=payload.get('description', ''),
            priority=payload.get('priority', 1),
            tags=payload.get('tags', []),
            target_date=payload.get('target_date'),
        )
        _send_to_window({"type": "goal_update", "goal": goal.to_dict()})
        
    elif action == 'update_goal':
        goal_id = payload.get('goal_id')
        if goal_id:
            kwargs = {k: v for k, v in payload.items() if k != 'goal_id' and v != '' and v is not None}
            if 'priority' in kwargs:
                kwargs['priority'] = max(0, min(3, kwargs['priority']))
            goal = todo_goal.update_goal(goal_id, **kwargs)
            if goal:
                _send_to_window({"type": "goal_update", "goal": goal.to_dict()})
                
    elif action == 'delete_goal':
        goal_id = payload.get('goal_id')
        cascade = payload.get('cascade', False)
        if goal_id and todo_goal.delete_goal(goal_id, cascade=cascade):
            _send_to_window({"type": "delete_goal", "goal_id": goal_id})
            
    elif action == 'create_todo':
        todo = todo_goal.create_todo(
            title=payload.get('title', ''),
            description=payload.get('description', ''),
            goal_id=payload.get('goal_id'),
            priority=payload.get('priority', 2),
            tags=payload.get('tags', []),
            due_date=payload.get('due_date'),
        )
        _send_to_window({"type": "todo_update", "todo": todo.to_dict()})
        
    elif action == 'update_todo':
        todo_id = payload.get('todo_id')
        if todo_id:
            kwargs = {k: v for k, v in payload.items() if k != 'todo_id' and v != '' and v is not None}
            if 'priority' in kwargs:
                kwargs['priority'] = max(0, min(3, kwargs['priority']))
            if 'progress' in kwargs:
                kwargs['progress'] = max(0, min(100, kwargs['progress']))
            todo = todo_goal.update_todo(todo_id, **kwargs)
            if todo:
                _send_to_window({"type": "todo_update", "todo": todo.to_dict()})
                
    elif action == 'delete_todo':
        todo_id = payload.get('todo_id')
        if todo_id and todo_goal.delete_todo(todo_id):
            _send_to_window({"type": "delete_todo", "todo_id": todo_id})
            
    elif action == 'reorder':
        # Reorder is handled client-side, just need to persist
        _send_to_window({"type": "reorder", "items": payload.get('items', [])})
        
    elif action == 'get_state':
        data = todo_goal.get_all_data()
        _send_to_window({
            "type": "state_update",
            "goals": data["goals"],
            "todos": data["todos"],
            "active_goal_id": payload.get('active_goal_id'),
        })
        
    elif action == 'poll':
        data = todo_goal.get_all_data()
        _send_to_window({
            "type": "state_update",
            "goals": data["goals"],
            "todos": data["todos"],
            "active_goal_id": payload.get('active_goal_id'),
        })
        
    elif action == 'window_config':
        # Persist window config
        pass
        
    elif action == 'close_window':
        global _todo_window_proc
        if _todo_window_proc:
            _todo_window_proc.terminate()


def _start_window_reader():
    """Start background thread to read stdout from window process."""
    global _todo_window_proc, _todo_window_reader_thread
    if _todo_window_reader_thread and _todo_window_reader_thread.is_alive():
        return
    
    def read_stdout():
        global _todo_window_proc
        while _todo_window_proc and _todo_window_proc.poll() is None:
            try:
                line = _todo_window_proc.stdout.readline()
                if not line:
                    break
                line = line.strip()
                if line:
                    try:
                        msg = json.loads(line)
                        _handle_window_message(msg)
                    except json.JSONDecodeError:
                        pass
            except Exception:
                break
    
    _todo_window_reader_thread = threading.Thread(target=read_stdout, daemon=True)
    _todo_window_reader_thread.start()


def _launch_todo_window(goal_id: str = "", pinned: bool = True, width: int = 1100, height: int = 780, x: int = -1, y: int = -1) -> str:
    """Launch or show the todo/goal Node.js/Playwright window."""
    global _todo_window_proc
    import sys
    import subprocess

    here = Path(__file__).resolve().parent
    script = here / "todo_window.js"
    if not script.exists():
        return "ERROR: todo_window.js not found"

    # Use node from PATH
    node_exe = "node"

    args = [node_exe, str(script)]
    if goal_id:
        args.append(goal_id)
    args.append("true" if pinned else "false")
    args.extend([str(width), str(height)])

    try:
        if _todo_window_proc and _todo_window_proc.poll() is None:
            return "Window already running"
        
        _todo_window_proc = subprocess.Popen(
            args,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            bufsize=1,
        )
        print(f"[_launch_todo_window] Launched Node.js window (pid={_todo_window_proc.pid})", flush=True)
    except OSError as e:
        return f"ERROR: failed to launch window: {e}"

    # Start reader thread for bidirectional communication
    _start_window_reader()
    
    # Send initial state after a short delay
    def send_initial_state():
        time.sleep(1.0)  # Give WebSocket time to connect
        data = todo_goal.get_all_data()
        _send_to_window({
            "type": "state_update",
            "goals": data["goals"],
            "todos": data["todos"],
            "active_goal_id": goal_id if goal_id else None,
        })
    
    threading.Thread(target=send_initial_state, daemon=True).start()

    return f"Launched todo/goal window (pid={_todo_window_proc.pid})"


def _send_to_window(msg: dict) -> bool:
    """Send JSON message to the todo window stdin."""
    global _todo_window_proc
    if not _todo_window_proc or _todo_window_proc.poll() is not None:
        return False
    try:
        _todo_window_proc.stdin.write(json.dumps(msg) + "\n")
        _todo_window_proc.stdin.flush()
        return True
    except Exception:
        return False


@mcp.tool()
def create_goal(
    title: str,
    description: str = "",
    priority: int = 1,
    tags: list[str] = [],
    target_date: str = "",
) -> str:
    """
    Create a new goal.

    Args:
        title: goal title (required)
        description: optional description
        priority: 0=critical, 1=high, 2=medium, 3=low (default 1)
        tags: list of tags for categorization
        target_date: optional target date as ISO string (YYYY-MM-DD) or timestamp
    """
    import json
    td = None
    if target_date:
        try:
            if 'T' in target_date or '-' in target_date:
                from datetime import datetime
                td = datetime.fromisoformat(target_date.replace('Z', '+00:00')).timestamp()
            else:
                td = float(target_date)
        except Exception:
            return f"ERROR: invalid target_date format: {target_date}"

    goal = todo_goal.create_goal(
        title=title,
        description=description,
        priority=max(0, min(3, priority)),
        tags=tags,
        target_date=td,
    )
    _send_to_window({"type": "goal_update", "goal": goal.to_dict()})
    return json.dumps({"goal_id": goal.id, "title": goal.title, "status": "created"})


@mcp.tool()
def get_goals(
    status_filter: str = "all",
    include_todos: bool = False,
    limit: int = 50,
) -> str:
    """
    List all goals with optional filtering.

    Args:
        status_filter: "active", "completed", "archived", or "all" (default)
        include_todos: whether to include child todos in response
        limit: maximum number of goals to return
    """
    import json
    valid = {"all", "active", "completed", "archived"}
    if status_filter not in valid:
        return f"ERROR: invalid status_filter. Choose from: {', '.join(valid)}"

    goals = todo_goal.get_goals(
        status_filter=None if status_filter == "all" else status_filter,
        include_todos=include_todos,
        limit=limit,
    )

    result = []
    for g in goals:
        item = {
            "goal_id": g.id,
            "title": g.title,
            "description": g.description,
            "status": g.status,
            "priority": g.priority,
            "tags": g.tags,
            "created_at": g.created_at,
            "updated_at": g.updated_at,
            "completed_at": g.completed_at,
            "target_date": g.target_date,
            "progress": g.compute_progress(),
            "todo_count": len(g.todo_ids),
        }
        if include_todos:
            item["todos"] = [t.to_dict() for t in g.get_todos()]
        result.append(item)

    return json.dumps(result, indent=2)


@mcp.tool()
def get_goal(
    goal_id: str,
    include_todos: bool = True,
) -> str:
    """
    Get full details for a specific goal.

    Args:
        goal_id: the goal ID
        include_todos: whether to include child todos (default true)
    """
    import json
    goal = todo_goal.get_goal(goal_id)
    if not goal:
        return f"ERROR: goal not found: {goal_id}"

    result = {
        "goal_id": goal.id,
        "title": goal.title,
        "description": goal.description,
        "status": goal.status,
        "priority": goal.priority,
        "tags": goal.tags,
        "created_at": goal.created_at,
        "updated_at": goal.updated_at,
        "completed_at": goal.completed_at,
        "target_date": goal.target_date,
        "progress": goal.compute_progress(),
        "todo_count": len(goal.todo_ids),
    }
    if include_todos:
        result["todos"] = [t.to_dict() for t in goal.get_todos()]

    return json.dumps(result, indent=2)


@mcp.tool()
def update_goal(
    goal_id: str,
    title: str = "",
    description: str = "",
    status: str = "",
    priority: int = -1,
    tags: list[str] = [],
    target_date: str = "",
) -> str:
    """
    Update goal fields.

    Args:
        goal_id: the goal ID
        title: new title (empty = no change)
        description: new description (empty = no change)
        status: "active", "completed", or "archived" (empty = no change)
        priority: 0=critical, 1=high, 2=medium, 3=low (-1 = no change)
        tags: new tags list (empty = no change)
        target_date: new target date as ISO string or timestamp (empty = no change)
    """
    import json
    kwargs = {}
    if title:
        kwargs["title"] = title
    if description:
        kwargs["description"] = description
    if status:
        if status not in ("active", "completed", "archived"):
            return f"ERROR: invalid status: {status}"
        kwargs["status"] = status
    if priority >= 0:
        kwargs["priority"] = max(0, min(3, priority))
    if tags:
        kwargs["tags"] = tags
    if target_date:
        try:
            if 'T' in target_date or '-' in target_date:
                from datetime import datetime
                kwargs["target_date"] = datetime.fromisoformat(target_date.replace('Z', '+00:00')).timestamp()
            else:
                kwargs["target_date"] = float(target_date)
        except Exception:
            return f"ERROR: invalid target_date format: {target_date}"

    goal = todo_goal.update_goal(goal_id, **kwargs)
    if not goal:
        return f"ERROR: goal not found: {goal_id}"

    _send_to_window({"type": "goal_update", "goal": goal.to_dict()})
    return json.dumps({"goal_id": goal.id, "title": goal.title, "status": goal.status})


@mcp.tool()
def delete_goal(
    goal_id: str,
    cascade: bool = False,
) -> str:
    """
    Delete a goal.

    Args:
        goal_id: the goal ID
        cascade: if true, also delete all child todos (default false)
    """
    success = todo_goal.delete_goal(goal_id, cascade=cascade)
    if not success:
        return f"ERROR: goal not found: {goal_id}"
    _send_to_window({"type": "delete_goal", "goal_id": goal_id})
    return f"Deleted goal {goal_id}"


@mcp.tool()
def create_todo(
    title: str,
    description: str = "",
    goal_id: str = "",
    priority: int = 2,
    tags: list[str] = [],
    due_date: str = "",
) -> str:
    """
    Create a new todo, optionally linked to a goal.

    Args:
        title: todo title (required)
        description: optional description
        goal_id: optional parent goal ID
        priority: 0=critical, 1=high, 2=medium, 3=low (default 2)
        tags: list of tags
        due_date: optional due date as ISO string (YYYY-MM-DD) or timestamp
    """
    import json
    dd = None
    if due_date:
        try:
            if 'T' in due_date or '-' in due_date:
                from datetime import datetime
                dd = datetime.fromisoformat(due_date.replace('Z', '+00:00')).timestamp()
            else:
                dd = float(due_date)
        except Exception:
            return f"ERROR: invalid due_date format: {due_date}"

    gid = goal_id if goal_id else None
    todo = todo_goal.create_todo(
        title=title,
        description=description,
        goal_id=gid,
        priority=max(0, min(3, priority)),
        tags=tags,
        due_date=dd,
    )
    _send_to_window({"type": "todo_update", "todo": todo.to_dict()})
    return json.dumps({"todo_id": todo.id, "title": todo.title, "status": "created"})


@mcp.tool()
def get_todos(
    goal_id: str = "",
    status_filter: str = "all",
    tag_filter: str = "",
    limit: int = 100,
) -> str:
    """
    List todos with optional filtering.

    Args:
        goal_id: filter by parent goal (empty = all todos)
        status_filter: "pending", "in_progress", "completed", "cancelled", or "all" (default)
        tag_filter: filter by tag (empty = no filter)
        limit: maximum number of todos to return
    """
    import json
    valid = {"all", "pending", "in_progress", "completed", "cancelled"}
    if status_filter not in valid:
        return f"ERROR: invalid status_filter. Choose from: {', '.join(valid)}"

    todos = todo_goal.get_todos(
        goal_id=goal_id if goal_id else None,
        status_filter=None if status_filter == "all" else status_filter,
        tag_filter=tag_filter if tag_filter else None,
        limit=limit,
    )

    return json.dumps([t.to_dict() for t in todos], indent=2)


@mcp.tool()
def get_todo(
    todo_id: str,
) -> str:
    """
    Get full details for a specific todo.

    Args:
        todo_id: the todo ID
    """
    import json
    todo = todo_goal.get_todo(todo_id)
    if not todo:
        return f"ERROR: todo not found: {todo_id}"
    return json.dumps(todo.to_dict(), indent=2)


@mcp.tool()
def update_todo(
    todo_id: str,
    title: str = "",
    description: str = "",
    status: str = "",
    priority: int = -1,
    tags: list[str] = [],
    progress: int = -1,
    due_date: str = "",
    goal_id: str = "",
) -> str:
    """
    Update todo fields.

    Args:
        todo_id: the todo ID
        title: new title (empty = no change)
        description: new description (empty = no change)
        status: "pending", "in_progress", "completed", "cancelled" (empty = no change)
        priority: 0=critical, 1=high, 2=medium, 3=low (-1 = no change)
        tags: new tags list (empty = no change)
        progress: 0-100 progress percentage (-1 = no change)
        due_date: new due date as ISO string or timestamp (empty = no change)
        goal_id: move to different goal (empty = no change, "none" = remove from goal)
    """
    import json
    kwargs = {}
    if title:
        kwargs["title"] = title
    if description:
        kwargs["description"] = description
    if status:
        if status not in ("pending", "in_progress", "completed", "cancelled"):
            return f"ERROR: invalid status: {status}"
        kwargs["status"] = status
    if priority >= 0:
        kwargs["priority"] = max(0, min(3, priority))
    if tags:
        kwargs["tags"] = tags
    if progress >= 0:
        kwargs["progress"] = max(0, min(100, progress))
    if due_date:
        try:
            if 'T' in due_date or '-' in due_date:
                from datetime import datetime
                kwargs["due_date"] = datetime.fromisoformat(due_date.replace('Z', '+00:00')).timestamp()
            else:
                kwargs["due_date"] = float(due_date)
        except Exception:
            return f"ERROR: invalid due_date format: {due_date}"
    if goal_id:
        kwargs["goal_id"] = None if goal_id.lower() == "none" else goal_id

    todo = todo_goal.update_todo(todo_id, **kwargs)
    if not todo:
        return f"ERROR: todo not found: {todo_id}"

    _send_to_window({"type": "todo_update", "todo": todo.to_dict()})
    return json.dumps({"todo_id": todo.id, "title": todo.title, "status": todo.status})


@mcp.tool()
def delete_todo(
    todo_id: str,
) -> str:
    """
    Delete a single todo.

    Args:
        todo_id: the todo ID
    """
    success = todo_goal.delete_todo(todo_id)
    if not success:
        return f"ERROR: todo not found: {todo_id}"
    _send_to_window({"type": "delete_todo", "todo_id": todo_id})
    return f"Deleted todo {todo_id}"


@mcp.tool()
def bulk_update_todos(
    todo_ids: list[str],
    status: str = "",
    priority: int = -1,
    tags: list[str] = [],
    progress: int = -1,
) -> str:
    """
    Update multiple todos at once.

    Args:
        todo_ids: list of todo IDs to update
        status: new status for all (empty = no change)
        priority: new priority for all (-1 = no change)
        tags: new tags for all (empty = no change)
        progress: new progress for all (-1 = no change)
    """
    updates = {}
    if status:
        if status not in ("pending", "in_progress", "completed", "cancelled"):
            return f"ERROR: invalid status: {status}"
        updates["status"] = status
    if priority >= 0:
        updates["priority"] = max(0, min(3, priority))
    if tags:
        updates["tags"] = tags
    if progress >= 0:
        updates["progress"] = max(0, min(100, progress))

    if not updates:
        return "ERROR: no updates provided"

    count = todo_goal.bulk_update_todos(todo_ids, updates)
    # Send individual updates for window sync
    for tid in todo_ids:
        todo = todo_goal.get_todo(tid)
        if todo:
            _send_to_window({"type": "todo_update", "todo": todo.to_dict()})

    return f"Updated {count} of {len(todo_ids)} todos"


@mcp.tool()
def show_todo_window(
    goal_id: str = "",
    pinned: bool = True,
    width: int = 1100,
    height: int = 780,
    x: int = -1,
    y: int = -1,
) -> str:
    """
    Show the persistent todo/goal PyQt6 window.

    Args:
        goal_id: optional goal ID to focus on
        pinned: if true, window cannot be closed by user (default true)
        width: window width in pixels
        height: window height in pixels
        x: window X position (-1 = center)
        y: window Y position (-1 = center)
    """
    return _launch_todo_window(goal_id, pinned, width, height, x, y)


@mcp.tool()
def close_todo_window() -> str:
    """
    Close the persistent todo/goal window.
    """
    global _todo_window_proc
    if _todo_window_proc and _todo_window_proc.poll() is None:
        _todo_window_proc.terminate()
        try:
            _todo_window_proc.wait(timeout=3)
        except Exception:
            _todo_window_proc.kill()
        _todo_window_proc = None
        return "Todo window closed"
    return "No todo window running"


@mcp.tool()
def todo_stats() -> str:
    """
    Get overall statistics for todos and goals.
    """
    import json
    stats = todo_goal.get_stats()
    return json.dumps(stats, indent=2)


@mcp.tool()
def search_todos_goals(
    query: str,
    limit: int = 50,
) -> str:
    """
    Search todos and goals by title, description, or tags.

    Args:
        query: search query string
        limit: maximum results per type
    """
    import json
    results = todo_goal.search(query, limit=limit)
    return json.dumps(results, indent=2)


# ---------------------------------------------------------------------------
# File reading
# ---------------------------------------------------------------------------

@mcp.tool()
def read_file(path: str, max_bytes: int = 200_000) -> str:
    """
    Read a text file's contents. Read-only; no permission prompt required.

    Args:
        path: path to the file
        max_bytes: truncate file content to this many bytes if larger
    """
    p = Path(path).expanduser()
    if not p.exists():
        return f"ERROR: file not found: {p}"
    if not p.is_file():
        return f"ERROR: not a file: {p}"
    try:
        data = p.read_bytes()
    except OSError as e:
        return f"ERROR: {e}"
    truncated = len(data) > max_bytes
    data = data[:max_bytes]
    try:
        text = data.decode("utf-8", errors="replace")
    except Exception as e:
        return f"ERROR decoding file: {e}"
    if truncated:
        text += f"\n\n[... truncated, file exceeds {max_bytes} bytes ...]"
    return text


@mcp.tool()
def list_dir(path: str = ".") -> str:
    """
    List files and folders inside a directory (non-recursive). Read-only;
    no permission prompt required.

    Args:
        path: directory to list
    """
    p = Path(path).expanduser()
    if not p.exists():
        return f"ERROR: path not found: {p}"
    if not p.is_dir():
        return f"ERROR: not a directory: {p}"
    entries = []
    try:
        for child in sorted(p.iterdir()):
            kind = "DIR " if child.is_dir() else "FILE"
            size = "" if child.is_dir() else f" ({child.stat().st_size}B)"
            entries.append(f"{kind}  {child.name}{size}")
    except OSError as e:
        return f"ERROR: {e}"
    return "\n".join(entries) if entries else "(empty directory)"


# ---------------------------------------------------------------------------
# Image display (read-only, no permission needed)
# ---------------------------------------------------------------------------

@mcp.tool()
def show_image(path: str) -> str:
    """
    Read an image file and return it as a base64 data URI so the MCP client
    (Claude) can display it inline — like `cat` but for images. Supports
    JPEG, PNG, GIF, WebP, BMP, TIFF, and SVG. Read-only; no permission
    prompt required.

    Args:
        path: path to the image file
    """
    import base64
    import mimetypes

    SUPPORTED = {
        ".jpg":  "image/jpeg",
        ".jpeg": "image/jpeg",
        ".png":  "image/png",
        ".gif":  "image/gif",
        ".webp": "image/webp",
        ".bmp":  "image/bmp",
        ".tiff": "image/tiff",
        ".tif":  "image/tiff",
        ".svg":  "image/svg+xml",
    }

    p = Path(path).expanduser()
    if not p.exists():
        return f"ERROR: file not found: {p}"
    if not p.is_file():
        return f"ERROR: not a file: {p}"

    ext = p.suffix.lower()
    mime = SUPPORTED.get(ext)
    if mime is None:
        guessed, _ = mimetypes.guess_type(str(p))
        mime = guessed if (guessed and guessed.startswith("image/")) else None
    if mime is None:
        return (
            f"ERROR: unrecognised image extension '{ext}'. "
            f"Supported: {', '.join(sorted(SUPPORTED))}"
        )

    try:
        data = p.read_bytes()
    except OSError as e:
        return f"ERROR: {e}"

    b64 = base64.b64encode(data).decode("ascii")
    size_kb = len(data) // 1024
    return (
        f"image: {p.name} | {size_kb} KB | {mime}\n"
        f"data:{mime};base64,{b64}"
    )


# ---------------------------------------------------------------------------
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
    back_input: bool = False,
    timeout: int = 600,
) -> str:
    """
    Show an HTML/SVG/CSS/JS visual in a native desktop window (like the
    permission popups -- no browser tabs or address bar). The call returns
    immediately; the window stays open until the user closes it.

    Supports anything a modern web engine can render: SVG diagrams, charts
    (Chart.js/D3/Plotly via CDN script tags), dashboards, forms, calculators,
    CSS animations, Canvas, WebGL, small single-page apps.

    NOTE: by default this is display-only and returns immediately. Set
    back_input=True when the page contains inputs (forms, buttons, sliders,
    a game, a picker...) and you need the user's input back:

      * the call BLOCKS until the page sends something or the window is closed
      * in your HTML, call  sendToAI(anyJsonValue)  (e.g. from a button's
        onclick) to send data back; the window then closes
      * any plain <form> that you do not handle yourself is captured
        automatically: on submit its fields are sent as {"form": {...}}
      * returns {"status": "submitted", "data": <what the page sent>} or
        {"status": "closed"} if the user closed the window without sending
        or {"status": "timeout"} if nobody responded in time
      * example:  <button onclick="sendToAI({color:'red'})">Red</button>

    For simple question/answer prompts prefer ask_question; use
    show_gui(back_input=True) when you need a custom interface.

    Args:
        html:        complete, self-contained HTML document. Include
                     <!DOCTYPE html>; CSS/JS inline or via CDN tags.
        title:       window title (also used for the temp filename)
        output_path: optional path to also save the HTML permanently
                     (prompts the user for permission)
        width:       initial window width in pixels
        height:      initial window height in pixels
        back_input:  if True, wait for the page to send data back (see above)
        timeout:     max seconds to wait when back_input=True (default 600)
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

    # --- back_input: blocking native window that returns what the page sends ---
    if back_input:
        import json as _bj
        try:
            r = subprocess.run(
                [sys.executable, str(_HERE / "gui_window.py"), tmp_path, title,
                 str(width), str(height), "--back-input"],
                capture_output=True, text=True, timeout=timeout,
            )
        except subprocess.TimeoutExpired:
            return _bj.dumps({"status": "timeout", "message": f"no response within {timeout}s"})
        except OSError as e:
            return f"ERROR: could not launch window: {e}"
        if r.returncode == 3:
            return ("ERROR: back_input needs the native window (PyQt6-WebEngine), which is not "
                    "installed, and a browser tab cannot return data. Install with: "
                    "pip install PyQt6 PyQt6-WebEngine")
        out = r.stdout.strip().splitlines()
        if r.returncode != 0 or not out:
            return f"ERROR: window failed (exit {r.returncode}): {r.stderr.strip()[-500:]}"
        return out[-1]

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
                result += f"\nAlso saved to: {Path(output_path).expanduser()}"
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
            return f"ERROR: {native_note}and browser fallback failed: {e}\nFile written to: {tmp_path}"
    return f"{native_note}opened in the default browser instead: file://{tmp_path}"


# ---------------------------------------------------------------------------
# File writing / creation / editing (permission-gated)
# ---------------------------------------------------------------------------

@mcp.tool()
def create_file(path: str, content: str = "") -> str:
    """
    Create a new file with the given content. Fails if the file already
    exists (use write_file to overwrite, or edit_file to modify). Requires
    user permission via a desktop popup unless the target folder is
    pre-whitelisted.

    Args:
        path: path of the new file to create
        content: text content to write into the file
    """
    p = Path(path).expanduser()
    if p.exists():
        return f"ERROR: file already exists: {p} (use write_file to overwrite or edit_file to modify)"

    allowed, msg = permissions.request_file_permission(f"Create new file: {p.name}", str(p.parent))
    if not allowed:
        return _fmt_denied(msg)

    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")
    except OSError as e:
        return f"ERROR: {e}"
    return f"[permission: {msg}]\nCreated {p} ({len(content)} chars)"


@mcp.tool()
def write_file(path: str, content: str, overwrite: bool = True) -> str:
    """
    Write content to a file, creating it if needed. If overwrite is False
    and the file exists, this fails instead of clobbering it. Requires user
    permission via a desktop popup unless pre-whitelisted.

    Args:
        path: path of the file to write
        content: text content to write
        overwrite: if False, refuse to overwrite an existing file
    """
    p = Path(path).expanduser()
    if p.exists() and not overwrite:
        return f"ERROR: file already exists and overwrite=False: {p}"

    action = f"Overwrite file: {p.name}" if p.exists() else f"Create file: {p.name}"
    allowed, msg = permissions.request_file_permission(action, str(p))
    if not allowed:
        return _fmt_denied(msg)

    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")
    except OSError as e:
        return f"ERROR: {e}"
    return f"[permission: {msg}]\nWrote {len(content)} chars to {p}"


@mcp.tool()
def edit_file(path: str, old_str: str, new_str: str, replace_all: bool = False) -> str:
    """
    Find-and-replace text within an existing file. By default old_str must
    appear exactly once in the file (to avoid ambiguous edits); set
    replace_all=True to replace every occurrence. Requires user permission
    via a desktop popup unless pre-whitelisted.

    Args:
        path: path to the file to edit
        old_str: exact text to find
        new_str: text to replace it with
        replace_all: replace every occurrence instead of requiring exactly one
    """
    p = Path(path).expanduser()
    if not p.exists() or not p.is_file():
        return f"ERROR: file not found: {p}"

    try:
        text = p.read_text(encoding="utf-8")
    except OSError as e:
        return f"ERROR: {e}"

    count = text.count(old_str)
    if count == 0:
        return f"ERROR: old_str not found in {p}"
    if count > 1 and not replace_all:
        return f"ERROR: old_str appears {count} times in {p}; pass replace_all=True or make old_str more specific"

    allowed, msg = permissions.request_file_permission(f"Edit file: {p.name}", str(p))
    if not allowed:
        return _fmt_denied(msg)

    new_text = text.replace(old_str, new_str) if replace_all else text.replace(old_str, new_str, 1)
    try:
        p.write_text(new_text, encoding="utf-8")
    except OSError as e:
        return f"ERROR: {e}"
    replaced = count if replace_all else 1
    return f"[permission: {msg}]\nReplaced {replaced} occurrence(s) in {p}"


@mcp.tool()
def create_folder(path: str) -> str:
    """
    Create a folder (and any missing parent folders). Requires user
    permission via a desktop popup unless pre-whitelisted.

    Args:
        path: path of the folder to create
    """
    p = Path(path).expanduser()
    if p.exists():
        return f"Folder already exists: {p}" if p.is_dir() else f"ERROR: path exists and is a file: {p}"

    allowed, msg = permissions.request_file_permission(f"Create folder: {p}", str(p.parent))
    if not allowed:
        return _fmt_denied(msg)

    try:
        p.mkdir(parents=True, exist_ok=True)
    except OSError as e:
        return f"ERROR: {e}"
    return f"[permission: {msg}]\nCreated folder {p}"


@mcp.tool()
def append_file(path: str, content: str) -> str:
    """
    Append content to the end of an existing file (creates it if missing).
    Requires user permission via a desktop popup unless pre-whitelisted.

    Args:
        path: path of the file to append to
        content: text content to append
    """
    p = Path(path).expanduser()
    if p.exists() and not p.is_file():
        return f"ERROR: not a file: {p}"

    action = f"Append to file: {p.name}" if p.exists() else f"Create file: {p.name}"
    allowed, msg = permissions.request_file_permission(action, str(p))
    if not allowed:
        return _fmt_denied(msg)

    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        with p.open("a", encoding="utf-8") as f:
            f.write(content)
    except OSError as e:
        return f"ERROR: {e}"
    return f"[permission: {msg}]\nAppended {len(content)} chars to {p}"


@mcp.tool()
def delete_file(path: str) -> str:
    """
    Delete a file (not a directory - use delete_folder-style handling via
    run_command for directories, this is file-only for safety). Requires
    user permission via a desktop popup unless pre-whitelisted.

    Args:
        path: path of the file to delete
    """
    p = Path(path).expanduser()
    if not p.exists():
        return f"ERROR: file not found: {p}"
    if not p.is_file():
        return f"ERROR: not a file (refusing to delete directories with this tool): {p}"

    allowed, msg = permissions.request_file_permission(f"Delete file: {p.name}", str(p))
    if not allowed:
        return _fmt_denied(msg)

    try:
        p.unlink()
    except OSError as e:
        return f"ERROR: {e}"
    return f"[permission: {msg}]\nDeleted {p}"


@mcp.tool()
def move_file(source: str, destination: str, overwrite: bool = False) -> str:
    """
    Move or rename a file from source to destination. Fails if destination
    already exists unless overwrite=True. Requires user permission via a
    desktop popup (checked against the destination path) unless
    pre-whitelisted.

    Args:
        source: path of the file to move
        destination: path to move/rename it to
        overwrite: if True, replace an existing file at destination
    """
    src = Path(source).expanduser()
    dst = Path(destination).expanduser()
    if not src.exists():
        return f"ERROR: source file not found: {src}"
    if not src.is_file():
        return f"ERROR: source is not a file: {src}"
    if dst.exists() and not overwrite:
        return f"ERROR: destination already exists and overwrite=False: {dst}"

    allowed, msg = permissions.request_file_permission(f"Move file to: {dst.name}", str(dst))
    if not allowed:
        return _fmt_denied(msg)

    try:
        dst.parent.mkdir(parents=True, exist_ok=True)
        src.replace(dst)
    except OSError as e:
        return f"ERROR: {e}"
    return f"[permission: {msg}]\nMoved {src} -> {dst}"


# ---------------------------------------------------------------------------
# Search (read-only, no permission needed)
# ---------------------------------------------------------------------------

def _iter_files(root: Path, include_hidden: bool):
    for child in root.rglob("*"):
        if child.is_dir():
            continue
        parts = child.relative_to(root).parts
        if not include_hidden and any(part.startswith(".") for part in parts):
            continue
        if any(part in EXCLUDE_DIRS for part in parts):
            continue
        yield child


@mcp.tool()
def search(query: str, path: str = ".", case_sensitive: bool = False, max_results: int = 100) -> str:
    """
    Quick recursive text search for `query` inside files under `path`.
    Skips common noise folders (.git, node_modules, __pycache__, venv, etc.)
    and hidden files/folders. Read-only; no permission prompt required.

    Args:
        query: text to search for
        path: directory to search within (default: current directory)
        case_sensitive: whether the match should be case sensitive
        max_results: cap on number of matching lines returned
    """
    root = Path(path).expanduser()
    if not root.exists() or not root.is_dir():
        return f"ERROR: not a directory: {root}"

    needle = query if case_sensitive else query.lower()
    results = []
    for f in _iter_files(root, include_hidden=False):
        try:
            text = f.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        for i, line in enumerate(text.splitlines(), 1):
            haystack = line if case_sensitive else line.lower()
            if needle in haystack:
                results.append(f"{f}:{i}: {line.strip()}")
                if len(results) >= max_results:
                    return "\n".join(results) + f"\n\n[stopped at {max_results} results, refine your query or use search_deep]"
    return "\n".join(results) if results else "No matches found."


@mcp.tool()
def search_deep(
    query: str,
    root: str = "~",
    match_filenames: bool = True,
    include_hidden: bool = True,
    case_sensitive: bool = False,
    max_results: int = 200,
) -> str:
    """
    Thorough recursive search for `query` across a broader root (defaults to
    the user's home directory). Unlike `search`, this also matches against
    filenames by default and includes hidden files/folders. Use this when a
    quick `search` doesn't find what you're looking for. Read-only; no
    permission prompt required, but can be slow on large trees.

    Args:
        query: text to search for (in file contents and, optionally, names)
        root: root directory to search from (default: home directory)
        match_filenames: also report files whose name contains the query
        include_hidden: include dotfiles and dot-directories
        case_sensitive: whether matching is case sensitive
        max_results: cap on number of results returned
    """
    root_path = Path(root).expanduser()
    if not root_path.exists() or not root_path.is_dir():
        return f"ERROR: not a directory: {root_path}"

    needle = query if case_sensitive else query.lower()
    results = []

    for f in _iter_files(root_path, include_hidden=include_hidden):
        if match_filenames:
            name_cmp = f.name if case_sensitive else f.name.lower()
            if fnmatch.fnmatch(name_cmp, f"*{needle}*"):
                results.append(f"[name match] {f}")
                if len(results) >= max_results:
                    break
        try:
            text = f.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        for i, line in enumerate(text.splitlines(), 1):
            haystack = line if case_sensitive else line.lower()
            if needle in haystack:
                results.append(f"{f}:{i}: {line.strip()}")
                if len(results) >= max_results:
                    break
        if len(results) >= max_results:
            break

    if not results:
        return "No matches found."
    if len(results) >= max_results:
        results.append(f"[stopped at {max_results} results, narrow your query]")
    return "\n".join(results)


# ---------------------------------------------------------------------------
# Web search / web fetch (network, read-only — no filesystem/command
# permission prompt, since these don't touch the local machine's files or
# processes. They do reach out to the network, which is the tradeoff for
# giving the assistant live web access.)
# ---------------------------------------------------------------------------

@mcp.tool()
def web_search(query: str, max_results: int = 5) -> str:
    """
    Search the web for `query` and return a list of results (title, URL,
    snippet). Uses DuckDuckGo's HTML endpoint, so no API key is required.
    Read-only; no permission prompt (network access only, not local
    filesystem or command execution).

    Args:
        query: the search query
        max_results: maximum number of results to return (default 5)
    """
    try:
        resp = requests.post(
            "https://html.duckduckgo.com/html/",
            data={"q": query},
            headers=_HTTP_HEADERS,
            timeout=15,
        )
        resp.raise_for_status()
    except requests.RequestException as e:
        return f"ERROR: web search failed: {e}"

    soup = BeautifulSoup(resp.text, "html.parser")
    results = []
    for result in soup.select(".result"):
        link = result.select_one("a.result__a")
        if not link:
            continue
        title = link.get_text(strip=True)
        href = link.get("href", "")
        snippet_el = result.select_one(".result__snippet")
        snippet = snippet_el.get_text(strip=True) if snippet_el else ""
        results.append(f"{title}\n{href}\n{snippet}")
        if len(results) >= max_results:
            break

    if not results:
        return "No results found."
    return "\n\n".join(results)


@mcp.tool()
def web_fetch(url: str, max_bytes: int = 100_000, extract_text: bool = True) -> str:
    """
    Fetch the contents of a web page at `url`. By default strips HTML down
    to readable text (extract_text=True); set extract_text=False to get the
    raw HTML instead. Read-only; no permission prompt (network access only,
    not local filesystem or command execution). Only http(s) URLs are
    allowed.

    Args:
        url: the URL to fetch (must start with http:// or https://)
        max_bytes: truncate returned content to this many bytes if larger
        extract_text: if True, strip tags/scripts/styles and return visible text
    """
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https"):
        return "ERROR: only http:// and https:// URLs are allowed"

    try:
        resp = requests.get(url, headers=_HTTP_HEADERS, timeout=20)
        resp.raise_for_status()
    except requests.RequestException as e:
        return f"ERROR: fetch failed: {e}"

    content_type = resp.headers.get("Content-Type", "")
    if extract_text and "html" in content_type:
        soup = BeautifulSoup(resp.text, "html.parser")
        for tag in soup(["script", "style", "noscript"]):
            tag.decompose()
        text = "\n".join(
            line.strip() for line in soup.get_text("\n").splitlines() if line.strip()
        )
    else:
        text = resp.text

    truncated = len(text.encode("utf-8", errors="ignore")) > max_bytes
    text = text.encode("utf-8", errors="ignore")[:max_bytes].decode("utf-8", errors="ignore")
    if truncated:
        text += f"\n\n[... truncated, content exceeds {max_bytes} bytes ...]"
    return text




# ---------------------------------------------------------------------------
# KiCad schematic direct-edit tools
# These manipulate the .kicad_sch file directly (no kicad-mcp-pro needed)
# ---------------------------------------------------------------------------

import re as _re

_SCH_DEFAULT = _os.path.expanduser("~/Downloads/Ijr-X1-Core/Ijr-X1-Core.kicad_sch")


def _sch_path(sch_file: str) -> str:
    return sch_file or _SCH_DEFAULT


@mcp.tool()
def sch_delete_symbol(reference: str, sch_file: str = "") -> str:
    """
    Delete a placed symbol from the KiCad schematic by its reference
    designator (e.g. 'D1', 'R1', '#PWR01'). Edits the .kicad_sch file
    directly without needing kicad-mcp-pro.

    Args:
        reference: the reference designator to delete (e.g. 'D1')
        sch_file: path to .kicad_sch (default: Ijr-X1-Core.kicad_sch)
    """
    p = Path(_sch_path(sch_file)).expanduser()
    if not p.exists():
        return f"ERROR: schematic not found: {p}"

    allowed, msg = permissions.request_file_permission(
        f"Delete symbol {reference} from schematic", str(p)
    )
    if not allowed:
        return _fmt_denied(msg)

    text = p.read_text(encoding="utf-8")
    lines = text.split('\n')
    result_lines = []
    i = 0
    removed = 0

    while i < len(lines):
        line = lines[i]
        stripped = line.strip()
        # Detect start of a placed symbol block (not a lib_symbols definition)
        if stripped == '(symbol' or (stripped.startswith('(symbol') and not stripped.startswith('(symbol "')):
            # collect the whole block
            depth = stripped.count('(') - stripped.count(')')
            buffer = [line]
            i += 1
            while i < len(lines) and depth > 0:
                buffer.append(lines[i])
                depth += lines[i].count('(') - lines[i].count(')')
                i += 1
            block = '\n'.join(buffer)
            if f'"Reference" "{reference}"' in block:
                removed += 1  # drop it
            else:
                result_lines.extend(buffer)
        else:
            result_lines.append(line)
            i += 1

    if removed == 0:
        return f"ERROR: symbol '{reference}' not found in schematic"

    p.write_text('\n'.join(result_lines), encoding="utf-8")
    return f"[permission: {msg}]\nDeleted {removed} block(s) with reference '{reference}' from {p.name}"


@mcp.tool()
def sch_delete_wire(uuid: str, sch_file: str = "") -> str:
    """
    Delete a wire from the KiCad schematic by its UUID.

    Args:
        uuid: the UUID of the wire to delete (get UUIDs from the .kicad_sch file)
        sch_file: path to .kicad_sch (default: Ijr-X1-Core.kicad_sch)
    """
    p = Path(_sch_path(sch_file)).expanduser()
    if not p.exists():
        return f"ERROR: schematic not found: {p}"

    allowed, msg = permissions.request_file_permission(
        f"Delete wire {uuid[:8]}... from schematic", str(p)
    )
    if not allowed:
        return _fmt_denied(msg)

    text = p.read_text(encoding="utf-8")
    pattern = _re.compile(
        r'\n\t\(wire\n(?:\t\t[^\n]*\n)*?\t\t\(uuid\s+"' + _re.escape(uuid) + r'"\)\n\t\)',
        _re.MULTILINE
    )
    new_text, count = pattern.subn("", text)

    if count == 0:
        return f"ERROR: wire with UUID '{uuid}' not found in schematic"

    p.write_text(new_text, encoding="utf-8")
    return f"[permission: {msg}]\nDeleted wire '{uuid}' from {p.name}"


@mcp.tool()
def sch_delete_all_symbols(sch_file: str = "") -> str:
    """
    Delete ALL placed symbols and wires from the schematic, leaving a clean
    empty sheet. Does NOT touch the lib_symbols library definitions.
    Use this to wipe test content before starting real design work.

    Args:
        sch_file: path to .kicad_sch (default: Ijr-X1-Core.kicad_sch)
    """
    p = Path(_sch_path(sch_file)).expanduser()
    if not p.exists():
        return f"ERROR: schematic not found: {p}"

    allowed, msg = permissions.request_file_permission(
        "Wipe all symbols and wires from schematic", str(p)
    )
    if not allowed:
        return _fmt_denied(msg)

    text = p.read_text(encoding="utf-8")

    # Remove all placed symbol instances — they start with (symbol\n\t\t(lib_id
    sym_pattern = _re.compile(
        r'\n\t\(symbol\n\t\t\(lib_id[\s\S]*?\n\t\)',
        _re.MULTILINE
    )
    text, sym_count = sym_pattern.subn("", text)

    # Remove all wires
    wire_pattern = _re.compile(
        r'\n\t\(wire\n[\s\S]*?\n\t\)',
        _re.MULTILINE
    )
    text, wire_count = wire_pattern.subn("", text)

    p.write_text(text, encoding="utf-8")
    return (
        f"[permission: {msg}]\n"
        f"Removed {sym_count} symbol(s) and {wire_count} wire(s). "
        f"Schematic is now clean and ready for real design."
    )


# ---------------------------------------------------------------------------
# KiCad MCP Pro bridge
# Spawns kicad-mcp-pro as a persistent stdio subprocess and forwards
# JSON-RPC calls to it, so all KiCad tools are available from this server.
# ---------------------------------------------------------------------------

import json as _json
import os as _os
import subprocess as _subprocess

_KICAD_BIN = _os.path.expanduser("~/.local/bin/kicad-mcp-pro")
_KICAD_DEFAULT_PROJECT = _os.environ.get(
    "KICAD_MCP_PROJECT_DIR",
    _os.path.expanduser("~/Downloads/Ijr-X1-Core")
)


def _kicad_session(tool_name: str, arguments: dict, project_dir: str) -> str:
    """Open a fresh kicad-mcp-pro stdio session, call one tool, return result."""
    import json, subprocess, os

    env = {
        **os.environ,
        "KICAD_MCP_PROJECT_DIR": project_dir,
        "KICAD_MCP_OPERATING_MODE": "write",
        "KICAD_CLI": "/usr/bin/kicad-cli",
        "PATH": "/usr/bin:/usr/local/bin:/home/bismillah/.local/bin:" + os.environ.get("PATH", ""),
    }

    try:
        proc = subprocess.Popen(
            [_KICAD_BIN, "--transport", "stdio",
             "--project-dir", project_dir, "--mode", "write",
             "--profile", "pcb_layout"],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True, env=env
        )
    except FileNotFoundError:
        return f"ERROR: kicad-mcp-pro not found at {_KICAD_BIN}"

    def send(msg):
        try:
            proc.stdin.write(json.dumps(msg) + "\n")
            proc.stdin.flush()
        except BrokenPipeError:
            pass

    def recv():
        line = proc.stdout.readline()
        return json.loads(line.strip()) if line.strip() else None

    try:
        # 1. initialize
        send({"jsonrpc": "2.0", "id": 1, "method": "initialize",
              "params": {"protocolVersion": "2024-11-05", "capabilities": {},
                         "clientInfo": {"name": "commander-bridge", "version": "1.0"}}})
        recv()  # consume init response

        # 2. initialized notification
        send({"jsonrpc": "2.0", "method": "notifications/initialized", "params": {}})

        # 3. actual call
        send({"jsonrpc": "2.0", "id": 2, "method": "tools/call",
              "params": {"name": tool_name, "arguments": arguments}})
        r = recv()
    finally:
        try:
            proc.stdin.close()
        except BrokenPipeError:
            pass
        proc.wait(timeout=10)

    if r is None:
        return "ERROR: no response from kicad-mcp-pro"
    if "error" in r:
        return f"ERROR: {r['error']}"
    contents = r.get("result", {}).get("content", [])
    return "\n".join(c.get("text", "") for c in contents if c.get("type") == "text") or str(r.get("result"))


def _kicad_list_session() -> str:
    """Open a kicad-mcp-pro session and list all available tools."""
    import json, subprocess, os

    env = {
        **os.environ,
        "KICAD_MCP_PROJECT_DIR": _KICAD_DEFAULT_PROJECT,
        "KICAD_CLI": "/usr/bin/kicad-cli",
        "PATH": "/usr/bin:/usr/local/bin:/home/bismillah/.local/bin:" + os.environ.get("PATH", ""),
    }

    try:
        proc = subprocess.Popen(
            [_KICAD_BIN, "--transport", "stdio",
             "--project-dir", _KICAD_DEFAULT_PROJECT, "--mode", "readonly"],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True, env=env
        )
    except FileNotFoundError:
        return f"ERROR: kicad-mcp-pro not found at {_KICAD_BIN}"

    def send(msg):
        proc.stdin.write(json.dumps(msg) + "\n")
        proc.stdin.flush()

    def recv():
        line = proc.stdout.readline()
        return json.loads(line.strip()) if line.strip() else None

    try:
        send({"jsonrpc": "2.0", "id": 1, "method": "initialize",
              "params": {"protocolVersion": "2024-11-05", "capabilities": {},
                         "clientInfo": {"name": "commander-bridge", "version": "1.0"}}})
        recv()
        send({"jsonrpc": "2.0", "method": "notifications/initialized", "params": {}})
        send({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}})
        r = recv()
    finally:
        proc.stdin.close()
        proc.wait(timeout=10)

    if r is None:
        return "ERROR: no response from kicad-mcp-pro"
    tools = r.get("result", {}).get("tools", [])
    return "\n".join(f"- {t['name']}: {t.get('description','')[:90]}" for t in tools)


@mcp.tool()
def kicad_list_tools() -> str:
    """
    List all KiCad MCP Pro tools available via kicad_call().
    Use this first to discover what KiCad operations are supported.
    """
    return _kicad_list_session()


@mcp.tool()
def kicad_call(tool_name: str, arguments: dict = {}, project_dir: str = "") -> str:
    """
    Call any KiCad MCP Pro tool by name. Run kicad_list_tools() first to
    see all available tools and what arguments they accept.

    Args:
        tool_name: KiCad tool name (e.g. 'kicad_get_version', 'sch_get_symbols')
        arguments: dict of arguments for the tool (use {} if none needed)
        project_dir: path to KiCad project folder (default: ~/Downloads/Ijr-X1-Core)
    """
    proj = project_dir or _KICAD_DEFAULT_PROJECT
    return _kicad_session(tool_name, arguments, proj)


# ---------------------------------------------------------------------------
# yt-dlp — download, inspect and extract from online video/audio
# Requires: yt-dlp in PATH (pip install yt-dlp  or  pipx install yt-dlp)
#           ffmpeg in PATH for post-processing / audio extraction
# All download tools are permission-gated; info tools are read-only.
# ---------------------------------------------------------------------------

import shutil as _shutil
import json as _ytjson

_YTDLP_BIN = _shutil.which("yt-dlp") or "yt-dlp"


def _ytdlp(*args: str, timeout: int = 120) -> tuple[int, str, str]:
    """Run yt-dlp with args, return (returncode, stdout, stderr)."""
    cmd = [_YTDLP_BIN, *args]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        return r.returncode, r.stdout, r.stderr
    except FileNotFoundError:
        return -1, "", "ERROR: yt-dlp not found in PATH — install with: pip install yt-dlp"
    except subprocess.TimeoutExpired:
        return -2, "", f"ERROR: yt-dlp timed out after {timeout}s"
    except OSError as e:
        return -3, "", f"ERROR: {e}"


@mcp.tool()
def yt_info(url: str) -> str:
    """
    Fetch metadata for a video/playlist URL without downloading anything.
    Returns title, uploader, duration, view count, like count, description
    (truncated), available formats summary, and subtitles list.
    Read-only; no permission prompt required.

    Args:
        url: video or playlist URL (YouTube, Vimeo, Twitter/X, TikTok, etc.)
    """
    code, out, err = _ytdlp(
        "--dump-json", "--no-playlist", "--no-warnings",
        "--extractor-args", "youtube:skip=dash,hls",
        url, timeout=30,
    )
    if code != 0:
        return err or f"ERROR: yt-dlp exited {code}"

    try:
        d = _ytjson.loads(out.strip().splitlines()[0])
    except Exception as e:
        return f"ERROR: failed to parse yt-dlp JSON: {e}\nRaw:\n{out[:500]}"

    dur = int(d.get("duration") or 0)
    hh, rem = divmod(dur, 3600)
    mm, ss  = divmod(rem, 60)

    # Summarise formats
    fmts = d.get("formats") or []
    vid_fmts = sorted(
        {f"{f.get('height', '?')}p" for f in fmts if f.get("vcodec", "none") != "none"},
        key=lambda s: int(s[:-1]) if s[:-1].isdigit() else 0, reverse=True,
    )
    aud_fmts = sorted(
        {f.get("acodec","?") for f in fmts if f.get("acodec","none") != "none" and f.get("vcodec","none") == "none"},
    )

    subs = list((d.get("subtitles") or {}).keys()) or ["none"]
    auto_subs = list((d.get("automatic_captions") or {}).keys())

    desc = (d.get("description") or "").strip()
    desc_short = (desc[:400] + " …") if len(desc) > 400 else desc

    lines = [
        f"title:       {d.get('title','')}",
        f"uploader:    {d.get('uploader', d.get('channel',''))}",
        f"site:        {d.get('extractor_key', d.get('extractor',''))}",
        f"url:         {d.get('webpage_url', url)}",
        f"duration:    {hh:02d}:{mm:02d}:{ss:02d}  ({dur}s)",
        f"views:       {d.get('view_count','N/A')}",
        f"likes:       {d.get('like_count','N/A')}",
        f"upload_date: {d.get('upload_date','N/A')}",
        f"",
        f"video resolutions: {', '.join(vid_fmts) or 'none'}",
        f"audio codecs:      {', '.join(aud_fmts) or 'none'}",
        f"subtitles:         {', '.join(subs[:20])}",
        f"auto-captions:     {', '.join(auto_subs[:10]) or 'none'}",
        f"",
        f"description:\n{desc_short}",
    ]
    return "\n".join(lines)


@mcp.tool()
def yt_formats(url: str) -> str:
    """
    List every available format for a URL — format ID, extension, resolution,
    codec, filesize, and note. Use format IDs with yt_download's format arg.
    Read-only; no permission prompt required.

    Args:
        url: video URL
    """
    code, out, err = _ytdlp(
        "--list-formats", "--no-playlist", "--no-warnings", url, timeout=30,
    )
    if code != 0:
        return err or f"ERROR: yt-dlp exited {code}"
    return out.strip() or "No format listing returned."


@mcp.tool()
def yt_download(
    url: str,
    output_dir: str = "~/Downloads",
    format: str = "bestvideo[ext=mp4]+bestaudio[ext=m4a]/best[ext=mp4]/best",
    output_template: str = "%(title)s.%(ext)s",
    limit_rate: str = "",
    embed_subs: bool = False,
    embed_thumbnail: bool = False,
    write_info_json: bool = False,
    extra_args: str = "",
) -> str:
    """
    Download a video (or playlist item) from any yt-dlp-supported site.
    Requires user permission via a desktop popup.

    Args:
        url:              video or playlist URL
        output_dir:       directory to save into (default: ~/Downloads)
        format:           yt-dlp format selector string, e.g.:
                            "bestvideo+bestaudio/best"  — best quality (default)
                            "best[height<=720]"         — cap at 720 p
                            "bestaudio/best"            — audio only (pair with ext)
                            "137+140"                   — specific format IDs from yt_formats
        output_template:  yt-dlp -o template (default: "%(title)s.%(ext)s")
        limit_rate:       download speed cap e.g. "2M" = 2 MB/s  (empty = unlimited)
        embed_subs:       embed subtitles into the container (mp4/mkv)
        embed_thumbnail:  embed thumbnail as cover art
        write_info_json:  save a .info.json metadata sidecar file
        extra_args:       raw extra CLI flags appended verbatim, e.g. "--no-playlist"
    """
    out_dir = Path(output_dir).expanduser()
    allowed, msg = permissions.request_file_permission(
        f"yt-dlp download to {out_dir.name}", str(out_dir)
    )
    if not allowed:
        return _fmt_denied(msg)

    out_dir.mkdir(parents=True, exist_ok=True)

    args = [
        "--format", format,
        "--output", str(out_dir / output_template),
        "--no-warnings",
        "--progress",
        "--newline",
    ]
    if limit_rate:
        args += ["--limit-rate", limit_rate]
    if embed_subs:
        args += ["--embed-subs", "--sub-langs", "en.*,en"]
    if embed_thumbnail:
        args.append("--embed-thumbnail")
    if write_info_json:
        args.append("--write-info-json")
    if extra_args:
        args += extra_args.split()

    args.append(url)
    code, out, err = _ytdlp(*args, timeout=3600)

    lines = [f"[permission: {msg}]", f"exit code: {code}"]
    if out:
        lines.append(f"--- stdout ---\n{out.strip()}")
    if err:
        lines.append(f"--- stderr ---\n{err.strip()}")
    return "\n".join(lines)


@mcp.tool()
def yt_download_audio(
    url: str,
    output_dir: str = "~/Downloads",
    audio_format: str = "mp3",
    audio_quality: str = "192K",
    output_template: str = "%(title)s.%(ext)s",
    embed_thumbnail: bool = True,
    extra_args: str = "",
) -> str:
    """
    Download and extract audio from a video URL as mp3/m4a/opus/flac/wav.
    Requires ffmpeg in PATH for conversion. Requires user permission.

    Args:
        url:              video URL
        output_dir:       directory to save into (default: ~/Downloads)
        audio_format:     output format: mp3 | m4a | opus | flac | wav | best
        audio_quality:    bitrate for mp3/m4a/opus (e.g. "192K", "320K", "5" for VBR 0-9)
        output_template:  yt-dlp -o template
        embed_thumbnail:  embed cover art into the audio file
        extra_args:       raw extra CLI flags
    """
    out_dir = Path(output_dir).expanduser()
    allowed, msg = permissions.request_file_permission(
        f"yt-dlp audio download to {out_dir.name}", str(out_dir)
    )
    if not allowed:
        return _fmt_denied(msg)

    out_dir.mkdir(parents=True, exist_ok=True)

    args = [
        "--extract-audio",
        "--audio-format", audio_format,
        "--audio-quality", audio_quality,
        "--output", str(out_dir / output_template),
        "--no-warnings",
        "--newline",
    ]
    if embed_thumbnail:
        args.append("--embed-thumbnail")
    if extra_args:
        args += extra_args.split()
    args.append(url)

    code, out, err = _ytdlp(*args, timeout=3600)
    lines = [f"[permission: {msg}]", f"exit code: {code}"]
    if out:
        lines.append(f"--- stdout ---\n{out.strip()}")
    if err:
        lines.append(f"--- stderr ---\n{err.strip()}")
    return "\n".join(lines)


@mcp.tool()
def yt_download_playlist(
    url: str,
    output_dir: str = "~/Downloads",
    format: str = "bestvideo[ext=mp4]+bestaudio[ext=m4a]/best[ext=mp4]/best",
    output_template: str = "%(playlist_index)s - %(title)s.%(ext)s",
    start_index: int = 1,
    end_index: int = 0,
    limit_rate: str = "",
    archive_file: str = "",
    extra_args: str = "",
) -> str:
    """
    Download a full playlist or channel. Tracks already-downloaded videos
    via an archive file so re-runs only fetch new entries.
    Requires user permission.

    Args:
        url:             playlist or channel URL
        output_dir:      directory to save into
        format:          yt-dlp format selector
        output_template: output filename template (playlist_index is handy)
        start_index:     first playlist item to download (1-based)
        end_index:       last playlist item (0 = download all)
        limit_rate:      speed cap e.g. "5M"
        archive_file:    path to yt-dlp archive file; created if absent
                         (default: <output_dir>/yt-dlp-archive.txt)
        extra_args:      raw extra CLI flags
    """
    out_dir = Path(output_dir).expanduser()
    allowed, msg = permissions.request_file_permission(
        f"yt-dlp playlist download to {out_dir.name}", str(out_dir)
    )
    if not allowed:
        return _fmt_denied(msg)

    out_dir.mkdir(parents=True, exist_ok=True)
    arch = Path(archive_file).expanduser() if archive_file else out_dir / "yt-dlp-archive.txt"

    args = [
        "--yes-playlist",
        "--format", format,
        "--output", str(out_dir / output_template),
        "--download-archive", str(arch),
        "--playlist-start", str(start_index),
        "--no-warnings",
        "--newline",
    ]
    if end_index > 0:
        args += ["--playlist-end", str(end_index)]
    if limit_rate:
        args += ["--limit-rate", limit_rate]
    if extra_args:
        args += extra_args.split()
    args.append(url)

    code, out, err = _ytdlp(*args, timeout=86400)
    lines = [f"[permission: {msg}]", f"archive: {arch}", f"exit code: {code}"]
    if out:
        lines.append(f"--- stdout ---\n{out.strip()}")
    if err:
        lines.append(f"--- stderr ---\n{err.strip()}")
    return "\n".join(lines)


@mcp.tool()
def yt_subtitles(
    url: str,
    output_dir: str = "~/Downloads",
    langs: str = "en",
    sub_format: str = "srt",
    auto_generated: bool = True,
) -> str:
    """
    Download subtitles/captions for a video without downloading the video itself.
    Requires user permission.

    Args:
        url:            video URL
        output_dir:     directory to save subtitle files
        langs:          comma-separated language codes, e.g. "en,es,fr"
                        use "all" for every available language
        sub_format:     subtitle format: srt | vtt | ass | lrc (default srt)
        auto_generated: also try auto-generated captions if manual subs absent
    """
    out_dir = Path(output_dir).expanduser()
    allowed, msg = permissions.request_file_permission(
        f"yt-dlp subtitles to {out_dir.name}", str(out_dir)
    )
    if not allowed:
        return _fmt_denied(msg)

    out_dir.mkdir(parents=True, exist_ok=True)

    args = [
        "--write-subs",
        "--skip-download",
        "--sub-langs", langs,
        "--sub-format", sub_format,
        "--output", str(out_dir / "%(title)s.%(ext)s"),
        "--no-warnings",
        "--no-playlist",
    ]
    if auto_generated:
        args.append("--write-auto-subs")
    args.append(url)

    code, out, err = _ytdlp(*args, timeout=60)
    lines = [f"[permission: {msg}]", f"exit code: {code}"]
    if out:
        lines.append(f"--- stdout ---\n{out.strip()}")
    if err:
        lines.append(f"--- stderr ---\n{err.strip()}")
    return "\n".join(lines)


@mcp.tool()
def yt_thumbnail(url: str, output_dir: str = "~/Downloads") -> str:
    """
    Download the thumbnail image for a video URL.
    Requires user permission.

    Args:
        url:        video URL
        output_dir: directory to save the thumbnail
    """
    out_dir = Path(output_dir).expanduser()
    allowed, msg = permissions.request_file_permission(
        f"yt-dlp thumbnail to {out_dir.name}", str(out_dir)
    )
    if not allowed:
        return _fmt_denied(msg)

    out_dir.mkdir(parents=True, exist_ok=True)
    args = [
        "--write-thumbnail",
        "--skip-download",
        "--no-playlist",
        "--no-warnings",
        "--output", str(out_dir / "%(title)s.%(ext)s"),
        url,
    ]
    code, out, err = _ytdlp(*args, timeout=30)
    lines = [f"[permission: {msg}]", f"exit code: {code}"]
    if out:
        lines.append(out.strip())
    if err:
        lines.append(err.strip())
    return "\n".join(lines)


@mcp.tool()
def yt_search(query: str, max_results: int = 10, site: str = "youtube") -> str:
    """
    Search a site via yt-dlp and return video titles + URLs.
    Read-only; no permission prompt required.

    Args:
        query:       search query string
        max_results: number of results to return (default 10, max 50)
        site:        yt-dlp search prefix — "youtube" (ytsearch), "soundcloud"
                     (scsearch), or "bilibili" (bilisearch)
    """
    max_results = min(max(1, max_results), 50)
    prefix_map = {"youtube": "ytsearch", "soundcloud": "scsearch", "bilibili": "bilisearch"}
    prefix = prefix_map.get(site.lower(), "ytsearch")
    search_url = f"{prefix}{max_results}:{query}"

    code, out, err = _ytdlp(
        "--dump-json", "--flat-playlist", "--no-warnings",
        search_url, timeout=45,
    )
    if code != 0:
        return err or f"ERROR: yt-dlp exited {code}"

    results = []
    for line in out.strip().splitlines():
        try:
            d = _ytjson.loads(line)
        except Exception:
            continue
        dur = int(d.get("duration") or 0)
        mm, ss = divmod(dur, 60)
        results.append(
            f"{len(results)+1:2d}. {d.get('title','?')}  [{mm}:{ss:02d}]\n"
            f"    {d.get('url') or d.get('webpage_url','')}"
        )
    return "\n".join(results) if results else "No results found."


@mcp.tool()
def yt_update() -> str:
    """
    Update yt-dlp to the latest version. Read-only binary update;
    no filesystem permission prompt needed.
    """
    code, out, err = _ytdlp("--update", timeout=60)
    combined = (out + "\n" + err).strip()
    return combined or f"exit code: {code}"


# ---------------------------------------------------------------------------
# Video analysis & processing tools
# Uses FFmpeg (subprocess) for frame extraction, transcoding, and editing.
# OpenCV + perceptual hashing for smart frame deduplication.
# Read-only analysis tools need no permission; write/transcode tools do.
# ---------------------------------------------------------------------------

import base64 as _base64
import hashlib as _hashlib
import tempfile as _tempfile

def _check_deps() -> tuple[bool, bool]:
    """Returns (has_cv2, has_ffmpeg)."""
    try:
        import cv2 as _cv2  # noqa: F401
        has_cv2 = True
    except ImportError:
        has_cv2 = False
    has_ffmpeg = _shutil.which("ffmpeg") is not None
    return has_cv2, has_ffmpeg


def _phash(frame_bgr) -> str:
    """Perceptual hash of a BGR frame using OpenCV (no imagehash dep needed)."""
    import cv2 as _cv2
    import numpy as _np
    small = _cv2.resize(frame_bgr, (32, 32), interpolation=_cv2.INTER_AREA)
    gray  = _cv2.cvtColor(small, _cv2.COLOR_BGR2GRAY).astype(_np.float32)
    mean  = gray.mean()
    bits  = (gray > mean).flatten()
    val   = int("".join("1" if b else "0" for b in bits), 2)
    return f"{val:016x}"


def _hamming(a: str, b: str) -> int:
    return bin(int(a, 16) ^ int(b, 16)).count("1")


def _probe_video(p: Path) -> dict:
    """
    Single ffprobe call returning streams, format, chapters.
    Keys: width, height, duration_sec, fps, codec, pix_fmt, bit_rate_kbps,
          audio_codec, audio_sample_rate, audio_channels, audio_bitrate_kbps,
          file_size_mb, nb_frames, rotation, container, chapters, nb_streams.
    """
    import json as _j

    cmd = [
        "ffprobe", "-v", "error",
        "-show_streams", "-show_format", "-show_chapters",
        "-of", "json", str(p),
    ]
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=15)
    data = _j.loads(r.stdout) if r.stdout.strip() else {}

    streams  = data.get("streams", [])
    fmt      = data.get("format", {})
    chapters = data.get("chapters", [])

    vs  = next((s for s in streams if s.get("codec_type") == "video"), {})
    as_ = next((s for s in streams if s.get("codec_type") == "audio"), {})

    raw_fps = vs.get("r_frame_rate", "0/1")
    try:
        num, den = raw_fps.split("/")
        fps_val = round(int(num) / int(den), 3)
    except Exception:
        fps_val = 0.0

    duration   = float(fmt.get("duration") or 0)
    size_bytes = int(fmt.get("size") or 0)

    # Rotation: prefer side_data_list (modern), fall back to stream tag
    rotation = 0
    for sd in vs.get("side_data_list", []):
        if sd.get("side_data_type") == "Display Matrix":
            try:
                rotation = abs(int(sd.get("rotation", 0)))
            except Exception:
                pass
    if not rotation:
        tags = vs.get("tags", {})
        if isinstance(tags, dict):
            try:
                rotation = abs(int(tags.get("rotate", 0)))
            except Exception:
                pass

    nb_frames = vs.get("nb_frames")
    try:
        nb_frames = int(nb_frames) if nb_frames else None
    except Exception:
        nb_frames = None

    return {
        "width":              int(vs.get("width", 0)),
        "height":             int(vs.get("height", 0)),
        "duration_sec":       duration,
        "fps":                fps_val,
        "codec":              vs.get("codec_name", "unknown"),
        "pix_fmt":            vs.get("pix_fmt", "unknown"),
        "bit_rate_kbps":      round(int(vs.get("bit_rate") or fmt.get("bit_rate") or 0) / 1000, 1),
        "nb_frames":          nb_frames,
        "rotation":           rotation,
        "audio_codec":        as_.get("codec_name", "none"),
        "audio_sample_rate":  as_.get("sample_rate", "N/A"),
        "audio_channels":     as_.get("channels", 0),
        "audio_bitrate_kbps": round(int(as_.get("bit_rate") or 0) / 1000, 1),
        "container":          fmt.get("format_long_name", "unknown"),
        "file_size_mb":       round(size_bytes / 1_048_576, 2),
        "chapters":           chapters,
        "nb_streams":         len(streams),
    }


def _build_frame_pipeline(
    p: Path,
    mode: str,
    fps: float,
    scene_threshold: float,
    thumbnail_batch: int,
    max_width: int,
    max_frames: int,
    start_sec: float,
    end_sec: float,
) -> list[str]:
    """Build the ffmpeg command list for frame extraction."""
    filters = []

    if mode == "scene":
        filters.append(f"thumbnail={thumbnail_batch}")
        filters.append("setpts=N/TB")
    elif mode == "scene_strict":
        # true scene-cut detection — works well for high-action video
        filters.append(f"select='gt(scene,{scene_threshold})'")
        filters.append("setpts=N/TB")
    elif mode == "keyframe":
        filters.append("select='eq(pict_type,I)'")
        filters.append("setpts=N/TB")
    else:  # uniform — accepts any decimal fps e.g. 0.5, 0.1, 0.0005
        # ffmpeg fps filter accepts fractions; express as rational for precision
        # e.g. 0.5 → "1/2", 0.0005 → "1/2000"
        if fps <= 0:
            fps = 1.0
        from fractions import Fraction
        frac = Fraction(fps).limit_denominator(100000)
        filters.append(f"fps={frac.numerator}/{frac.denominator}")

    filters.append(
        f"scale='if(gt(iw,ih),{max_width},-2)':'if(gt(iw,ih),-2,{max_width})'"
    )
    filters.append("format=rgb24")
    vf = ",".join(filters)

    cmd = ["ffmpeg", "-hide_banner", "-loglevel", "error"]
    if start_sec > 0:
        cmd += ["-ss", str(start_sec)]
    if end_sec > 0:
        cmd += ["-to", str(end_sec)]
    cmd += [
        "-i", str(p),
        "-vf", vf,
        "-vsync", "vfr",
        "-frames:v", str(max_frames * 4),   # over-extract; dedup trims
        "-f", "rawvideo",
        "-pix_fmt", "rgb24",
        "pipe:1",
    ]
    return cmd


def _extract_frames(
    raw: bytes,
    src_w: int,
    src_h: int,
    max_width: int,
    max_frames: int,
    jpeg_quality: int,
    dedup_threshold: int,
    blur_threshold: float,
    brightness_min: float,
    brightness_max: float,
) -> tuple[list[bytes], int, int]:
    """
    Split raw RGB24 stream → JPEG bytes, applying dedup + quality filters.
    Returns (kept_jpegs, out_w, out_h).
    """
    import cv2 as _cv2
    import numpy as _np

    # Compute scaled output dimensions
    if src_w >= src_h:
        out_w = max_width
        out_h = int(src_h * max_width / src_w) & ~1
    else:
        out_h = max_width
        out_w = int(src_w * max_width / src_h) & ~1

    frame_size = out_w * out_h * 3
    if frame_size == 0 or len(raw) < frame_size:
        return [], out_w, out_h

    n_raw = len(raw) // frame_size
    kept: list[bytes] = []
    seen_hashes: list[str] = []

    for fi in range(n_raw):
        chunk = raw[fi * frame_size:(fi + 1) * frame_size]
        frame_rgb = _np.frombuffer(chunk, dtype=_np.uint8).reshape((out_h, out_w, 3))
        frame_bgr = _cv2.cvtColor(frame_rgb, _cv2.COLOR_RGB2BGR)

        # Optional: skip blurry frames
        if blur_threshold > 0:
            gray = _cv2.cvtColor(frame_bgr, _cv2.COLOR_BGR2GRAY)
            laplacian_var = _cv2.Laplacian(gray, _cv2.CV_64F).var()
            if laplacian_var < blur_threshold:
                continue

        # Optional: skip too-dark or too-bright frames
        if brightness_min > 0 or brightness_max < 255:
            mean_brightness = frame_bgr.mean()
            if mean_brightness < brightness_min or mean_brightness > brightness_max:
                continue

        # Perceptual dedup
        ph = _phash(frame_bgr)
        if any(_hamming(ph, h) < dedup_threshold for h in seen_hashes):
            continue
        seen_hashes.append(ph)

        ok, buf = _cv2.imencode(
            ".jpg", frame_bgr,
            [_cv2.IMWRITE_JPEG_QUALITY, jpeg_quality,
             _cv2.IMWRITE_JPEG_OPTIMIZE, 1]
        )
        if not ok:
            continue
        kept.append(bytes(buf))
        if len(kept) >= max_frames:
            break

    return kept, out_w, out_h


@mcp.tool()
def details_video(path: str) -> str:
    """
    Return full technical metadata for a video file without extracting any
    frames. Shows display-corrected resolution for rotated video, chapter
    list, stream count, absolute path and byte size.
    Read-only; no permission prompt required.

    Args:
        path: path to the video file
    """
    p = Path(path).expanduser()
    if not p.exists() or not p.is_file():
        return f"ERROR: file not found: {p}"

    _, has_ffmpeg = _check_deps()
    if not has_ffmpeg:
        return "ERROR: ffmpeg/ffprobe binary not found in PATH"

    try:
        m = _probe_video(p)
    except Exception as e:
        return f"ERROR: ffprobe failed: {e}"

    rot = m.get("rotation", 0)
    disp_w, disp_h = (m["height"], m["width"]) if rot in (90, 270) else (m["width"], m["height"])

    dur = m["duration_sec"]
    hh, rem = divmod(int(dur), 3600)
    mm, ss  = divmod(rem, 60)

    chap_lines = []
    for i, ch in enumerate(m.get("chapters", []), 1):
        cs = int(float(ch.get("start_time", 0)))
        ch_hh, cr = divmod(cs, 3600)
        ch_mm, ch_ss = divmod(cr, 60)
        chap_lines.append(f"  {i:2d}. [{ch_hh:02d}:{ch_mm:02d}:{ch_ss:02d}]  {ch.get('tags', {}).get('title', '')}")

    lines = [
        f"file:            {p.name}",
        f"path:            {p}",
        f"size:            {m['file_size_mb']} MB  ({p.stat().st_size:,} bytes)",
        f"container:       {m['container']}",
        f"streams:         {m.get('nb_streams', 'N/A')}",
        f"",
        f"--- Video ---",
        f"storage res:     {m['width']}x{m['height']}"
            + (f"  → display {disp_w}x{disp_h} (rotated {rot}°)" if rot else ""),
        f"duration:        {hh:02d}:{mm:02d}:{ss:02d}  ({dur:.3f}s)",
        f"fps:             {m['fps']}",
        f"total frames:    {m['nb_frames'] if m['nb_frames'] else 'N/A'}",
        f"codec:           {m['codec']}",
        f"pixel format:    {m['pix_fmt']}",
        f"bitrate:         {m['bit_rate_kbps']} kbps",
        f"",
        f"--- Audio ---",
        f"codec:           {m['audio_codec']}",
        f"sample rate:     {m['audio_sample_rate']} Hz",
        f"channels:        {m['audio_channels']}",
        f"bitrate:         {m['audio_bitrate_kbps']} kbps",
    ]
    if chap_lines:
        lines += [f"", f"--- Chapters ({len(chap_lines)}) ---"] + chap_lines
    return "\n".join(lines)


@mcp.tool()
def analyze_video(
    path: str,
    # --- extraction mode ---
    mode: str = "scene",
    fps: float = 1.0,
    scene_threshold: float = 0.30,
    thumbnail_batch: int = 30,
    # --- frame limits ---
    max_frames: int = 8,
    start_sec: float = 0.0,
    end_sec: float = 0.0,
    # --- output size & quality ---
    max_width: int = 512,
    jpeg_quality: int = 60,
    # --- dedup & filtering ---
    dedup_threshold: int = 10,
    blur_threshold: float = 0.0,
    brightness_min: float = 0.0,
    brightness_max: float = 255.0,
    # --- response format ---
    return_mode: str = "both",
    include_metadata: bool = False,
) -> str:
    """
    Extract key frames from a video and return them as base64 JPEG images so
    the MCP client (Claude) can perform vision analysis directly.
    Uses FFmpeg for decoding/resizing and OpenCV for perceptual deduplication.
    Read-only; no permission prompt required.

    Args:
        path:              path to the video file

        mode:              extraction strategy —
                             "scene"       best representative frame per N-frame batch
                                           (thumbnail filter — great for screencasts &
                                            low-motion content, default)
                             "scene_strict" scene-cut detection via pixel difference score;
                                           use scene_threshold to tune sensitivity
                             "uniform"     fixed time interval sampling; supports any
                                           decimal fps e.g. 1.0, 0.5, 0.1, 0.0005
                             "keyframe"    codec I-frames only (fastest seek points)

        fps:               frames per second for uniform mode — accepts any positive
                           decimal, including very slow rates:
                             1.0    = 1 frame every second
                             0.5    = 1 frame every 2 seconds
                             0.1    = 1 frame every 10 seconds
                             0.0005 = 1 frame every ~33 minutes
                           (ignored in scene / scene_strict / keyframe modes)

        scene_threshold:   sensitivity for scene_strict mode — float 0.0–1.0;
                           lower = more sensitive (detects subtle changes),
                           higher = only hard cuts. Default 0.30.

        thumbnail_batch:   frame batch size for scene mode (default 30 = ~1s at 30fps);
                           smaller = finer sampling, larger = coarser.

        max_frames:        hard cap on returned frames (default 8, max 40)

        start_sec:         clip start time in seconds (0 = beginning of file)
        end_sec:           clip end time in seconds (0 = end of file)

        max_width:         resize longest edge to this many pixels (default 512);
                           use 256 for minimal tokens, 768 for higher detail

        jpeg_quality:      JPEG compression quality 1–95 (default 60);
                           lower = smaller base64 payload, higher = more detail

        dedup_threshold:   perceptual hash Hamming distance below which a frame is
                           considered a duplicate and skipped (default 10);
                           0 = keep all frames, 64 = extremely aggressive dedup

        blur_threshold:    Laplacian variance floor — frames below this are considered
                           blurry and skipped (default 0.0 = disabled);
                           try 50–200 to filter motion blur or out-of-focus frames

        brightness_min:    skip frames whose mean pixel brightness is below this
                           (default 0.0 = disabled); range 0–255

        brightness_max:    skip frames whose mean pixel brightness is above this
                           (default 255.0 = disabled); range 0–255;
                           e.g. set 240 to skip blown-out / all-white frames

        return_mode:       "frames" — base64 images only (no header text)
                           "both"   — metadata header + base64 images (default)

        include_metadata:  if True, prepend full video metadata (same output as
                           details_video) before the frames (default False)
    """
    import cv2 as _cv2

    p = Path(path).expanduser()
    if not p.exists() or not p.is_file():
        return f"ERROR: file not found: {p}"

    suffix = p.suffix.lower()
    known_exts = {
        ".mp4", ".mkv", ".avi", ".mov", ".webm",
        ".flv", ".m4v", ".ts", ".wmv", ".3gp", ".ogv",
    }
    if suffix not in known_exts:
        return (
            f"ERROR: unrecognised video extension '{suffix}'. "
            f"Supported: {', '.join(sorted(known_exts))}"
        )

    has_cv2, has_ffmpeg = _check_deps()
    if not has_cv2:
        return "ERROR: opencv-contrib-python is not installed"
    if not has_ffmpeg:
        return "ERROR: ffmpeg binary not found in PATH"

    max_frames = min(max(1, max_frames), 40)
    jpeg_quality = max(1, min(95, jpeg_quality))

    # --- optional metadata header ---
    meta_block = ""
    if include_metadata:
        try:
            m = _probe_video(p)
            dur = m["duration_sec"]
            hh, rem = divmod(int(dur), 3600)
            mm2, ss = divmod(rem, 60)
            meta_block = (
                f"[metadata] {p.name} | "
                f"{m['width']}x{m['height']} | "
                f"{hh:02d}:{mm2:02d}:{ss:02d} | "
                f"{m['fps']} fps | "
                f"{m['codec']} | "
                f"{m['file_size_mb']} MB\n"
            )
        except Exception as e:
            meta_block = f"[metadata error: {e}]\n"

    # --- probe source dimensions ---
    try:
        probe_meta = _probe_video(p)
        src_w, src_h = probe_meta["width"], probe_meta["height"]
    except Exception as e:
        return f"ERROR: ffprobe failed to read dimensions: {e}"

    # --- build and run ffmpeg pipeline ---
    cmd = _build_frame_pipeline(
        p, mode, fps, scene_threshold, thumbnail_batch,
        max_width, max_frames, start_sec, end_sec,
    )
    try:
        result = subprocess.run(cmd, capture_output=True, timeout=180)
    except subprocess.TimeoutExpired:
        return "ERROR: ffmpeg timed out after 180s"
    except OSError as e:
        return f"ERROR: ffmpeg failed to launch: {e}"

    if result.returncode != 0:
        stderr = result.stderr.decode("utf-8", errors="replace")[:600]
        return f"ERROR: ffmpeg exited {result.returncode}: {stderr}"

    raw = result.stdout
    if not raw:
        return (
            "ERROR: ffmpeg produced no output. "
            "Try mode='uniform' with a low fps, or check the file path."
        )

    # --- extract, filter, dedup frames ---
    kept, out_w, out_h = _extract_frames(
        raw, src_w, src_h, max_width, max_frames,
        jpeg_quality, dedup_threshold,
        blur_threshold, brightness_min, brightness_max,
    )

    if not kept:
        return (
            "ERROR: no frames survived filtering. "
            "Try lowering dedup_threshold, blur_threshold, or adjusting brightness limits."
        )

    # --- build response ---
    lines = []
    if meta_block:
        lines.append(meta_block)

    if return_mode == "both":
        total_kb = sum(len(b) for b in kept) // 1024
        lines += [
            f"video: {p.name}",
            f"mode: {mode} | frames: {len(kept)} | "
            f"resolution: {out_w}x{out_h} | "
            f"jpeg_quality: {jpeg_quality} | "
            f"total: {total_kb}KB",
            "",
        ]

    for idx, jpeg_bytes in enumerate(kept, 1):
        b64 = _base64.b64encode(jpeg_bytes).decode("ascii")
        if return_mode == "both":
            lines.append(f"frame_{idx:03d} ({len(jpeg_bytes)//1024}KB):")
        lines.append(f"data:image/jpeg;base64,{b64}")
        lines.append("")

    return "\n".join(lines)


@mcp.tool()
def video_clip(
    path: str,
    start: str,
    end: str,
    output: str = "",
    reencode: bool = False,
    video_codec: str = "libx264",
    audio_codec: str = "aac",
) -> str:
    """
    Cut a clip from a video between start and end timestamps.
    Default is stream-copy (instant, lossless, slight keyframe drift).
    Set reencode=True for a frame-accurate cut. Requires user permission.

    Args:
        path:         source video path
        start:        start timestamp — "HH:MM:SS", "MM:SS", or float seconds
        end:          end timestamp — same formats
        output:       output path (default: <name>_clip_<start>-<end>.<ext>)
        reencode:     frame-accurate re-encode (slower but exact)
        video_codec:  codec when reencode=True e.g. "libx264", "libx265"
        audio_codec:  audio codec when reencode=True e.g. "aac"
    """
    p = Path(path).expanduser()
    if not p.exists() or not p.is_file():
        return f"ERROR: file not found: {p}"

    safe_start = str(start).replace(":", "-")
    safe_end   = str(end).replace(":", "-")
    out = Path(output).expanduser() if output else p.with_name(
        f"{p.stem}_clip_{safe_start}-{safe_end}{p.suffix}"
    )
    allowed, msg = permissions.request_file_permission(f"Write video clip: {out.name}", str(out))
    if not allowed:
        return _fmt_denied(msg)

    out.parent.mkdir(parents=True, exist_ok=True)

    if reencode:
        cmd = [
            "ffmpeg", "-hide_banner", "-y",
            "-ss", str(start), "-to", str(end),
            "-i", str(p),
            "-c:v", video_codec, "-c:a", audio_codec,
            "-avoid_negative_ts", "make_zero",
            str(out),
        ]
    else:
        # pre-input -ss for speed; -to after input is relative to -ss
        cmd = [
            "ffmpeg", "-hide_banner", "-y",
            "-ss", str(start),
            "-i", str(p),
            "-to", str(end),
            "-c", "copy",
            "-avoid_negative_ts", "make_zero",
            str(out),
        ]

    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=3600)
    except subprocess.TimeoutExpired:
        return "ERROR: ffmpeg timed out"
    except OSError as e:
        return f"ERROR: {e}"

    if r.returncode != 0:
        return f"ERROR: ffmpeg exited {r.returncode}\n{r.stderr[-800:]}"

    size_mb = round(out.stat().st_size / 1_048_576, 2)
    return (
        f"[permission: {msg}]\n"
        f"Clipped {start} → {end}  →  {out}  ({size_mb} MB)\n"
        f"mode: {'re-encode' if reencode else 'stream-copy'}"
    )


@mcp.tool()
def video_transcode(
    path: str,
    output: str = "",
    video_codec: str = "libx264",
    audio_codec: str = "aac",
    crf: int = 23,
    preset: str = "medium",
    resolution: str = "",
    fps: float = 0.0,
    audio_bitrate: str = "192k",
    extra_args: str = "",
) -> str:
    """
    Re-encode a video with full control over codec, quality, resolution, FPS.
    Requires user permission.

    Args:
        path:          source video path
        output:        output path (default: <name>_transcoded.<ext>)
        video_codec:   libx264 | libx265 | libvpx-vp9 | libaom-av1 | copy
        audio_codec:   aac | libopus | libmp3lame | copy
        crf:           quality — 0=lossless, 51=worst; 18–28 typical x264/x265
        preset:        speed/compression tradeoff:
                       ultrafast | superfast | veryfast | faster | fast |
                       medium | slow | slower | veryslow
        resolution:    e.g. "1280x720" or "scale=1280:-2" (empty = keep original)
        fps:           output frame rate (0 = keep original)
        audio_bitrate: e.g. "128k", "192k", "320k"
        extra_args:    raw extra ffmpeg flags appended verbatim
    """
    p = Path(path).expanduser()
    if not p.exists() or not p.is_file():
        return f"ERROR: file not found: {p}"

    out = Path(output).expanduser() if output else p.with_name(f"{p.stem}_transcoded{p.suffix}")
    allowed, msg = permissions.request_file_permission(f"Transcode video: {out.name}", str(out))
    if not allowed:
        return _fmt_denied(msg)

    out.parent.mkdir(parents=True, exist_ok=True)

    vf_parts = []
    if resolution:
        vf_parts.append(
            resolution if "scale=" in resolution
            else f"scale={resolution.replace('x', ':')}"
        )
    if fps > 0:
        vf_parts.append(f"fps={fps}")
    vf = ",".join(vf_parts)

    cmd = ["ffmpeg", "-hide_banner", "-y", "-i", str(p)]
    if video_codec != "copy":
        cmd += ["-c:v", video_codec, "-crf", str(crf), "-preset", preset]
    else:
        cmd += ["-c:v", "copy"]
    if audio_codec != "copy":
        cmd += ["-c:a", audio_codec, "-b:a", audio_bitrate]
    else:
        cmd += ["-c:a", "copy"]
    if vf:
        cmd += ["-vf", vf]
    if extra_args:
        cmd += extra_args.split()
    cmd.append(str(out))

    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=86400)
    except subprocess.TimeoutExpired:
        return "ERROR: ffmpeg timed out"
    except OSError as e:
        return f"ERROR: {e}"

    if r.returncode != 0:
        return f"ERROR: ffmpeg exited {r.returncode}\n{r.stderr[-800:]}"

    size_mb = round(out.stat().st_size / 1_048_576, 2)
    return (
        f"[permission: {msg}]\nTranscoded → {out}  ({size_mb} MB)\n"
        f"codec: {video_codec}  crf: {crf}  preset: {preset}"
        + (f"  res: {resolution}" if resolution else "")
        + (f"  fps: {fps}" if fps > 0 else "")
    )


@mcp.tool()
def video_extract_audio(
    path: str,
    output: str = "",
    format: str = "mp3",
    bitrate: str = "192k",
    start: str = "",
    end: str = "",
) -> str:
    """
    Extract the audio track from a video file. Requires user permission.

    Args:
        path:    source video path
        output:  output path (default: <name>.<format>)
        format:  mp3 | aac | m4a | opus | flac | wav | copy
                 "copy" remuxes without re-encoding (fastest)
        bitrate: audio bitrate for lossy formats e.g. "192k", "320k"
        start:   optional start timestamp e.g. "00:01:30"
        end:     optional end timestamp
    """
    p = Path(path).expanduser()
    if not p.exists() or not p.is_file():
        return f"ERROR: file not found: {p}"

    ext = "m4a" if format in ("aac", "copy") else format
    out = Path(output).expanduser() if output else p.with_suffix(f".{ext}")
    allowed, msg = permissions.request_file_permission(f"Extract audio: {out.name}", str(out))
    if not allowed:
        return _fmt_denied(msg)

    out.parent.mkdir(parents=True, exist_ok=True)

    codec_map = {
        "mp3": "libmp3lame", "aac": "aac", "m4a": "aac",
        "opus": "libopus", "flac": "flac", "wav": "pcm_s16le",
    }

    cmd = ["ffmpeg", "-hide_banner", "-y"]
    if start:
        cmd += ["-ss", start]
    if end:
        cmd += ["-to", end]
    cmd += ["-i", str(p), "-vn"]
    if format == "copy":
        cmd += ["-c:a", "copy"]
    else:
        cmd += ["-c:a", codec_map.get(format, format), "-b:a", bitrate]
    cmd.append(str(out))

    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=3600)
    except subprocess.TimeoutExpired:
        return "ERROR: ffmpeg timed out"
    except OSError as e:
        return f"ERROR: {e}"

    if r.returncode != 0:
        return f"ERROR: ffmpeg exited {r.returncode}\n{r.stderr[-800:]}"

    size_mb = round(out.stat().st_size / 1_048_576, 2)
    return f"[permission: {msg}]\nExtracted audio → {out}  ({size_mb} MB)"


@mcp.tool()
def video_concat(
    paths: list,
    output: str,
    reencode: bool = False,
    video_codec: str = "libx264",
    audio_codec: str = "aac",
    crf: int = 23,
) -> str:
    """
    Concatenate multiple video files into one in the order given.
    Stream-copy (default) is instant; reencode=True uses filter_complex to
    handle files with differing codecs, resolution, or frame rate.
    Requires user permission.

    Args:
        paths:       list of input video paths in order
        output:      output file path
        reencode:    re-encode to unify streams (slower, safer for mixed inputs)
        video_codec: codec when reencode=True (default libx264)
        audio_codec: audio codec when reencode=True (default aac)
        crf:         quality when reencode=True
    """
    resolved = []
    for raw in paths:
        pp = Path(raw).expanduser()
        if not pp.exists() or not pp.is_file():
            return f"ERROR: file not found: {pp}"
        resolved.append(pp)

    if len(resolved) < 2:
        return "ERROR: need at least two input files to concatenate"

    out = Path(output).expanduser()
    allowed, msg = permissions.request_file_permission(f"Write concat video: {out.name}", str(out))
    if not allowed:
        return _fmt_denied(msg)

    out.parent.mkdir(parents=True, exist_ok=True)

    import tempfile as _tf
    with _tf.NamedTemporaryFile(mode="w", suffix=".txt", delete=False) as flist:
        for pp in resolved:
            flist.write(f"file '{pp}'\n")
        flist_path = flist.name

    try:
        if reencode:
            inputs = []
            for pp in resolved:
                inputs += ["-i", str(pp)]
            n = len(resolved)
            fc = "".join(f"[{i}:v][{i}:a]" for i in range(n)) + f"concat=n={n}:v=1:a=1[v][a]"
            cmd = [
                "ffmpeg", "-hide_banner", "-y",
                *inputs,
                "-filter_complex", fc,
                "-map", "[v]", "-map", "[a]",
                "-c:v", video_codec, "-crf", str(crf),
                "-c:a", audio_codec,
                str(out),
            ]
        else:
            cmd = [
                "ffmpeg", "-hide_banner", "-y",
                "-f", "concat", "-safe", "0",
                "-i", flist_path,
                "-c", "copy",
                str(out),
            ]

        r = subprocess.run(cmd, capture_output=True, text=True, timeout=86400)
    except subprocess.TimeoutExpired:
        return "ERROR: ffmpeg timed out"
    except OSError as e:
        return f"ERROR: {e}"
    finally:
        Path(flist_path).unlink(missing_ok=True)

    if r.returncode != 0:
        return f"ERROR: ffmpeg exited {r.returncode}\n{r.stderr[-800:]}"

    size_mb = round(out.stat().st_size / 1_048_576, 2)
    return (
        f"[permission: {msg}]\n"
        f"Concatenated {len(resolved)} files → {out}  ({size_mb} MB)\n"
        f"mode: {'re-encode' if reencode else 'stream-copy'}"
    )


@mcp.tool()
def video_thumbnail(
    path: str,
    output: str = "",
    timestamp: str = "",
    count: int = 1,
    width: int = 640,
    quality: int = 85,
) -> str:
    """
    Extract thumbnail(s) from a video. When count > 1, thumbnails are spread
    evenly across the duration. Each is saved to disk AND returned inline as
    a base64 data URI so Claude can display them directly.
    Requires user permission.

    Args:
        path:      source video path
        output:    output path for count=1 (default: <name>_thumb.jpg)
                   for count>1 used as stem: <stem>_001.jpg, _002.jpg …
        timestamp: seek to this time for a single thumb e.g. "00:01:30"
        count:     number of thumbnails to extract (1–20)
        width:     resize to this pixel width (height auto-scaled)
        quality:   JPEG quality 1–95 (default 85)
    """
    import base64 as _b64

    p = Path(path).expanduser()
    if not p.exists() or not p.is_file():
        return f"ERROR: file not found: {p}"

    _, has_ffmpeg = _check_deps()
    if not has_ffmpeg:
        return "ERROR: ffmpeg not found in PATH"

    count = min(max(1, count), 20)
    out_base = Path(output).expanduser() if output else p.with_name(f"{p.stem}_thumb")

    if count > 1:
        try:
            m = _probe_video(p)
            dur = m["duration_sec"]
        except Exception as e:
            return f"ERROR: could not probe video: {e}"
        timestamps = [dur * (i + 1) / (count + 1) for i in range(count)]
    else:
        timestamps = [None]

    results = []
    for idx, ts in enumerate(timestamps, 1):
        out_img = (
            out_base.parent / f"{out_base.stem}_{idx:03d}.jpg"
            if count > 1
            else (out_base.with_suffix(".jpg") if not output else Path(output).expanduser())
        )

        allowed, msg = permissions.request_file_permission(
            f"Write thumbnail: {out_img.name}", str(out_img)
        )
        if not allowed:
            results.append(_fmt_denied(msg))
            continue

        out_img.parent.mkdir(parents=True, exist_ok=True)

        cmd = ["ffmpeg", "-hide_banner", "-y"]
        if ts is not None:
            cmd += ["-ss", str(ts)]
        elif timestamp:
            cmd += ["-ss", timestamp]
        cmd += [
            "-i", str(p),
            "-vframes", "1",
            "-vf", f"scale={width}:-2",
            "-q:v", str(max(2, int(31 * (1 - quality / 95)))),
            str(out_img),
        ]

        try:
            r = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
        except OSError as e:
            results.append(f"thumb {idx}: ERROR {e}")
            continue

        if r.returncode != 0:
            results.append(f"thumb {idx}: ERROR ffmpeg {r.returncode}\n{r.stderr[-300:]}")
            continue

        size_kb = out_img.stat().st_size // 1024
        b64 = _b64.b64encode(out_img.read_bytes()).decode("ascii")
        ts_label = f"{ts:.1f}s" if ts is not None else (timestamp or "auto")
        results.append(
            f"[{msg}] thumb {idx}/{count}  ts={ts_label}  {out_img.name}  ({size_kb} KB)\n"
            f"data:image/jpeg;base64,{b64}"
        )

    return "\n\n".join(results)


@mcp.tool()
def video_mute(path: str, output: str = "") -> str:
    """
    Remove the audio track from a video (stream-copy, instant, no re-encode).
    Requires user permission.

    Args:
        path:   source video path
        output: output path (default: <name>_muted.<ext>)
    """
    p = Path(path).expanduser()
    if not p.exists() or not p.is_file():
        return f"ERROR: file not found: {p}"

    out = Path(output).expanduser() if output else p.with_name(f"{p.stem}_muted{p.suffix}")
    allowed, msg = permissions.request_file_permission(f"Write muted video: {out.name}", str(out))
    if not allowed:
        return _fmt_denied(msg)

    out.parent.mkdir(parents=True, exist_ok=True)
    r = subprocess.run(
        ["ffmpeg", "-hide_banner", "-y", "-i", str(p), "-c:v", "copy", "-an", str(out)],
        capture_output=True, text=True, timeout=3600,
    )
    if r.returncode != 0:
        return f"ERROR: ffmpeg exited {r.returncode}\n{r.stderr[-600:]}"

    size_mb = round(out.stat().st_size / 1_048_576, 2)
    return f"[permission: {msg}]\nMuted → {out}  ({size_mb} MB)"


@mcp.tool()
def video_speed(
    path: str,
    speed: float,
    output: str = "",
    keep_pitch: bool = True,
) -> str:
    """
    Change video playback speed. Automatically chains atempo filters for
    values outside ffmpeg's 0.5–2.0 single-filter range.
    Requires user permission.

    Args:
        path:        source video path
        speed:       multiplier — 0.25 to 4.0
                     e.g. 2.0 = double speed, 0.5 = half speed
        output:      output path (default: <name>_<speed>x.<ext>)
        keep_pitch:  preserve audio pitch while changing speed (default True)
    """
    p = Path(path).expanduser()
    if not p.exists() or not p.is_file():
        return f"ERROR: file not found: {p}"

    speed = max(0.25, min(4.0, speed))
    label = f"{speed:.2f}x".replace(".", "p")
    out = Path(output).expanduser() if output else p.with_name(f"{p.stem}_{label}{p.suffix}")
    allowed, msg = permissions.request_file_permission(f"Write speed video: {out.name}", str(out))
    if not allowed:
        return _fmt_denied(msg)

    out.parent.mkdir(parents=True, exist_ok=True)

    def _atempo_chain(s: float) -> str:
        filters = []
        tmp = s
        while tmp > 2.0:
            filters.append("atempo=2.0")
            tmp /= 2.0
        while tmp < 0.5:
            filters.append("atempo=0.5")
            tmp /= 0.5
        filters.append(f"atempo={tmp:.6f}")
        return ",".join(filters)

    vf = f"setpts={1/speed:.6f}*PTS"
    af = _atempo_chain(speed) if keep_pitch else f"atempo={min(2.0, max(0.5, speed))}"

    cmd = [
        "ffmpeg", "-hide_banner", "-y",
        "-i", str(p),
        "-filter:v", vf,
        "-filter:a", af,
        "-c:v", "libx264", "-crf", "22", "-preset", "fast",
        "-c:a", "aac", "-b:a", "192k",
        str(out),
    ]

    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=86400)
    except subprocess.TimeoutExpired:
        return "ERROR: ffmpeg timed out"
    except OSError as e:
        return f"ERROR: {e}"

    if r.returncode != 0:
        return f"ERROR: ffmpeg exited {r.returncode}\n{r.stderr[-800:]}"

    size_mb = round(out.stat().st_size / 1_048_576, 2)
    return f"[permission: {msg}]\nSpeed {speed}x → {out}  ({size_mb} MB)"


@mcp.tool()
def video_convert(path: str, output: str, extra_args: str = "") -> str:
    """
    Convert a video to any container/codec ffmpeg supports.
    The output file extension drives the conversion — ffmpeg infers codecs.
    Requires user permission.

    Args:
        path:       source video path
        output:     output path — extension decides format
                    e.g. "out.mp4", "out.mkv", "out.webm", "out.gif"
        extra_args: raw extra ffmpeg flags e.g. "-c:v libvpx-vp9 -b:v 0 -crf 30"
    """
    p = Path(path).expanduser()
    if not p.exists() or not p.is_file():
        return f"ERROR: file not found: {p}"

    out = Path(output).expanduser()
    allowed, msg = permissions.request_file_permission(f"Convert video: {out.name}", str(out))
    if not allowed:
        return _fmt_denied(msg)

    out.parent.mkdir(parents=True, exist_ok=True)
    cmd = ["ffmpeg", "-hide_banner", "-y", "-i", str(p)]
    if extra_args:
        cmd += extra_args.split()
    cmd.append(str(out))

    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=86400)
    except subprocess.TimeoutExpired:
        return "ERROR: ffmpeg timed out"
    except OSError as e:
        return f"ERROR: {e}"

    if r.returncode != 0:
        return f"ERROR: ffmpeg exited {r.returncode}\n{r.stderr[-800:]}"

    size_mb = round(out.stat().st_size / 1_048_576, 2)
    return f"[permission: {msg}]\nConverted → {out}  ({size_mb} MB)"


# ---------------------------------------------------------------------------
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
    r = None
    # Modern HTML/CSS window first (exit 3 = PyQt6-WebEngine missing), then tkinter.
    for script in ("quiz_qt.py", "quiz_window.py"):
        try:
            r = subprocess.run(
                [sys.executable, str(_HERE / script)],
                input=payload, capture_output=True, text=True, timeout=timeout,
            )
        except subprocess.TimeoutExpired:
            return json.dumps({"status": "timeout", "message": f"user did not respond within {timeout}s"})
        except OSError as e:
            return f"ERROR: could not launch question window: {e}"
        if r.returncode != 3:
            break

    if r.returncode != 0 or not r.stdout.strip():
        return f"ERROR: question window failed (exit {r.returncode}): {r.stderr.strip()[-600:]}"
    return r.stdout.strip()


# ---------------------------------------------------------------------------
# Agents -- SubQ Savant (text) + SubQ Snap (decisions) powered sub-agents that
# can use every Commander tool, message each other, report to the lead, etc.
# ---------------------------------------------------------------------------

import agents as agent_registry

_tools_cache_for_agents: list | None = None


def _commander_tool_list() -> list:
    """Return [{'name','description'}] for every registered tool (cached)."""
    global _tools_cache_for_agents
    if _tools_cache_for_agents is None:
        try:
            tools = asyncio.run(mcp.list_tools())
            _tools_cache_for_agents = [
                {"name": t.name, "description": t.description or ""} for t in tools
            ]
        except Exception:
            return []
    return _tools_cache_for_agents


def _execute_commander_tool(name: str, args: dict) -> str:
    """Execute a Commander tool synchronously (called from agent threads)."""
    result = asyncio.run(mcp.call_tool(name, args))
    content = result[0] if isinstance(result, tuple) else result
    texts = []
    for item in content or []:
        texts.append(getattr(item, "text", str(item)))
    return "\n".join(texts)


agent_registry.set_tool_executor(_execute_commander_tool)
agent_registry.set_tools_describer(_commander_tool_list)
background_tasks.register_python_function("agent_turn", agent_registry.run_agent_turn_task)


@mcp.tool()
def create_agent(
    name: str,
    instructions: str = "",
    role: str = "worker",
    is_lead: bool = False,
    parent_id: str = "",
    model: str = "",
) -> str:
    """
    Create a new agent. The first agent created becomes the lead agent
    unless is_lead is True on another one.

    Agents run turns powered by SubQ models: they can call any Commander tool,
    message other agents, and report back to the lead.

    Args:
        name: unique agent name
        instructions: system prompt / role description for the agent
        role: free-form role label (default "worker")
        is_lead: make this agent the lead agent
        parent_id: optional id of the agent that spawned it
        model: optional text model id override (default subq-savant-1.4)
    """
    try:
        agent = agent_registry.create_agent(
            name=name, instructions=instructions, role=role,
            is_lead=is_lead, parent_id=parent_id or None, model=model,
        )
    except ValueError as e:
        return f"ERROR: {e}"
    return json.dumps(agent.to_dict(include_messages=False), indent=2)


@mcp.tool()
def list_agents() -> str:
    """
    List all agents with their status, role, message counts and last reply.
    """
    agents = agent_registry.list_agents()
    if not agents:
        return "No agents yet. Use create_agent to add one."
    lines = [f"{len(agents)} agent(s):"]
    for a in agents:
        unread = sum(1 for m in a.inbox if not m.get("read"))
        lines.append(
            f"  {a.id} | {a.name} | role={a.role} | status={a.status} | "
            f"lead={'yes' if a.is_lead else 'no'} | turns={a.turns} | "
            f"inbox={len(a.inbox)} (unread {unread})"
        )
    return "\n".join(lines)


@mcp.tool()
def list_agents_filtered(
    status: str = "",
    role: str = "",
    name_contains: str = "",
    is_lead: bool | None = None,
    parent_id: str = "",
    limit: int = 100,
) -> str:
    """
    List agents matching filters (all filters optional).

    Args:
        status: e.g. "idle", "working", "waiting", "error", "stopped"
        role: role label to match
        name_contains: case-insensitive substring of the agent name
        is_lead: only lead agents (true) or non-lead agents (false)
        parent_id: only agents spawned by this agent id
        limit: maximum number to return
    """
    agents = agent_registry.list_agents(
        status=status or None,
        role=role or None,
        name_contains=name_contains or None,
        is_lead=is_lead,
        parent_id=parent_id or None,
        limit=limit,
    )
    if not agents:
        return "No agents matched the filters."
    lines = [f"{len(agents)} agent(s) matched:"]
    for a in agents:
        lines.append(
            f"  {a.id} | {a.name} | role={a.role} | status={a.status} | "
            f"lead={'yes' if a.is_lead else 'no'} | turns={a.turns}"
        )
    return "\n".join(lines)


@mcp.tool()
def get_agent(agent_id: str, include_messages: bool = False) -> str:
    """
    Get one agent's details.

    Args:
        agent_id: agent id or name
        include_messages: include inbox and history
    """
    agent = agent_registry.get_agent(agent_id)
    if not agent:
        return f"ERROR: agent not found: {agent_id}"
    return json.dumps(agent.to_dict(include_messages=include_messages), indent=2)


@mcp.tool()
async def send_agent_message(
    agent_id: str,
    message: str,
    wait: bool = False,
    timeout: int = 120,
) -> str:
    """
    Send a message to an agent. The agent processes it in its own runtime and
    can use Commander tools to act on it.

    Args:
        agent_id: agent id or name
        message: message content
        wait: if True, block until the agent finishes its turn and return its reply
        timeout: max seconds to wait when wait=True
    """
    existing = agent_registry.get_agent(agent_id)
    turns_before = existing.turns if existing else 0
    try:
        agent = agent_registry.send_message(agent_id, message, sender="user", sender_id="user")
    except ValueError as e:
        return f"ERROR: {e}"

    if not wait:
        return json.dumps({"agent_id": agent.id, "name": agent.name, "status": "message queued"})

    def _wait():
        deadline = time.time() + timeout
        while time.time() < deadline:
            if agent.turns > turns_before and not agent._busy:
                return agent
            time.sleep(0.25)
        return None

    finished = await asyncio.to_thread(_wait)
    if finished is None:
        return f"ERROR: agent {agent.name} did not finish within {timeout}s"
    if finished.status == "error":
        return f"ERROR: agent {agent.name} failed: {finished.last_error}"
    return finished.last_reply


@mcp.tool()
async def send_message_to_lead(
    message: str,
    wait: bool = False,
    timeout: int = 120,
) -> str:
    """
    Send a message to the lead agent (creates a default "Lead" agent if none exists).

    Args:
        message: message content
        wait: if True, block until the lead finishes its turn and return its reply
        timeout: max seconds to wait when wait=True
    """
    lead = agent_registry.get_lead_agent()
    return await send_agent_message(lead.id, message, wait=wait, timeout=timeout)


@mcp.tool()
def get_agent_messages(agent_id: str, unread_only: bool = False, limit: int = 50) -> str:
    """
    Read an agent's inbox messages.

    Args:
        agent_id: agent id or name
        unread_only: only return unread messages
        limit: maximum messages to return (most recent)
    """
    try:
        msgs = agent_registry.get_messages(agent_id, unread_only=unread_only, limit=limit)
    except ValueError as e:
        return f"ERROR: {e}"
    if not msgs:
        return "No messages."
    return json.dumps(msgs, indent=2)


@mcp.tool()
def remove_agent(agent_id: str, force: bool = False) -> str:
    """
    Remove an agent (stops its runtime and deletes it from the registry).

    Args:
        agent_id: agent id or name
        force: remove even if the agent is currently working
    """
    try:
        ok = agent_registry.remove_agent(agent_id, force=force)
    except ValueError as e:
        return f"ERROR: {e}"
    return f"Removed agent {agent_id}" if ok else f"ERROR: agent not found: {agent_id}"


@mcp.tool()
def stop_agent(agent_id: str) -> str:
    """
    Stop an agent's runtime without deleting it.

    Args:
        agent_id: agent id or name
    """
    try:
        agent = agent_registry.stop_agent(agent_id)
    except ValueError as e:
        return f"ERROR: {e}"
    return f"Stopped agent {agent.name} ({agent.id})"


@mcp.tool()
def set_lead_agent(agent_id: str) -> str:
    """
    Make an agent the lead agent.

    Args:
        agent_id: agent id or name
    """
    try:
        agent = agent_registry.set_lead_agent(agent_id)
    except ValueError as e:
        return f"ERROR: {e}"
    return f"Lead agent is now {agent.name} ({agent.id})"


@mcp.tool()
def agent_broadcast(message: str) -> str:
    """
    Send the same message to every agent.

    Args:
        message: message content
    """
    count = agent_registry.broadcast(message)
    return f"Broadcast to {count} agent(s)"


@mcp.tool()
def agent_stats() -> str:
    """
    Get agent system statistics (counts by status, total turns, unread messages).
    """
    return json.dumps(agent_registry.get_stats(), indent=2)


@mcp.tool()
async def run_agent_turn(agent_id: str, async_mode: bool = True, timeout: int = 300) -> str:
    """
    Force an agent to process its unread messages as a background task.

    Args:
        agent_id: agent id or name
        async_mode: if True, return a background task id; if False, wait for the result
        timeout: max seconds to wait when async_mode=False
    """
    agent = agent_registry.get_agent(agent_id)
    if not agent:
        return f"ERROR: agent not found: {agent_id}"

    task = background_tasks.create_task(
        task_type="python",
        command="agent_turn",
        args={"agent_id": agent.id},
        timeout=timeout,
    )

    if async_mode:
        return json.dumps({"task_id": task.task_id, "agent_id": agent.id, "status": task.status})

    finished = await asyncio.to_thread(background_tasks.wait_for_task, task.task_id, timeout)
    if not finished:
        return f"ERROR: agent turn did not finish within {timeout}s"
    if finished.status != "completed":
        return f"ERROR: {finished.error or finished.stderr}"
    return finished.stdout


if __name__ == "__main__":
    mcp.run()
