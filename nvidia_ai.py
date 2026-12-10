"""
NVIDIA AI Client Module for MCP Tool Commander.

Provides clients for NVIDIA AI models via NIM/Inference API:
- TRILLIS 3D: text-to-3D, image-to-3D
- FLUX 3: text-to-image, image-to-image
- CHATTERBOX TTS: text-to-speech
- WHISPER Large v3: speech-to-text

API Reference: 
- NVIDIA NIM Visual GenAI: https://docs.nvidia.com/nim/visual-genai/latest/
- NVCF API: https://docs.nvidia.com/nvcf/api-reference-guide/
"""
import os
import asyncio
import base64
import json
import uuid
import mimetypes
from pathlib import Path
from typing import Optional, Dict, Any, List
from dataclasses import dataclass
from urllib.parse import urljoin

import aiohttp
import aiofiles


# Load environment from DoNotRead.env if present
def _load_env_file():
    env_path = Path(__file__).parent / "DoNotRead.env"
    if env_path.exists():
        with open(env_path) as f:
            for line in f:
                line = line.strip()
                if line and not line.startswith("#") and "=" in line:
                    key, value = line.split("=", 1)
                    os.environ[key.strip()] = value.strip()


_load_env_file()


@dataclass
class NVIDIAConfig:
    """Configuration for NVIDIA API clients."""
    # For NVCF cloud API (hosted), use https://ai.api.nvidia.com/v1/genai
    # For local NIM deployment, use http://localhost:8000
    # For NVCF status polling, use https://api.nvcf.nvidia.com/v2/nvcf/pexec/status
    base_url: str = "https://ai.api.nvidia.com/v1/genai"
    nvcf_status_base: str = "https://api.nvcf.nvidia.com/v2/nvcf/pexec/status"
    # Speech (TTS/ASR) NIM HTTP API - self-hosted, port 9000 by default
    speech_base_url: str = os.environ.get("NIM_SPEECH_BASE", "http://localhost:9000")
    timeout: int = 300
    max_retries: int = 3
    retry_delay: float = 1.0
    poll_interval: float = 3.0
    max_wait: int = 300
    
    # Model-specific endpoint paths
    trellis_endpoint: str = "microsoft/trellis"
    flux_2_klein_endpoint: str = "black-forest-labs/flux.2-klein-4b"


