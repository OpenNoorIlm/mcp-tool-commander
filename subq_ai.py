"""
SubQ AI client for MCP Tool Commander.

Two models:
- Text generation  : POST /v1/chat/completions  (SubQ Savant, e.g. subq-savant-1.4)
- Decision making  : POST /v1/systemone        (SubQ Snap,  e.g. subq-snap-1.3)

Docs: https://docs.subq.ai/endpoints/chat-completions-api/
      https://docs.subq.ai/endpoints/decisions-api/

API key is read from the environment:
    SubQ_Savant_API_KEY  (as used in DoNotRead.env)  or  SUBQ_API_KEY
Optional overrides:
    SUBQ_BASE_URL        (default https://api.subq.ai/v1)
    SUBQ_TEXT_MODEL      (default subq-savant-1.4)
    SUBQ_DECISION_MODEL  (default subq-snap-1.3)
"""
import os
import json
import asyncio
from pathlib import Path
from typing import Any, Dict, List, Optional

import requests


def _load_env_file() -> None:
    env_path = Path(__file__).parent / "DoNotRead.env"
    if env_path.exists():
        with open(env_path) as f:
            for line in f:
                line = line.strip()
                if line and not line.startswith("#") and "=" in line:
                    key, value = line.split("=", 1)
                    os.environ.setdefault(key.strip(), value.strip())


_load_env_file()


def _normalize_questions(questions: Any) -> Dict[str, Any]:
    """Convert questions to the wire format the Decisions API expects.

    Accepts either a list of question dicts (each with a unique ``name``) or an
    object keyed by name. Choice ``criteria`` given as a list is converted to an
    object with null descriptions; score ``criteria`` stays a list.
    """
    if isinstance(questions, dict):
        items = questions.items()
    else:
        items = ((q["name"], q) for q in questions)

    out: Dict[str, Any] = {}
    for name, q in items:
        q = dict(q)
        q.pop("name", None)
        qtype = q.get("type")
        criteria = q.get("criteria")
        if qtype == "choice" and isinstance(criteria, list):
            q["criteria"] = {str(opt): None for opt in criteria}
        out[name] = q
    return out


class SubQError(Exception):
    """Raised when the SubQ API returns an error."""

    def __init__(self, status: int, code: str, message: str, param: Optional[str] = None):
        self.status = status
        self.code = code
        self.message = message
        self.param = param
        super().__init__(f"SubQ API error {status} [{code}]" + (f" ({param})" if param else "") + f": {message}")


