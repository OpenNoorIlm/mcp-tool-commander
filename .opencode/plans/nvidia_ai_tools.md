# NVIDIA AI Tools Implementation Plan

## Overview
Add NVIDIA AI capabilities to MCP Tool Commander using the API keys from `DoNotRead.env`:
- **TRILLIS** - 3D model generation (text-to-3D, image-to-3D)
- **FLUX 3** - Image generation (text-to-image, image-to-image)
- **CHATTERBOX** - Text-to-Speech (TTS)
- **WHISPER Large v3** - Speech-to-Text (STT)

Plus a **3D Model Viewer** with camera/model controls.

---

## Architecture

### New Files
```
mcp-tool-commander/
├── nvidia_ai.py          # Core NVIDIA API client
├── viewer_3d.py          # 3D model viewer (PyQt6 WebEngine)
├── viewer_3d.html        # Viewer HTML/JS
└── server.py             # (modified) Add MCP tools
├── background_tasks.py   # (modified) Add "nvidia_ai" task type
```

---

## 1. NVIDIA AI Client Module (`nvidia_ai.py`)

### Base Class
```python
class NVIDIAClient:
    def __init__(self, api_key: str, base_url: str = "https://api.nvcf.nvidia.com/v2")
    async def post(self, endpoint: str, payload: dict, timeout: int = 300) -> dict
    async def get(self, endpoint: str, timeout: int = 60) -> dict
    def _handle_error(self, response) -> None
```

### Model-Specific Clients

#### Trillis3DClient
- **Endpoint**: `/nvidia/trillis/generate`
- **Operations**:
  - `text_to_3d(prompt: str, guidance_scale: float = 7.5, num_inference_steps: int = 50) -> str` (returns file path)
  - `image_to_3d(image_path: str, guidance_scale: float = 3.0) -> str`
- **Output**: `.glb` or `.obj` file saved to `~/.config/mcp-tool-commander/outputs/3d/`

#### Flux3Client
- **Endpoint**: `/nvidia/flux3/generate`
- **Operations**:
  - `text_to_image(prompt: str, width: int = 1024, height: int = 1024, guidance_scale: float = 3.5, num_inference_steps: int = 28) -> str`
  - `image_to_image(image_path: str, prompt: str, strength: float = 0.8) -> str`
- **Output**: `.png` file saved to `~/.config/mcp-tool-commander/outputs/images/`

#### ChatterboxTTSClient
- **Endpoint**: `/nvidia/chatterbox/generate`
- **Operations**:
  - `text_to_speech(text: str, voice: str = "default", language: str = "en") -> str`
- **Output**: `.wav` file saved to `~/.config/mcp-tool-commander/outputs/audio/`

#### WhisperSTTClient
- **Endpoint**: `/nvidia/whisper/transcribe`
- **Operations**:
  - `transcribe(audio_path: str, language: str = "en", timestamps: bool = True) -> dict`
- **Output**: Text result (returned directly, not saved as file)

---

## 2. Background Task Integration (`background_tasks.py`)

### New Task Type: `"nvidia_ai"`

```python
# In create_task(), add:
elif task_type == "nvidia_ai":
    threading.Thread(target=_run_nvidia_ai_task, args=(task,), daemon=True).start()
```

### Task Parameters
```python
# command: model name ("trillis3d", "flux3", "chatterbox", "whisper")
# args: dict with operation and parameters
# Example:
{
    "task_type": "nvidia_ai",
    "command": "trillis3d",
    "args": {
        "operation": "text_to_3d",
        "prompt": "a futuristic car",
        "guidance_scale": 7.5
    }
}
```

### Execution Function
```python
def _run_nvidia_ai_task(task: BackgroundTask) -> None:
    client = _get_nvidia_client(task.command)
    operation = task.args.get("operation")
    params = {k: v for k, v in task.args.items() if k != "operation"}
    result = await getattr(client, operation)(**params)
    task.append_stdout(json.dumps({"output_file": result}))
    task.set_completed(0)
```

---

## 3. MCP Tools (`server.py`)

### Convenience Tools (One per Model)

#### 3D Generation
```python
@mcp.tool()
def nvidia_trillis3d(
    operation: str,  # "text_to_3d" | "image_to_3d"
    prompt: str = "",
    image_path: str = "",
    guidance_scale: float = 7.5,
    num_inference_steps: int = 50,
    async_mode: bool = True,
) -> str:
    """Generate 3D models using NVIDIA Trillis."""
```

#### Image Generation
```python
@mcp.tool()
def nvidia_flux3(
    operation: str,  # "text_to_image" | "image_to_image"
    prompt: str = "",
    image_path: str = "",
    width: int = 1024,
    height: int = 1024,
    guidance_scale: float = 3.5,
    num_inference_steps: int = 28,
    strength: float = 0.8,
    async_mode: bool = True,
) -> str:
    """Generate images using NVIDIA FLUX 3."""
```

#### Text-to-Speech
```python
@mcp.tool()
def nvidia_chatterbox_tts(
    text: str,
    voice: str = "default",
    language: str = "en",
    async_mode: bool = True,
) -> str:
    """Generate speech using NVIDIA Chatterbox TTS."""
```

#### Speech-to-Text
```python
@mcp.tool()
def nvidia_whisper_stt(
    audio_path: str,
    language: str = "en",
    timestamps: bool = True,
    async_mode: bool = True,
) -> str:
    """Transcribe audio using NVIDIA Whisper Large v3."""
```

### Background Task Tools (Generic)
```python
@mcp.tool()
def run_nvidia_ai_task(
    model: str,  # "trillis3d", "flux3", "chatterbox", "whisper"
    operation: str,
    params: dict,
    async_mode: bool = True,
) -> str:
    """Run any NVIDIA AI model as a background task."""
```