class NVIDIAClient:
    """Base client for NVIDIA NIM/Inference API."""

    def __init__(self, api_key: str, config: Optional[NVIDIAConfig] = None):
        self.api_key = api_key
        self.config = config or NVIDIAConfig()
        self._session: Optional[aiohttp.ClientSession] = None

    async def _get_session(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            timeout = aiohttp.ClientTimeout(total=self.config.timeout)
            headers = {
                "Authorization": f"Bearer {self.api_key}",
                "Accept": "application/json",
                "Content-Type": "application/json",
            }
            self._session = aiohttp.ClientSession(timeout=timeout, headers=headers)
        return self._session

    async def close(self):
        if self._session and not self._session.closed:
            await self._session.close()

    async def _handle_response(self, resp: aiohttp.ClientResponse) -> Dict[str, Any]:
        """Handle API response, raise on error."""
        if resp.status >= 400:
            text = await resp.text()
            raise Exception(f"API error {resp.status}: {text}")

        content_type = resp.headers.get("Content-Type", "")
        if "application/json" in content_type:
            return await resp.json()
        else:
            # Binary response - return metadata
            data = await resp.read()
            return {"_binary": data, "content_type": resp.headers.get("Content-Type", "")}

    async def _poll_nvcf_status(self, req_id: str) -> Dict[str, Any]:
        """Poll NVCF status endpoint until completion."""
        status_url = f"{self.config.nvcf_status_base}/{req_id}"
        start_time = asyncio.get_event_loop().time()
        
        while True:
            if asyncio.get_event_loop().time() - start_time > self.config.max_wait:
                raise TimeoutError(f"Job {req_id} did not finish within {self.config.max_wait}s.")
            
            session = await self._get_session()
            async with session.get(status_url) as resp:
                if resp.status == 202:
                    # Still processing
                    await asyncio.sleep(self.config.poll_interval)
                    continue
                elif resp.status == 200:
                    return await resp.json()
                else:
                    text = await resp.text()
                    raise RuntimeError(f"Polling failed ({resp.status}): {text}")
            
            if asyncio.get_event_loop().time() - start_time > self.config.max_wait:
                raise TimeoutError(f"Job did not finish within {self.config.max_wait}s.")
            await asyncio.sleep(self.config.poll_interval)

    def _build_url(self, endpoint: str) -> str:
        """Build full URL by joining base_url and endpoint with a single slash.

        NOTE: urllib.parse.urljoin must NOT be used here: with a base that
        lacks a trailing slash it treats the last segment ('genai') as a file
        and drops it, producing /v1/microsoft/trellis instead of
        /v1/genai/microsoft/trellis.
        """
        return self.config.base_url.rstrip("/") + "/" + endpoint.lstrip("/")

    async def post(self, endpoint: str, payload: Dict) -> Dict[str, Any]:
        """Make POST request with automatic NVCF polling for 202 responses.

        Retries on connection errors and transient 5xx responses (the NIM
        endpoint occasionally returns 500 under load).
        """
        url = self._build_url(endpoint)
        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Accept": "application/json",
            "Content-Type": "application/json",
        }

        last_error: Exception | None = None
        for attempt in range(self.config.max_retries):
            try:
                async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=self.config.timeout)) as session:
                    async with session.post(url, json=payload, headers=headers) as resp:
                        if resp.status == 202:
                            # Async job - poll for completion
                            req_id = resp.headers.get("NVCF-REQID")
                            if not req_id:
                                raise Exception("202 response but no NVCF-REQID header found.")
                            return await self._poll_nvcf_status(req_id)
                        elif resp.status == 200:
                            return await resp.json()
                        elif resp.status >= 500 and attempt < self.config.max_retries - 1:
                            # Transient server error - retry
                            last_error = Exception(f"API error {resp.status}: {await resp.text()}")
                            await asyncio.sleep(self.config.retry_delay * (attempt + 1))
                            continue
                        else:
                            text = await resp.text()
                            raise Exception(f"API error {resp.status}: {text}")
            except aiohttp.ClientError as e:
                last_error = e
                if attempt == self.config.max_retries - 1:
                    raise
                await asyncio.sleep(self.config.retry_delay * (attempt + 1))

        if last_error:
            raise last_error
        raise Exception("Max retries exceeded")

    async def get(self, endpoint: str) -> Dict[str, Any]:
        session = await self._get_session()
        url = self._build_url(endpoint)
        async with session.get(url) as resp:
            return await self._handle_response(resp)

    async def post_multipart(self, endpoint: str, form_data: aiohttp.FormData) -> Dict[str, Any]:
        session = await self._get_session()
        url = self._build_url(endpoint)
        async with session.post(url, data=form_data) as resp:
            return await self._handle_response(resp)