class SubQClient:
    """Synchronous client for the SubQ API (safe to use from worker threads)."""

    def __init__(
        self,
        api_key: Optional[str] = None,
        base_url: Optional[str] = None,
        text_model: Optional[str] = None,
        decision_model: Optional[str] = None,
        timeout: int = 300,
    ):
        self.api_key = (
            api_key
            or os.environ.get("SubQ_Savant_API_KEY")
            or os.environ.get("SUBQ_API_KEY")
            or ""
        )
        self.base_url = (base_url or os.environ.get("SUBQ_BASE_URL") or "https://api.subq.ai/v1").rstrip("/")
        self.text_model = text_model or os.environ.get("SUBQ_TEXT_MODEL") or "subq-savant-1.4"
        self.decision_model = decision_model or os.environ.get("SUBQ_DECISION_MODEL") or "subq-snap-1.3"
        self.timeout = timeout

    # ------------------------------------------------------------------ HTTP
    def _headers(self) -> Dict[str, str]:
        if not self.api_key:
            raise SubQError(401, "invalid_api_key", "No SubQ API key configured (set SubQ_Savant_API_KEY).")
        return {
            "Authorization": f"Bearer {self.api_key}",
            "Accept": "application/json",
            "Content-Type": "application/json",
        }

    def _post(self, path: str, payload: Dict[str, Any]) -> Dict[str, Any]:
        url = f"{self.base_url}/{path.lstrip('/')}"
        try:
            resp = requests.post(url, headers=self._headers(), json=payload, timeout=self.timeout)
        except requests.RequestException as e:
            raise SubQError(0, "connection_error", str(e))

        if resp.status_code >= 400:
            code, message, param = "api_error", resp.text[:500], None
            try:
                err = resp.json().get("error") or resp.json().get("detail") or {}
                if isinstance(err, dict):
                    code = err.get("code") or err.get("error_type") or code
                    message = err.get("message") or message
                    param = err.get("param")
                elif isinstance(err, str):
                    message = err
            except Exception:
                pass
            raise SubQError(resp.status_code, code, message, param)

        return resp.json()

    # ---------------------------------------------------- Text generation
    def generate_text(
        self,
        messages: List[Dict[str, Any]],
        model: Optional[str] = None,
        max_tokens: Optional[int] = None,
        reasoning_effort: Optional[str] = None,
        tools: Optional[List[Dict[str, Any]]] = None,
        tool_choice: Optional[str] = None,
        response_format: Optional[Dict[str, Any]] = None,
        temperature: Optional[float] = None,
        stop: Optional[Any] = None,
    ) -> Dict[str, Any]:
        """Call SubQ Savant chat completions. Returns the assistant message dict.

        The returned dict has keys: content (str|None), reasoning (str|None),
        tool_calls (list|None), finish_reason (str), usage (dict).
        """
        payload: Dict[str, Any] = {"model": model or self.text_model, "messages": messages}
        if max_tokens is not None:
            payload["max_tokens"] = max_tokens
        if reasoning_effort:
            payload["reasoning_effort"] = reasoning_effort
        if tools:
            payload["tools"] = tools
        if tool_choice:
            payload["tool_choice"] = tool_choice
        if response_format:
            payload["response_format"] = response_format
        if stop:
            payload["stop"] = stop
        # temperature is fixed at 1 by the API - only send if explicitly 1
        if temperature == 1:
            payload["temperature"] = 1

        data = self._post("chat/completions", payload)
        choice = (data.get("choices") or [{}])[0]
        message = choice.get("message") or {}
        return {
            "content": message.get("content"),
            "reasoning": message.get("reasoning"),
            "tool_calls": message.get("tool_calls"),
            "finish_reason": choice.get("finish_reason"),
            "usage": data.get("usage", {}),
            "raw": data,
        }

    # ------------------------------------------------- Decision making
    def decide(
        self,
        state: Any,
        questions: List[Dict[str, Any]],
        model: Optional[str] = None,
        images: Optional[List[Dict[str, str]]] = None,
    ) -> Dict[str, Any]:
        """Call the SubQ Snap Decisions API.

        questions: 1-256 question objects, each with a unique `name`, a `type`
        ("noul" | "choice" | "score"), optional `instructions`, and type-specific
        `criteria`.

        Example:
            decide(state="...", questions=[
                {"name": "done", "type": "noul",
                 "instructions": "Is the task complete?"},
                {"name": "action", "type": "choice",
                 "instructions": "What next?",
                 "criteria": ["use_tool", "reply", "delegate", "finish"]},
            ])
        Returns the `answers` dict, e.g. {"done": {"type": "noul", "noul": 0.1}, ...}
        """
        payload: Dict[str, Any] = {
            "model": model or self.decision_model,
            "state": state,
            "questions": _normalize_questions(questions),
        }
        if images:
            payload["images"] = images
        data = self._post("systemone", payload)
        return data.get("answers", {})

    # ------------------------------------------------- convenience helpers
    def simple_decide(self, state: str, question: str, options: List[str]) -> str:
        """Pick one option for a question, returns the chosen option string."""
        answers = self.decide(
            state=state,
            questions=[{
                "name": "choice",
                "type": "choice",
                "instructions": question,
                "criteria": options,
            }],
        )
        return (answers.get("choice") or {}).get("choice") or options[0]

    def ask_text(self, prompt: str, system: Optional[str] = None, max_tokens: Optional[int] = None) -> str:
        """One-shot text generation helper."""
        messages: List[Dict[str, Any]] = []
        if system:
            messages.append({"role": "system", "content": system})
        messages.append({"role": "user", "content": prompt})
        return self.generate_text(messages, max_tokens=max_tokens).get("content") or ""


# ---------------------------------------------------------------- async wrappers
async def agenerate_text(*args, **kwargs) -> Dict[str, Any]:
    return await asyncio.to_thread(SubQClient().generate_text, *args, **kwargs)


async def adecide(*args, **kwargs) -> Dict[str, Any]:
    return await asyncio.to_thread(SubQClient().decide, *args, **kwargs)
