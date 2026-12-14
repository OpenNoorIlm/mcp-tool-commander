# MCP Tool Commander

An MCP (Model Context Protocol) server that gives an AI assistant (Claude, LM Studio, opencode, …) a large, practical toolkit for working on a Linux desktop: shell commands, file management, text search, web access, media processing, background jobs, todos/goals, NVIDIA cloud AI models, and an interactive 3D viewer.

Everything that touches the machine is **gated by real desktop permission popups** (zenity), so nothing happens without the user clicking *allow*.

- Entry point: `server.py` (FastMCP, server name `fs-shell-mcp`)
- 77 MCP tools
- Works over **stdio** (for MCP clients) or **HTTP** (for remote use via `ngroky.py` + ngrok)

---

## Table of contents

1. [Feature overview](#feature-overview)
2. [Quick start](#quick-start)
3. [Requirements](#requirements)
4. [Configuration](#configuration)
5. [Running the server](#running-the-server)
6. [Tool reference](#tool-reference)
7. [Background tasks](#background-tasks)
8. [NVIDIA AI tools](#nvidia-ai-tools)
9. [3D model viewer](#3d-model-viewer)
10. [Todo / goal system](#todo--goal-system)
11. [Permission system & security](#permission-system--security)
12. [Architecture & file layout](#architecture--file-layout)
13. [Data & output locations](#data--output-locations)
14. [Troubleshooting](#troubleshooting)
15. [License](#license)

---

## Feature overview

| Area | Highlights |
|---|---|
| **Shell & files** | Run commands, read/write/edit/append/delete/move files, create folders |
| **Search** | Fast recursive text search, deep search across a broader root |
| **Web** | Web search (DuckDuckGo, no key) and page fetch |
| **Background jobs** | Async shell / Python / subprocess / NVIDIA-AI tasks with polling, blocking wait, kill, and optional webhooks |
| **NVIDIA AI** | TRELLIS text-to-3D, FLUX text-to-image, Chatterbox TTS, Whisper STT (cloud functions) |
| **3D viewer** | Interactive Three.js viewer with camera/model controls and screenshot capture |
| **Todos & goals** | Persistent hierarchical goals + todos with a live desktop window |
| **Media** | ffmpeg-based video inspect/transcode/clip/concat/thumbnail/speed/mute/extract-audio, smart frame extraction |
| **YouTube** | yt-dlp download/info/formats/search/subtitles/thumbnail/audio/playlists |
| **KiCad** | Schematic direct-edit helpers + bridge to `kicad-mcp-pro` |
| **Desktop UX** | Native permission dialogs, HTML/SVG GUI windows, image display, question windows |

---

## Quick start

```bash
# 1. Create and activate a virtualenv
python3 -m venv .venv
source .venv/bin/activate

# 2. Install Python dependencies
pip install -r requirements.txt
#    Optional extras used by some tools:
pip install aiohttp aiofiles nvidia-riva-client PyQt6 PyQt6-WebEngine

# 3. Install npm dependencies (for the desktop windows)
npm install
npx playwright install chromium

# 4. Put your API keys in DoNotRead.env (see Configuration)

# 5. Run over stdio (for an MCP client) …
python server.py

#    … or over HTTP + ngrok
./do.sh
```

---

## Requirements

**Core**
- Python **3.10+** (developed on 3.14)
- `mcp[cli]`, `requests`, `beautifulsoup4` (see `requirements.txt`)

**Optional, per feature**
- `aiohttp`, `aiofiles` – NVIDIA AI HTTP clients
- `nvidia-riva-client` – Chatterbox TTS / Whisper STT (gRPC)
- `PyQt6` + `PyQt6-WebEngine` – native HTML windows (`show_gui`, `ask_question`, `viewer_3d.py`)
- Node.js + npm – Playwright windows (`todo_window.js`, `viewer_3d.js`)
- `zenity` – permission dialogs (`sudo apt install zenity`)
- `ffmpeg` / `ffprobe` – video tools
- `opencv-contrib-python` – smart frame extraction (`analyze_video`)
- `yt-dlp` – YouTube tools
- `kicad-mcp-pro` + `kicad-cli` – KiCad bridge (optional)

---

## Configuration

### `DoNotRead.env` (secrets – git-ignored)

API keys for the NVIDIA models live in `DoNotRead.env` in the project root. It is loaded automatically by `nvidia_ai.py`.

```dotenv
NVIDIA_API_KEY                           = nvapi-...
TRILLIS_3D_MODEL_NVIDIA_API_KEY           = nvapi-...
FLUX_3_IMAGE_MODEL_NVIDIA_API_KEY         = nvapi-...
CHATTERBOX_TTS_MODEL_NVIDIA_API_KEY       = nvapi-...
WHISPER_LARGE_3_STT_MODEL_NVIDIA_API_KEY  = nvapi-...
SubQ_Savant_API_KEY                      = <subq key>
```

Each model uses its own key (falling back to `NVIDIA_API_KEY`). You can also set the env vars in your shell instead of the file.

**SubQ** (used by the agent system) reads `SubQ_Savant_API_KEY` (or
`SUBQ_API_KEY`) and uses two models:

| Purpose | Default model | Endpoint |
|---|---|---|
| Text generation | `subq-savant-1.4` | `POST https://api.subq.ai/v1/chat/completions` |
| Decisions | `subq-snap-1.3` | `POST https://api.subq.ai/v1/systemone` |

Override with `SUBQ_BASE_URL`, `SUBQ_TEXT_MODEL`, `SUBQ_DECISION_MODEL`.
See [docs.subq.ai](https://docs.subq.ai/endpoints/chat-completions-api/).

### Permission config

Permanent permission grants are stored in `~/.config/fs-shell-mcp/config.json`:

```json
{
  "allowed_roots": ["/home/you/projects"],
  "always_allow_commands": false,
  "trusted_command_roots": []
}
```

- `allowed_roots` – file operations under these paths never prompt
- `trusted_command_roots` – shell commands run without prompting in these dirs
- `always_allow_commands` – if `true`, commands never prompt (use with care)

---

## Running the server

### stdio (local MCP client)

```bash
python server.py
```

Point your MCP client (Claude Desktop, LM Studio, opencode, …) at this command.

### HTTP + ngrok (remote access)

```bash
./do.sh     # starts the MCP HTTP server on 127.0.0.1:8765 and an ngrok tunnel
./stop.sh   # stops it (python3 ngroky.py --stop)
```

`ngroky.py` manages the server and tunnel; logs are written under `~/.config/fs-shell-mcp/logs/`.

> ⚠️ Anyone with the ngrok URL can call your tools (still gated by the local zenity popups). Treat the URL as a secret.

---

## Tool reference

### Shell & commands
| Tool | Description |
|---|---|
| `run_command` | Run a shell command (`sh -c`) in a working dir, with timeout. Returns stdout/stderr/exit code. |

### Files & folders
| Tool | Description |
|---|---|
| `read_file` | Read a text file (truncates to `max_bytes`). |
| `list_dir` | Non-recursive directory listing. |
| `create_file` | Create a new file (fails if it exists). |
| `write_file` | Write/overwrite a file. |
| `edit_file` | Exact find-and-replace (single or `replace_all`). |
| `append_file` | Append to a file (creates if missing). |
| `delete_file` | Delete a single file (not a directory). |
| `move_file` | Move/rename a file. |
| `create_folder` | Create a folder and missing parents. |

### Search & web
| Tool | Description |
|---|---|
| `search` | Fast recursive text search under a directory. |
| `search_deep` | Thorough search (filenames + hidden files, broader root). |
| `web_search` | DuckDuckGo HTML search – title/URL/snippet. |
| `web_fetch` | Fetch a URL and return readable text (or raw HTML). |

### Background tasks
| Tool | Description |
|---|---|
| `run_background_task` | Start an async task (`shell`, `python`, `subprocess`). |
| `get_background_tasks` | List tasks (filter by status). |
| `get_background_task` | Details + output for one task. |
| `kill_background_task` | Terminate a task (`SIGTERM`/`SIGKILL`). |
| `wait_background_task` | Block until a task finishes. |
| `cleanup_background_tasks` | Remove old completed tasks. |

### NVIDIA AI
| Tool | Description |
|---|---|
| `nvidia_trillis3d` | TRELLIS 3D: `text_to_3d`, `image_to_3d`. |
| `nvidia_flux3` | FLUX image: `text_to_image`, `image_to_image`. |
| `nvidia_chatterbox_tts` | Chatterbox text-to-speech. |
| `nvidia_whisper_stt` | Whisper large-v3 speech-to-text. |
| `run_nvidia_ai_task` | Generic runner (`model` + `operation` + `params`). |

### 3D viewer
| Tool | Description |
|---|---|
| `show_3d_model` | Open the viewer for a `.glb`/`.gltf`/`.obj` file. |
| `close_3d_viewer` | Close the viewer window. |
| `capture_3d_view` | Capture a screenshot from a camera position. |
| `set_3d_viewer_camera` | Set camera position / target / up. |
| `set_3d_model_transform` | Set model position / rotation / scale. |
| `set_3d_model_uniform_scale` | Uniform scale shortcut. |
| `set_3d_viewer_render_settings` | FOV, wireframe, grid, axes, shadows, auto-rotate. |
| `get_3d_model_info` | Request model statistics. |
| `reset_3d_model` / `reset_3d_camera` | Reset transforms / camera. |

### Todos & goals
| Tool | Description |
|---|---|
| `create_goal` / `get_goals` / `get_goal` / `update_goal` / `delete_goal` | Goal CRUD. |
| `create_todo` / `get_todos` / `get_todo` / `update_todo` / `delete_todo` / `bulk_update_todos` | Todo CRUD. |
| `show_todo_window` / `close_todo_window` | Live desktop window. |
| `todo_stats` / `search_todos_goals` | Statistics and search. |

### Agents (SubQ-powered)
| Tool | Description |
|---|---|
| `create_agent` | Create an agent (name, instructions, role, `is_lead`, parent, model). The first agent becomes the lead. |
| `list_agents` | List every agent with status, role and message counts. |
| `list_agents_filtered` | Filter by status, role, name substring, lead flag or parent. |
| `get_agent` | One agent's details (optionally with inbox and history). |
| `send_agent_message` | Message an agent; optionally wait for its reply. |
| `send_message_to_lead` | Message the lead agent (auto-creates one if needed). |
| `get_agent_messages` | Read an agent's inbox. |
| `remove_agent` / `stop_agent` | Delete an agent / stop its runtime. |
| `set_lead_agent` | Promote an agent to lead. |
| `agent_broadcast` | Send the same message to every agent. |
| `agent_stats` | Counts by status, total turns, unread messages. |
| `run_agent_turn` | Force-process an agent's inbox as a background task. |

Agents are full workers: each turn they can **call any Commander tool**
(shell, files, NVIDIA AI, 3D viewer, todos, …), **message other agents**, or
**delegate** work - driven by SubQ Snap decisions and SubQ Savant text. Their
final answers are also filed as reports in the lead agent's inbox.

### Media (video)
`details_video`, `analyze_video`, `video_clip`, `video_transcode`, `video_extract_audio`, `video_concat`, `video_thumbnail`, `video_mute`, `video_speed`, `video_convert`

### YouTube (yt-dlp)
`yt_info`, `yt_formats`, `yt_download`, `yt_download_audio`, `yt_download_playlist`, `yt_subtitles`, `yt_thumbnail`, `yt_search`, `yt_update`

### KiCad
`sch_delete_symbol`, `sch_delete_wire`, `sch_delete_all_symbols`, `kicad_list_tools`, `kicad_call`

### UI
`show_gui` (HTML/SVG window), `show_image`, `ask_question` (question window)

---

## Background tasks

Long operations run asynchronously and are tracked in a registry persisted to disk.

```python
# Start
run_background_task(task_type="shell", command="python train.py", timeout=7200)
# → {"task_id": "a1b2c3d4", "status": "pending"}

# Poll
get_background_task(task_id="a1b2c3d4")     # status + stdout/stderr

# Or block
wait_background_task(task_id="a1b2c3d4", timeout=300)

# Cancel
kill_background_task(task_id="a1b2c3d4")
```

Task types: `shell` (string command), `python` (registered function + kwargs), `subprocess` (argv list), `nvidia_ai` (model + operation + params).

**Retrieving results** – three ways:
1. **Polling** – call `get_background_task` repeatedly.
2. **Blocking wait** – `wait_background_task`.
3. **Callback / webhook** – pass `callback_url`; the result JSON is POSTed on completion.

Tasks survive server restarts (persisted to `~/.config/mcp-tool-commander/background_tasks.json`); tasks that were running at shutdown are marked failed on next start.

---

## NVIDIA AI tools

Cloud inference through NVIDIA hosted functions (`ai.api.nvidia.com`, `grpc.nvcf.nvidia.com`).

### Models

| Tool | Model | What works today |
|---|---|---|
| `nvidia_trillis3d` | TRELLIS 3D (`microsoft/trellis`) | ✅ `text_to_3d` → GLB file |
| `nvidia_flux3` | FLUX (`flux.2-klein-4b`) | ✅ `text_to_image` → JPG file |
| `nvidia_chatterbox_tts` | Chatterbox Multilingual TTS | ✅ text → WAV file (gRPC) |
| `nvidia_whisper_stt` | Whisper large-v3 | ✅ audio → transcript (gRPC) |

Binary outputs (3D, image, audio) are **written to files** and the tool returns the file path – the assistant never receives raw binary data. Whisper returns text directly.

### Usage

```python
# Text → 3D model (returns a .glb path)
nvidia_trillis3d(operation="text_to_3d", prompt="a red cube", async_mode=False)

# Text → image (returns a .jpg path)
nvidia_flux3(operation="text_to_image", prompt="a cozy coffee shop", async_mode=False)

# Text → speech (returns a .wav path)
nvidia_chatterbox_tts(text="Hello from Tayo!", language="en-US", async_mode=False)

# Speech → text
nvidia_whisper_stt(audio_path="/path/to/speech.wav", language="en-US", async_mode=False)
```

Every tool accepts `async_mode`:
- `async_mode=True` (default) – returns a `task_id`; retrieve the result with `get_background_task`.
- `async_mode=False` – waits and returns the result (or file path) directly.

### Implementation notes

- **HTTP models (TRELLIS, FLUX)** use `https://ai.api.nvidia.com/v1/genai/{provider}/{model}` with a Bearer token. Responses are `artifacts[].base64` (or a URL), which are decoded and saved.
- **Speech models (TTS/STT)** are **gRPC-only** hosted functions. The server invokes them via `grpc.nvcf.nvidia.com:443` using `nvidia-riva-client`, passing `function-id` and `authorization` metadata. Function IDs are discovered automatically from the NVCF function list by name, or can be pinned with the env vars `CHATTERBOX_TTS_FUNCTION_ID` / `WHISPER_STT_FUNCTION_ID`.
- **Language codes** are normalized to BCP-47 (`en` → `en-US`).
- **Hosted-preview limitation:** TRELLIS *image → 3D* on the hosted preview endpoint only accepts predefined example images (`example_id`), not arbitrary images. Text → 3D is fully supported. FLUX image editing has a similar restriction.

Optional env overrides: `NIM_SPEECH_BASE`, `NVCF_GRPC_URI`, `CHATTERBOX_TTS_FUNCTION_ID`, `WHISPER_STT_FUNCTION_ID`.

---

## 3D model viewer

A Playwright-driven Chromium window rendering models with Three.js (`viewer_3d.js` + `viewer_3d.html`).

**Features**
- Loads `.glb`, `.gltf`, `.obj`
- **Camera:** position/target/up vectors, orbit/pan/zoom, presets (front/back/left/right/top/bottom/isometric ×3)
- **Model:** position, rotation (deg), scale (per-axis or uniform)
- **Render:** FOV, wireframe, grid, axes, shadows, auto-rotate
- **Capture:** high-resolution screenshots (up to 7680×7680)
- **Info:** triangles, vertices, meshes, materials, bounding box, center, size
- Resizable control panel, dark theme, keyboard shortcuts (`Space` auto-rotate, `R` reset camera, `Ctrl+S` screenshot)

The viewer talks to the server over a local WebSocket; the server talks to the viewer process over stdin/stdout.

---

## Agent system

Agents are LLM workers that live inside the Commander server. Each agent has
its own runtime thread, inbox and history, and can use every Commander tool.

```python
# Create a team (the first agent becomes the lead)
create_agent(name="Lead",    instructions="Coordinate the team.", is_lead=True)
create_agent(name="Coder",   instructions="You write and test code.", role="developer")
create_agent(name="Reviewer", instructions="You review code critically.", role="reviewer")

# Give work to an agent and wait for its answer
send_agent_message("Coder", "List the files in this project and summarize it.", wait=True)

# The lead can be addressed directly
send_message_to_lead("What is the team doing right now?", wait=True)

# Inspect / manage
list_agents()
list_agents_filtered(status="idle", role="developer")
get_agent_messages("Coder")
remove_agent("Reviewer")
```

**How a turn works**

1. The agent collects its unread messages.
2. **SubQ Snap** decides the next action: `use_tool`, `reply`, `delegate` or
   `finish` (and whether the task is complete).
3. If it chooses a tool, **SubQ Savant** emits `{"tool": ..., "arguments": ...}`,
   the Commander executes it, and the result is fed back to the agent.
4. If it chooses to delegate, another agent receives a message.
5. The loop repeats (up to `AGENT_MAX_STEPS`, default 6), then the final reply
   is stored and filed as a report in the lead's inbox.

Agent state persists in `~/.config/mcp-tool-commander/agents.json`.
Agent management tools (`create_agent`, `remove_agent`, …) are blocked from
being called *by agents themselves* to prevent runaway agent trees; messaging
tools are allowed.

## Todo / goal system

Hierarchical goals (with child todos), persisted to `~/.config/mcp-tool-commander/todos_goals.json` and displayed in a live window (`todo_window.js` + `todo_window.html`, Playwright).

```python
goal = create_goal(title="Build MCP Todo System", priority=1, tags=["mcp"])
create_todo(title="Design data model", goal_id=goal["goal_id"], priority=1)
create_todo(title="Create window",     goal_id=goal["goal_id"], priority=0)

show_todo_window(goal_id=goal["goal_id"], pinned=True)
update_todo(todo_id="...", status="in_progress", progress=50)
update_todo(todo_id="...", status="completed")   # progress → 100
```

The window supports live goal/todo lists with progress bars, search, drag-to-reorder, and inline create/edit modals. Each goal's progress is computed from its todos.

---

## Permission system & security

Any action that runs a command or touches the filesystem outside an allowed root triggers a **zenity dialog** on the desktop with four choices:

- **Allow just this once**
- **Allow for the rest of this session**
- **Always allow** (persisted to config)
- **Deny**

If `zenity` isn't installed, gated actions are **denied** (fail-safe). Read-only tools (reading files, searching, web access) don't prompt.

**Best practices**
- Keep `DoNotRead.env` out of version control (already in `.gitignore`).
- Don't expose the ngrok URL publicly; anyone with it can reach your tools.
- Review `~/.config/fs-shell-mcp/config.json` periodically and remove stale grants.
- Treat `always_allow_commands: true` as a big trust decision.

---

## Architecture & file layout

```
mcp-tool-commander/
├── server.py            # FastMCP server – all @mcp.tool() definitions
├── permissions.py       # zenity permission gating
├── config.py            # permission config (~/.config/fs-shell-mcp/config.json)
├── background_tasks.py  # async task registry, persistence, nvidia_ai task type
├── nvidia_ai.py         # NVIDIA clients (TRELLIS, FLUX, Chatterbox, Whisper) + key loading
├── todo_goal.py         # todo/goal data layer + persistence
├── ngroky.py            # HTTP server + ngrok tunnel manager
├── do.sh / stop.sh      # start / stop the tunnel setup
├── viewer_3d.js/.html   # 3D viewer (Playwright + Three.js)
├── viewer_3d.py         # Qt-based alternative viewer launcher
├── todo_window.js/.html# Todo/goal desktop window (Playwright)
├── todo_window.py       # Qt-based alternative todo window
├── gui_window.py        # generic HTML window (Qt WebEngine)
├── quiz_qt.py / quiz_window.py  # ask_question windows (Qt / tkinter fallback)
├── desktop_daemon.py    # optional desktop helper
├── DoNotRead.env        # API keys (git-ignored)
├── requirements.txt
└── package.json         # npm deps: playwright, ws, express
```

Communication patterns:
- **MCP client ↔ server:** JSON-RPC over stdio or HTTP.
- **Server ↔ desktop windows:** child process stdin/stdout (JSON) + a local WebSocket for the browser page.
- **Persistence:** JSON files under `~/.config/mcp-tool-commander/`.

---

## Data & output locations

| Path | Contents |
|---|---|
| `~/.config/mcp-tool-commander/background_tasks.json` | Background task history |
| `~/.config/mcp-tool-commander/todos_goals.json` | Goals and todos |
| `~/.config/mcp-tool-commander/outputs/3d/` | Generated 3D models (`.glb`) |
| `~/.config/mcp-tool-commander/outputs/images/` | Generated images (`.jpg`/`.png`) |
| `~/.config/mcp-tool-commander/outputs/audio/` | Generated speech (`.wav`) |
| `~/.config/fs-shell-mcp/config.json` | Permission grants |
| `~/.config/fs-shell-mcp/logs/` | HTTP server / ngrok logs |

---

## Troubleshooting

- **`zenity` not found** – every gated action is denied. Install it: `sudo apt install zenity`.
- **Desktop windows don't open** – install Node deps (`npm install`) and the Playwright browser (`npx playwright install chromium`); for Qt windows install `PyQt6` and `PyQt6-WebEngine`.
- **NVIDIA 3D/image 404 or 500** – check the endpoint/model name and that `DoNotRead.env` has valid keys; transient 5xx are retried automatically.
- **TTS/STT fails** – install `nvidia-riva-client`; ensure the key is valid and the function is active in your account.
- **Image → 3D rejected (`example_id`)** – the hosted preview only accepts predefined example images; use text → 3D instead.
- **`aiohttp` missing** – `pip install aiohttp aiofiles`.
- **Video tools fail** – install `ffmpeg` (`sudo apt install ffmpeg`).
- **`externally-managed-environment` from pip** – use the project virtualenv (`.venv`) instead of system Python.

---

## License

MIT – see [LICENSE](LICENSE).