class Trillis3DClient(NVIDIAClient):
    """Client for NVIDIA TRILLIS 3D generation.
    
    Uses NVIDIA NIM for Visual Generative AI - TRELLIS model.
    NVCF Endpoint: https://ai.api.nvidia.com/v1/genai/microsoft/trellis
    Container: nvcr.io/nim/microsoft/trellis:1.0.3
    Variants: base:text, large:text, large:image
    """

    def __init__(self, api_key: Optional[str] = None, config: Optional[NVIDIAConfig] = None):
        key = api_key or os.environ.get("TRILLIS_3D_MODEL_NVIDIA_API_KEY") or os.environ.get("NVIDIA_API_KEY")
        if not key:
            raise ValueError("TRILLIS 3D API key not found. Set TRILLIS_3D_MODEL_NVIDIA_API_KEY or NVIDIA_API_KEY")
        super().__init__(key, config)

    async def text_to_3d(
        self,
        prompt: str,
        seed: Optional[int] = None,
        ss_sampling_steps: int = 25,
        slat_sampling_steps: int = 25,
        output_format: str = "glb",
    ) -> str:
        """Generate 3D model from text prompt. Returns local file path.
        
        Args:
            prompt: Text prompt for 3D generation
            seed: Random seed (None = random)
            ss_sampling_steps: Structure sampling steps
            slat_sampling_steps: SLAT sampling steps
            output_format: Output format (glb, obj)
        """
        payload = {
            "mode": "text",
            "prompt": prompt,
            "ss_sampling_steps": ss_sampling_steps,
            "slat_sampling_steps": slat_sampling_steps,
            "output_format": output_format,
        }
        if seed is not None:
            payload["seed"] = seed

        try:
            result = await self.post("/microsoft/trellis", payload)
            return await self._save_3d_result(result, output_format)
        except Exception as e:
            error_msg = str(e)
            if "example_id" in error_msg:
                raise Exception(
                    "The hosted TRELLIS preview endpoint does not accept arbitrary images - "
                    "image mode there only supports predefined example ids (0-3). Use mode='text' "
                    "with a prompt, or run a self-hosted TRELLIS NIM which accepts data-URI images. "
                    f"Original error: {e}"
                )
            if "404" in error_msg:
                raise Exception(
                    "TRELLIS model not available on public NVCF API. "
                    "To use TRELLIS 3D generation, you need to either:\n"
                    "1. Run a local NIM container: docker run -it --rm --name=nim-trillis "
                    "--runtime=nvidia --gpus all --shm-size=16g "
                    "-e NGC_API_KEY=\\$NGC_API_KEY -e HF_TOKEN=\\$HF_TOKEN "
                    "-p 8000:8000 -p 8002:8002 "
                    "-v ~/.cache/nim:/opt/nim/.cache "
                    "nvcr.io/nim/microsoft/trellis:1.0.3\n"
                    "2. Or use a private NVCF deployment with proper function IDs.\n"
                    f"Original error: {e}"
                )
            raise
 
    async def image_to_3d(
        self,
        image_path: str,
        seed: Optional[int] = None,
        ss_sampling_steps: int = 25,
        slat_sampling_steps: int = 25,
        output_format: str = "glb",
    ) -> str:
        """Generate 3D model from image. Returns local file path."""
        image_data = await self._encode_image(image_path)

        payload = {
            "mode": "image",
            "image": image_data,
            "ss_sampling_steps": ss_sampling_steps,
            "slat_sampling_steps": slat_sampling_steps,
            "output_format": output_format,
        }
        if seed is not None:
            payload["seed"] = seed

        try:
            result = await self.post(self.config.trellis_endpoint, payload)
            return await self._save_3d_result(result, output_format)
        except Exception as e:
            error_msg = str(e)
            if "example_id" in error_msg:
                raise Exception(
                    "The hosted TRELLIS preview endpoint does not accept arbitrary images - "
                    "image mode there only supports predefined example ids (0-3). Use mode='text' "
                    "with a prompt, or run a self-hosted TRELLIS NIM which accepts data-URI images. "
                    f"Original error: {e}"
                )
            if "404" in error_msg:
                raise Exception(
                    "TRELLIS model not available on public NVCF API. "
                    "To use TRELLIS 3D generation, you need to either:\n"
                    "1. Run a local NIM container: docker run -it --rm --name=nim-trillis "
                    "--runtime=nvidia --gpus all --shm-size=16g "
                    "-e NGC_API_KEY=\\$NGC_API_KEY -e HF_TOKEN=\\$HF_TOKEN "
                    "-p 8000:8000 -p 8002:8002 "
                    "-v ~/.cache/nim:/opt/nim/.cache "
                    "nvcr.io/nim/microsoft/trellis:1.0.3\n"
                    "2. Or use a private NVCF deployment with proper function IDs.\n"
                    f"Original error: {e}"
                )
            raise

    async def _encode_image(self, image_path: str) -> str:
        """Encode image as base64 data URI."""
        async with aiofiles.open(image_path, "rb") as f:
            data = await f.read()
        mime_type = mimetypes.guess_type(image_path)[0] or "image/png"
        return f"data:{mime_type};base64,{base64.b64encode(data).decode()}"

    async def _save_3d_result(self, result: Dict, output_format: str) -> str:
        """Save 3D result to file."""
        output_dir = Path.home() / ".config" / "mcp-tool-commander" / "outputs" / "3d"
        output_dir.mkdir(parents=True, exist_ok=True)

        filename = f"trillis_{uuid.uuid4().hex[:8]}.{output_format}"
        output_path = output_dir / filename

        if "_binary" in result:
            async with aiofiles.open(output_path, "wb") as f:
                await f.write(result["_binary"])
        elif "url" in result:
            async with self._get_session() as session:
                async with session.get(result["url"]) as resp:
                    async with aiofiles.open(output_path, "wb") as f:
                        await f.write(await resp.read())
        elif "base64" in result:
            async with aiofiles.open(output_path, "wb") as f:
                await f.write(base64.b64decode(result["base64"]))
        elif "artifacts" in result and result["artifacts"]:
            artifact = result["artifacts"][0]
            if "base64" in artifact:
                async with aiofiles.open(output_path, "wb") as f:
                    await f.write(base64.b64decode(artifact["base64"]))
            elif "url" in artifact:
                async with self._get_session() as session:
                    async with session.get(artifact["url"]) as resp:
                        async with aiofiles.open(output_path, "wb") as f:
                            await f.write(await resp.read())
        else:
            raise Exception(f"Unexpected response format: {result.keys()}")

        return str(output_path)