---

## 4. 3D Model Viewer (`viewer_3d.py` + `viewer_3d.html`)

### Features
- **PyQt6 WebEngine** viewer (like `gui_window.py`)
- **Three.js** based rendering
- **Camera Controls**:
  - Orbit (rotate around target)
  - Pan (move camera position)
  - Zoom (scale/dolly)
  - Preset views (front, side, top, isometric)
- **Model Controls**:
  - Rotate model (X, Y, Z axes)
  - Translate model (X, Y, Z)
  - Scale model (uniform/non-uniform)
- **Camera Position Input**:
  - Set exact camera position (x, y, z)
  - Set camera target/look-at point
  - Set camera up vector
- **Screenshot Capture**:
  - Capture from current camera
  - Capture from specified camera position
  - Save to file / return base64

### Viewer HTML Structure
```html
<!-- Three.js scene with -->
<!-- - OrbitControls for camera -->
<!-- - TransformControls for model -->
<!-- - GUI panel for precise input -->
<!-- - Screenshot button -->
```

### MCP Tool
```python
@mcp.tool()
def show_3d_model(
    model_path: str,
    camera_position: list[float] = [0, 0, 5],  # x, y, z
    camera_target: list[float] = [0, 0, 0],
    camera_up: list[float] = [0, 1, 0],
    model_rotation: list[float] = [0, 0, 0],  # x, y, z degrees
    model_position: list[float] = [0, 0, 0],
    model_scale: list[float] = [1, 1, 1],
    width: int = 1024,
    height: int = 768,
    pinned: bool = True,
) -> str:
    """Open interactive 3D model viewer with camera/model controls."""
```

```python
@mcp.tool()
def capture_3d_view(
    model_path: str,
    camera_position: list[float],
    camera_target: list[float] = [0, 0, 0],
    width: int = 1024,
    height: int = 768,
    output_path: str = "",
) -> str:
    """Capture a screenshot of a 3D model from a specific camera position."""
```

---

## 5. File Output Management

### Output Directory Structure
```
~/.config/mcp-tool-commander/
├── outputs/
│   ├── 3d/           # .glb, .obj files
│   ├── images/       # .png, .jpg files
│   └── audio/        # .wav, .mp3 files
└── background_tasks.json
```

### Return Values
- **Text results** (STT transcription): Returned directly in tool response
- **Binary results** (3D, images, audio): Saved to file, return **file path** + metadata
- **Background tasks**: Return task_id, use `get_background_task` to retrieve file path when done

---

## 6. Configuration

### Environment Variables (from DoNotRead.env)
```python
# Load from existing .env or ~/.config/mcp-tool-commander/nvidia.env
NVIDIA_API_KEY = "nvapi-..."
TRILLIS_3D_MODEL_NVIDIA_API_KEY = "nvapi-..."
FLUX_3_IMAGE_MODEL_NVIDIA_API_KEY = "nvapi-..."
CHATTERBOX_TTS_MODEL_NVIDIA_API_KEY = "nvapi-..."
WHISPER_LARGE_3_STT_MODEL_NVIDIA_API_KEY = "nvapi-..."
```

### Config File (Optional)
`~/.config/mcp-tool-commander/nvidia_config.json`:
```json
{
  "output_dir": "~/.config/mcp-tool-commander/outputs",
  "default_3d_format": "glb",
  "default_image_format": "png",
  "default_audio_format": "wav",
  "max_concurrent_tasks": 3
}
```

---

## 7. Implementation Phases

### Phase 1: Core Client & Background Task Type
1. Create `nvidia_ai.py` with all 4 model clients
2. Add `"nvidia_ai"` task type to `background_tasks.py`
3. Add `_run_nvidia_ai_task()` execution function
4. Test background task creation and polling

### Phase 2: MCP Convenience Tools
1. Add 5 MCP tools to `server.py` (4 model-specific + 1 generic)
2. Implement `async_mode` parameter (True = background task, False = wait for result)
3. Add permission handling for file outputs

### Phase 3: 3D Model Viewer
1. Create `viewer_3d.html` with Three.js + controls
2. Create `viewer_3d.py` PyQt6 WebEngine launcher
3. Add `show_3d_model()` and `capture_3d_view()` MCP tools
4. Test camera/model controls

### Phase 4: Polish & Testing
1. Error handling & retries for API calls
2. Progress callbacks for long-running generations
3. Cleanup old output files
4. Documentation

---

## Key Design Decisions

| Decision | Rationale |
|----------|-----------|
| Separate `nvidia_ai` task type | Keeps background task system clean, allows model-specific handling |
| File paths for binary output | Matches user requirement - AI doesn't get binary data directly |
| PyQt6 WebEngine for 3D viewer | Consistent with existing `gui_window.py` pattern |
| Three.js for rendering | Industry standard, works well in WebEngine |
| Model-specific API keys | Each key may have different rate limits/quotas |
| Async by default | Long-running generations shouldn't block |

---

## API Endpoint Assumptions

Since exact NVIDIA NIM endpoints weren't specified, the plan assumes:
- Base: `https://api.nvcf.nvidia.com/v2` or similar
- Each model has its own endpoint path
- Standard REST POST with JSON payload
- Response includes download URL or base64 data

**Need clarification**: Exact endpoint URLs and request/response formats for each model.

---

## Questions for Clarification

1. **Exact NVIDIA API endpoints**: What are the exact REST endpoints for each model?
2. **Authentication**: Is it Bearer token with the API key, or different auth?
3. **Response format**: Do APIs return direct binary, base64, or download URLs?
4. **Rate limits**: Any known concurrency limits per model?
5. **3D formats**: Preferred output format (GLB, OBJ, USDZ)?
6. **Viewer persistence**: Should viewer window state persist across sessions?