class Flux3Client(NVIDIAClient):
    """Client for NVIDIA FLUX image generation.

    Native NIM API (verified against the hosted endpoint):
        POST {base_url}/black-forest-labs/<model>
        body: {"mode": "text"|"image", "prompt": str, "seed": int,
               "image": <data-uri, image mode only>}
        -> 200 {"artifacts": [{"base64": ...}]}
        -> 202 + NVCF-REQID header (async job, polled automatically)

    The endpoint rejects width/height/guidance_scale/steps/negative_prompt
    (HTTP 422), so only the fields above are sent.
    """

    def __init__(self, api_key: Optional[str] = None, config: Optional[NVIDIAConfig] = None):
        key = api_key or os.environ.get("FLUX_3_IMAGE_MODEL_NVIDIA_API_KEY") or os.environ.get("NVIDIA_API_KEY")
        if not key:
            raise ValueError("FLUX 3 API key not found. Set FLUX_3_IMAGE_MODEL_NVIDIA_API_KEY or NVIDIA_API_KEY")
        super().__init__(key, config)

    async def text_to_image(
        self,
        prompt: str,
        seed: Optional[int] = None,
        model: str = "flux.2-klein-4b",
    ) -> str:
        """Generate an image from a text prompt. Returns local file path.

        Args:
            prompt: Text description of the image to generate
            seed: Random seed (None = server default)
            model: FLUX variant (flux.1-dev, flux.1-schnell, ...)
        """
        # NOTE: the endpoint rejects mode/width/height/steps/seed for
        # flux.2-klein-4b (HTTP 422) - only 'prompt' is accepted.
        payload: Dict[str, Any] = {"prompt": prompt}
        if seed is not None:
            payload["seed"] = seed

        endpoint = f"black-forest-labs/{model}"
        result = await self.post(endpoint, payload)
        return await self._save_image_result(result)

    async def image_to_image(
        self,
        image_path: str,
        prompt: str,
        seed: Optional[int] = None,
        model: str = "flux.2-klein-4b",
    ) -> str:
        """Edit an image guided by a text prompt. Returns local file path.

        Args:
            image_path: Path to the input image
            prompt: Text instruction describing the edit
            seed: Random seed (None = server default)
            model: FLUX edit-capable variant
        """
        image_data = await self._encode_image(image_path)

        payload: Dict[str, Any] = {
            "prompt": prompt,
            "image": image_data,
        }
        if seed is not None:
            payload["seed"] = seed

        endpoint = f"black-forest-labs/{model}"
        result = await self.post(endpoint, payload)
        return await self._save_image_result(result)

    async def _encode_image(self, image_path: str) -> str:
        async with aiofiles.open(image_path, "rb") as f:
            data = await f.read()
        mime_type = mimetypes.guess_type(image_path)[0] or "image/png"
        return f"data:{mime_type};base64,{base64.b64encode(data).decode()}"

    async def _save_image_result(self, result: Dict) -> str:
        output_dir = Path.home() / ".config" / "mcp-tool-commander" / "outputs" / "images"
        output_dir.mkdir(parents=True, exist_ok=True)

        # Determine image bytes first so we can pick the right extension
        img_bytes = None
        if "_binary" in result:
            img_bytes = result["_binary"]
        elif "artifacts" in result and result["artifacts"]:
            artifact = result["artifacts"][0]
            if isinstance(artifact, dict) and "base64" in artifact:
                img_bytes = base64.b64decode(artifact["base64"])
            elif isinstance(artifact, str):
                img_bytes = base64.b64decode(artifact)
        elif "base64" in result:
            img_bytes = base64.b64decode(result["base64"])

        ext = "png"
        if img_bytes:
            if img_bytes[:2] == b"\xff\xd8":
                ext = "jpg"
            elif img_bytes[:8] == b"\x89PNG\r\n\x1a\n":
                ext = "png"
            elif img_bytes[:4] == b"RIFF":
                ext = "webp"

        filename = f"flux3_{uuid.uuid4().hex[:8]}.{ext}"
        output_path = output_dir / filename

        if "_binary" in result:
            async with aiofiles.open(output_path, "wb") as f:
                await f.write(result["_binary"])
        elif "artifacts" in result and result["artifacts"]:
            artifact = result["artifacts"][0]
            if isinstance(artifact, dict) and "base64" in artifact:
                async with aiofiles.open(output_path, "wb") as f:
                    await f.write(base64.b64decode(artifact["base64"]))
            elif isinstance(artifact, dict) and "url" in artifact:
                async with self._get_session() as session:
                    async with session.get(artifact["url"]) as resp:
                        async with aiofiles.open(output_path, "wb") as f:
                            await f.write(await resp.read())
            elif isinstance(artifact, str):
                async with aiofiles.open(output_path, "wb") as f:
                    await f.write(base64.b64decode(artifact))
        elif "base64" in result:
            async with aiofiles.open(output_path, "wb") as f:
                await f.write(base64.b64decode(result["base64"]))
        elif "url" in result:
            async with self._get_session() as session:
                async with session.get(result["url"]) as resp:
                    async with aiofiles.open(output_path, "wb") as f:
                        await f.write(await resp.read())
        else:
            raise Exception(f"Unexpected response format: {result.keys()}")

        return str(output_path)

# gRPC endpoint for hosted NVCF functions (Riva NIMs are gRPC-only)
NVCF_GRPC_URI = os.environ.get("NVCF_GRPC_URI", "grpc.nvcf.nvidia.com:443")

# Cache of discovered function ids: name -> id
_function_id_cache: Dict[str, str] = {}

# Language codes that Riva expects as BCP-47
_LANG_MAP = {
    "en": "en-US", "es": "es-US", "fr": "fr-FR", "de": "de-DE", "hi": "hi-IN",
    "ja": "ja-JP", "ko": "ko-KR", "zh": "zh-CN", "ar": "ar-XA", "pt": "pt-BR",
    "ru": "ru-RU", "it": "it-IT", "vi": "vi-VN", "pl": "pl-PL", "nl": "nl-NL",
    "sv": "sv-SE", "tr": "tr-TR", "da": "da-DK", "fi": "fi-FI", "nb": "nb-NO",
    "el": "el-GR", "he": "he-IL", "ms": "ms-MY", "sw": "sw-KE",
}


def _normalize_language(language: str) -> str:
    """Turn 'en' into 'en-US' etc. Pass through values that already have a region."""
    if not language:
        return "en-US"
    if "-" in language or "_" in language:
        return language.replace("_", "-")
    return _LANG_MAP.get(language.lower(), language)


async def _discover_function_id(api_key: str, name_contains: str, fallback: Optional[str] = None) -> str:
    """Find the NVCF function id whose name contains `name_contains`.

    Falls back to `fallback` (e.g. an env var) or a clear error.
    """
    key = name_contains.lower()
    if key in _function_id_cache:
        return _function_id_cache[key]

    try:
        async with aiohttp.ClientSession(
            timeout=aiohttp.ClientTimeout(total=30),
            headers={"Authorization": f"Bearer {api_key}", "Accept": "application/json"},
        ) as session:
            async with session.get("https://api.nvcf.nvidia.com/v2/nvcf/functions") as resp:
                if resp.status == 200:
                    data = await resp.json()
                    active = [
                        fn for fn in data.get("functions", [])
                        if key in fn.get("name", "").lower() and fn.get("status") == "ACTIVE"
                    ]
                    if active:
                        fn_id = active[0]["id"]
                        _function_id_cache[key] = fn_id
                        return fn_id
    except Exception:
        pass

    if fallback:
        _function_id_cache[key] = fallback
        return fallback
    raise Exception(
        f"Could not find an ACTIVE NVCF function matching '{name_contains}'. "
        "Set the corresponding *_FUNCTION_ID env var explicitly."
    )


class ChatterboxTTSClient(NVIDIAClient):
    """Client for NVIDIA CHATTERBOX Text-to-Speech (hosted NVCF function).

    The hosted speech functions are gRPC-only. This client uses the Riva
    Python client against grpc.nvcf.nvidia.com:443 with the function-id and
    authorization metadata (see
    https://build.nvidia.com/resembleai/chatterbox-multilingual-tts).

    Requires: pip install nvidia-riva-client
    """

    def __init__(self, api_key: Optional[str] = None, config: Optional[NVIDIAConfig] = None):
        key = api_key or os.environ.get("CHATTERBOX_TTS_MODEL_NVIDIA_API_KEY") or os.environ.get("NVIDIA_API_KEY") or ""
        super().__init__(key, config)
        self.function_id = os.environ.get("CHATTERBOX_TTS_FUNCTION_ID")

    async def text_to_speech(
        self,
        text: str,
        voice: str = "Chatterbox-Multilingual.en-US.Male",
        language: str = "en-US",
        speed: float = 1.0,
        output_format: str = "wav",
    ) -> str:
        """Synthesize speech from text. Returns local file path."""
        loop = asyncio.get_event_loop()
        return await loop.run_in_executor(None, self._synthesize_sync, text, voice, language, output_format)

    def _synthesize_sync(self, text: str, voice: str, language: str, output_format: str) -> str:
        try:
            import riva.client
        except ImportError:
            raise Exception(
                "nvidia-riva-client is not installed. Run: pip install nvidia-riva-client"
            )

        fn_id = asyncio_run(_discover_function_id(self.api_key, "chatterbox", self.function_id))
        language = _normalize_language(language)
        if not voice or voice == "default":
            voice = f"Chatterbox-Multilingual.{language}.Male"

        auth = riva.client.Auth(
            uri=NVCF_GRPC_URI,
            use_ssl=True,
            metadata_args=[["function-id", fn_id], ["authorization", f"Bearer {self.api_key}"]],
        )
        tts = riva.client.SpeechSynthesisService(auth)
        resp = tts.synthesize(
            text=text,
            language_code=language,
            voice_name=voice,
            sample_rate_hz=24000,
            encoding=riva.client.AudioEncoding.LINEAR_PCM,
        )

        import wave
        output_dir = Path.home() / ".config" / "mcp-tool-commander" / "outputs" / "audio"
        output_dir.mkdir(parents=True, exist_ok=True)
        output_path = output_dir / f"chatterbox_{uuid.uuid4().hex[:8]}.{output_format}"
        with wave.open(str(output_path), "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(24000)
            w.writeframes(resp.audio)
        return str(output_path)


class WhisperSTTClient(NVIDIAClient):
    """Client for NVIDIA WHISPER Large v3 Speech-to-Text (hosted NVCF function).

    gRPC-only, via the Riva Python client. Requires: pip install nvidia-riva-client
    """

    def __init__(self, api_key: Optional[str] = None, config: Optional[NVIDIAConfig] = None):
        key = api_key or os.environ.get("WHISPER_LARGE_3_STT_MODEL_NVIDIA_API_KEY") or os.environ.get("NVIDIA_API_KEY") or ""
        super().__init__(key, config)
        self.function_id = os.environ.get("WHISPER_STT_FUNCTION_ID")

    async def transcribe(
        self,
        audio_path: str,
        language: str = "en-US",
        timestamps: bool = True,
        word_timestamps: bool = False,
    ) -> Dict[str, Any]:
        """Transcribe an audio file. Returns a dict with text/segments."""
        loop = asyncio.get_event_loop()
        return await loop.run_in_executor(None, self._transcribe_sync, audio_path, language)

    def _transcribe_sync(self, audio_path: str, language: str) -> Dict[str, Any]:
        try:
            import riva.client
        except ImportError:
            raise Exception(
                "nvidia-riva-client is not installed. Run: pip install nvidia-riva-client"
            )

        fn_id = asyncio_run(_discover_function_id(self.api_key, "whisper", self.function_id))
        language = _normalize_language(language)

        # Read the audio as raw PCM if it is WAV, else send file bytes
        import wave
        try:
            with wave.open(audio_path, "rb") as w:
                audio = w.readframes(w.getnframes())
                sample_rate = w.getframerate()
            encoding = riva.client.AudioEncoding.LINEAR_PCM
        except wave.Error:
            with open(audio_path, "rb") as f:
                audio = f.read()
            sample_rate = 16000
            encoding = riva.client.AudioEncoding.ENCODED_AUDIO_OPUS

        auth = riva.client.Auth(
            uri=NVCF_GRPC_URI,
            use_ssl=True,
            metadata_args=[["function-id", fn_id], ["authorization", f"Bearer {self.api_key}"]],
        )
        asr = riva.client.ASRService(auth)
        config = riva.client.RecognitionConfig(
            language_code=language,
            max_alternatives=1,
            enable_automatic_punctuation=True,
            encoding=encoding,
            sample_rate_hertz=sample_rate,
        )
        resp = asr.offline_recognize(audio, config)
        result = resp.results[0] if resp.results else None
        return {
            "text": result.alternatives[0].transcript if result else "",
            "language": language,
            "segments": [
                {
                    "text": alt.transcript,
                    "confidence": alt.confidence,
                }
                for r in resp.results for alt in r.alternatives
            ],
            "duration": 0,
        }


def asyncio_run(coro):
    """Run a coroutine from sync code (safe inside an executor thread)."""
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()

# Factory function
def get_client(model_name: str) -> NVIDIAClient:
    """Get client instance for model name."""
    clients = {
        "trillis3d": Trillis3DClient,
        "trillis": Trillis3DClient,
        "flux3": Flux3Client,
        "flux": Flux3Client,
        "chatterbox": ChatterboxTTSClient,
        "tts": ChatterboxTTSClient,
        "whisper": WhisperSTTClient,
        "stt": WhisperSTTClient,
    }
    client_class = clients.get(model_name.lower())
    if not client_class:
        raise ValueError(f"Unknown model: {model_name}. Available: {list(clients.keys())}")
    return client_class()


# Convenience functions for direct use
async def run_nvidia_ai_task(
    model: str,
    operation: str,
    params: Dict[str, Any],
) -> Dict[str, Any]:
    """Run NVIDIA AI task directly (for background task execution)."""
    client = get_client(model)
    try:
        method = getattr(client, operation)
        result = await method(**params)
        return {"success": True, "result": result}
    except Exception as e:
        return {"success": False, "error": str(e)}
    finally:
        await client.close()