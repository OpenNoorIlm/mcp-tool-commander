"""
Agent system for MCP Tool Commander.

A registry of named agents that can:
- receive messages (from the user, the lead agent, or other agents)
- use any Commander tool (injected by server.py via set_tool_executor)
- send messages to other agents or to the lead agent
- be listed, filtered, stopped or removed

Each agent's turn is a loop driven by the two SubQ models:
- SubQ Snap  (decision model) decides the next action / whether it is done
- SubQ Savant (text model)    writes replies and tool-call JSON

State is persisted to ~/.config/mcp-tool-commander/agents.json.
"""
import atexit
import json
import os
import threading
import time
import uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from subq_ai import SubQClient, SubQError

CONFIG_DIR = Path.home() / ".config" / "mcp-tool-commander"
PERSISTENCE_FILE = CONFIG_DIR / "agents.json"
SAVE_THROTTLE_SECONDS = 1.0
MAX_HISTORY = 200
MAX_INBOX = 100
MAX_STEPS = int(os.environ.get("AGENT_MAX_STEPS", "6"))
MAX_ROUNDS = int(os.environ.get("AGENT_MAX_ROUNDS", "12"))

# Tools an agent may not call on itself (prevents runaway agent trees)
AGENT_BLOCKED_TOOLS = {
    "create_agent",
    "remove_agent",
    "stop_agent",
    "set_lead_agent",
    "agent_broadcast",
    "run_agent_turn",
}

_LOCK = threading.RLock()
_agents: Dict[str, "Agent"] = {}
_lead_id: Optional[str] = None
_last_save_time = 0.0
_tool_executor: Optional[Callable[[str, Dict[str, Any]], str]] = None
_tools_describer: Optional[Callable[[], List[Dict[str, str]]]] = None


# --------------------------------------------------------------------------
# Data model
# --------------------------------------------------------------------------

@dataclass
class Message:
    id: str
    sender: str          # "user", "lead", or agent name/id
    sender_id: str
    content: str
    kind: str = "user"   # user | agent | report | tool | system
    created_at: float = field(default_factory=time.time)
    read: bool = False

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class Agent:
    id: str
    name: str
    role: str = "worker"
    instructions: str = ""
    model: str = ""
    is_lead: bool = False
    parent_id: Optional[str] = None
    status: str = "idle"          # idle | working | waiting | error | stopped | removed
    created_at: float = field(default_factory=time.time)
    updated_at: float = field(default_factory=time.time)
    last_reply: str = ""
    last_error: str = ""
    turns: int = 0
    inbox: List[dict] = field(default_factory=list)
    history: List[dict] = field(default_factory=list)
    meta: dict = field(default_factory=dict)

    # runtime-only
    _thread: Optional[threading.Thread] = field(default=None, repr=False)
    _wake: threading.Event = field(default_factory=threading.Event, repr=False)
    _stop: bool = field(default=False, repr=False)
    _busy: bool = field(default=False, repr=False)

    def to_dict(self, include_messages: bool = True) -> dict:
        d = {
            "agent_id": self.id,
            "name": self.name,
            "role": self.role,
            "instructions": self.instructions,
            "model": self.model,
            "is_lead": self.is_lead,
            "parent_id": self.parent_id,
            "status": self.status,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "last_reply": self.last_reply,
            "last_error": self.last_error,
            "turns": self.turns,
            "inbox_count": len(self.inbox),
            "unread_count": sum(1 for m in self.inbox if not m.get("read")),
            "meta": self.meta,
        }
        if include_messages:
            d["inbox"] = self.inbox[-MAX_INBOX:]
            d["history"] = self.history[-MAX_HISTORY:]
        return d

    @classmethod
    def from_dict(cls, data: dict) -> "Agent":
        return cls(
            id=data["agent_id"],
            name=data["name"],
            role=data.get("role", "worker"),
            instructions=data.get("instructions", ""),
            model=data.get("model", ""),
            is_lead=data.get("is_lead", False),
            parent_id=data.get("parent_id"),
            status=data.get("status", "idle") if data.get("status") not in ("working", "waiting") else "idle",
            created_at=data.get("created_at", time.time()),
            updated_at=data.get("updated_at", time.time()),
            last_reply=data.get("last_reply", ""),
            last_error=data.get("last_error", ""),
            turns=data.get("turns", 0),
            inbox=data.get("inbox", [])[-MAX_INBOX:],
            history=data.get("history", [])[-MAX_HISTORY:],
            meta=data.get("meta", {}),
        )


# --------------------------------------------------------------------------
# Persistence
# --------------------------------------------------------------------------

def _save(force: bool = False) -> None:
    global _last_save_time
    now = time.time()
    if not force and now - _last_save_time < SAVE_THROTTLE_SECONDS:
        return
    _last_save_time = now
    try:
        CONFIG_DIR.mkdir(parents=True, exist_ok=True)
        with _LOCK:
            data = {
                "lead_id": _lead_id,
                "agents": [a.to_dict() for a in _agents.values() if a.status != "removed"],
            }
        PERSISTENCE_FILE.write_text(json.dumps(data, indent=2))
    except Exception:
        pass


def _load() -> None:
    global _lead_id
    if not PERSISTENCE_FILE.exists():
        return
    try:
        data = json.loads(PERSISTENCE_FILE.read_text())
        with _LOCK:
            for item in data.get("agents", []):
                agent = Agent.from_dict(item)
                _agents[agent.id] = agent
            _lead_id = data.get("lead_id")
    except Exception:
        pass


_load()
atexit.register(lambda: _save(force=True))


# --------------------------------------------------------------------------
# Configuration hooks (used by server.py)
# --------------------------------------------------------------------------

def set_tool_executor(fn: Callable[[str, Dict[str, Any]], str]) -> None:
    """Register the callable agents use to invoke Commander tools."""
    global _tool_executor
    _tool_executor = fn


def set_tools_describer(fn: Callable[[], List[Dict[str, str]]]) -> None:
    """Register a callable returning [{'name':..., 'description':...}]."""
    global _tools_describer
    _tools_describer = fn


def _get_tools() -> List[Dict[str, str]]:
    if _tools_describer:
        try:
            return _tools_describer()
        except Exception:
            return []
    return []


# --------------------------------------------------------------------------
# Registry operations
# --------------------------------------------------------------------------

def _new_id() -> str:
    return uuid.uuid4().hex[:8]


def create_agent(
    name: str,
    instructions: str = "",
    role: str = "worker",
    is_lead: bool = False,
    parent_id: Optional[str] = None,
    model: str = "",
) -> Agent:
    global _lead_id
    with _LOCK:
        for a in _agents.values():
            if a.name.lower() == name.lower() and a.status != "removed":
                raise ValueError(f"Agent with name '{name}' already exists ({a.id})")

        agent = Agent(
            id=_new_id(),
            name=name,
            role=role,
            instructions=instructions,
            model=model,
            is_lead=is_lead,
            parent_id=parent_id,
        )
        _agents[agent.id] = agent
        if is_lead or _lead_id is None:
            _lead_id = agent.id
            agent.is_lead = True
    _save(force=True)
    return agent


def get_agent(agent_id: str) -> Optional[Agent]:
    with _LOCK:
        agent = _agents.get(agent_id)
        if agent is None:
            for a in _agents.values():
                if a.name.lower() == agent_id.lower():
                    return a
        return agent


def get_lead_agent(auto_create: bool = True) -> Optional[Agent]:
    global _lead_id
    with _LOCK:
        if _lead_id and _lead_id in _agents and _agents[_lead_id].status != "removed":
            return _agents[_lead_id]
    if auto_create:
        return create_agent("Lead", instructions="You are the lead agent coordinating the team.", is_lead=True)
    return None


def set_lead_agent(agent_id: str) -> Agent:
    global _lead_id
    agent = get_agent(agent_id)
    if not agent:
        raise ValueError(f"Agent not found: {agent_id}")
    with _LOCK:
        for a in _agents.values():
            a.is_lead = False
        agent.is_lead = True
        _lead_id = agent.id
    _save(force=True)
    return agent


def list_agents(
    status: Optional[str] = None,
    role: Optional[str] = None,
    name_contains: Optional[str] = None,
    is_lead: Optional[bool] = None,
    parent_id: Optional[str] = None,
    limit: int = 100,
) -> List[Agent]:
    with _LOCK:
        agents = [a for a in _agents.values() if a.status != "removed"]
    if status:
        agents = [a for a in agents if a.status == status]
    if role:
        agents = [a for a in agents if a.role == role]
    if name_contains:
        needle = name_contains.lower()
        agents = [a for a in agents if needle in a.name.lower()]
    if is_lead is not None:
        agents = [a for a in agents if a.is_lead == is_lead]
    if parent_id:
        agents = [a for a in agents if a.parent_id == parent_id]
    agents.sort(key=lambda a: a.created_at)
    return agents[:limit]


def remove_agent(agent_id: str, force: bool = False) -> bool:
    agent = get_agent(agent_id)
    if not agent:
        return False
    if agent.status == "working" and not force:
        raise ValueError(f"Agent {agent.name} is working; use force=True or stop_agent first")
    agent._stop = True
    agent._wake.set()
    with _LOCK:
        global _lead_id
        agent.status = "removed"
        _agents.pop(agent.id, None)
        if _lead_id == agent.id:
            _lead_id = None
    _save(force=True)
    return True


def stop_agent(agent_id: str) -> Agent:
    agent = get_agent(agent_id)
    if not agent:
        raise ValueError(f"Agent not found: {agent_id}")
    agent._stop = True
    agent._wake.set()
    agent.status = "stopped"
    _save()
    return agent


# --------------------------------------------------------------------------
# Messaging
# --------------------------------------------------------------------------

def _append_message(agent: Agent, msg: Message) -> None:
    with _LOCK:
        agent.inbox.append(msg.to_dict())
        if len(agent.inbox) > MAX_INBOX:
            del agent.inbox[: len(agent.inbox) - MAX_INBOX]
        agent.updated_at = time.time()
    _save()


def send_message(
    agent_id: str,
    content: str,
    sender: str = "user",
    sender_id: str = "user",
    kind: str = "user",
    wake: bool = True,
) -> Agent:
    agent = get_agent(agent_id)
    if not agent:
        raise ValueError(f"Agent not found: {agent_id}")
    if agent.status == "removed":
        raise ValueError(f"Agent {agent.name} has been removed")
    msg = Message(id=_new_id(), sender=sender, sender_id=sender_id, content=content, kind=kind)
    _append_message(agent, msg)
    if wake:
        _ensure_runtime(agent)
        agent._wake.set()
    return agent


def send_to_lead(content: str, sender: str = "user", sender_id: str = "user", kind: str = "user") -> Agent:
    lead = get_lead_agent()
    return send_message(lead.id, content, sender=sender, sender_id=sender_id, kind=kind)


def broadcast(content: str, sender: str = "user", sender_id: str = "user") -> int:
    count = 0
    for agent in list_agents():
        try:
            send_message(agent.id, content, sender=sender, sender_id=sender_id, kind="agent")
            count += 1
        except Exception:
            continue
    return count


def get_messages(agent_id: str, unread_only: bool = False, limit: int = 50) -> List[dict]:
    agent = get_agent(agent_id)
    if not agent:
        raise ValueError(f"Agent not found: {agent_id}")
    msgs = agent.inbox
    if unread_only:
        msgs = [m for m in msgs if not m.get("read")]
    return msgs[-limit:]


def wait_for_agent(agent_id: str, timeout: float = 60.0, poll: float = 0.25) -> Optional[Agent]:
    agent = get_agent(agent_id)
    if not agent:
        return None
    deadline = time.time() + timeout
    while time.time() < deadline:
        if agent.status in ("idle", "error", "stopped") and not agent._busy:
            return agent
        time.sleep(poll)
    return agent


# --------------------------------------------------------------------------
# Runtime - one worker thread per agent
# --------------------------------------------------------------------------

def _ensure_runtime(agent: Agent) -> None:
    with _LOCK:
        if agent._thread and agent._thread.is_alive():
            return
        agent._stop = False
        t = threading.Thread(target=_agent_loop, args=(agent.id,), daemon=True, name=f"agent-{agent.name}")
        agent._thread = t
        t.start()


def _agent_loop(agent_id: str) -> None:
    while True:
        agent = _agents.get(agent_id)
        if agent is None or agent._stop:
            return
        agent._wake.wait(timeout=1.0)
        if agent._stop or agent_id not in _agents:
            return
        agent._wake.clear()
        unread = [m for m in agent.inbox if not m.get("read")]
        if not unread:
            continue
        try:
            _run_turn(agent, unread)
        except Exception as e:  # never let a turn kill the loop
            agent.status = "error"
            agent.last_error = str(e)
            _save()
        # drain any messages that arrived while busy in the next iteration
        if not any(not m.get("read") for m in agent.inbox):
            agent.status = "idle"
            _save()


def _run_turn(agent: Agent, unread: List[dict]) -> None:
    client = SubQClient()
    if agent.model:
        client.text_model = agent.model

    agent._busy = True
    agent.status = "working"
    agent.turns += 1
    _save()

    # Build the working context
    transcript = "\n".join(f"[{m['kind']} from {m['sender']}] {m['content']}" for m in unread)
    tools = _get_tools()
    tools_block = "\n".join(f"- {t['name']}: {(t.get('description') or '')[:110]}" for t in tools)

    system_prompt = (
        f"You are agent '{agent.name}' (role: {agent.role}) inside MCP Tool Commander.\n"
        f"{agent.instructions}\n\n"
        "You can use Commander tools to accomplish tasks. Available tools:\n"
        f"{tools_block}\n\n"
        "Reply concisely. When you use a tool, wait for its result before deciding again."
    )

    reply = ""
    steps = 0
    try:
        for step in range(MAX_STEPS):
            steps += 1
            # 1) Decision model decides what to do next / whether done
            decision_state = (
                f"Task context:\n{transcript}\n\nWork so far:\n"
                + ("\n".join(agent.history[-8:]) or "(nothing yet)")
            )
            answers = client.decide(
                state=decision_state,
                questions={
                    "complete": {
                        "type": "noul",
                        "instructions": "Is the task complete, or is a final answer ready to be given?",
                    },
                    "action": {
                        "type": "choice",
                        "instructions": "What should the agent do next?",
                        "criteria": {
                            "use_tool": "Call a Commander tool to gather information or perform an action",
                            "reply": "Write a reply / final answer to the message",
                            "delegate": "Forward part of the work to another agent",
                            "finish": "Nothing left to do",
                        },
                    },
                },
            )
            complete = (answers.get("complete") or {}).get("noul", 0)
            action = (answers.get("action") or {}).get("choice", "reply")

            if action == "finish" or complete >= 0.85:
                break

            # 2) Act
            if action == "use_tool" and _tool_executor:
                call = _ask_tool_call(client, system_prompt, transcript, agent)
                if call and call.get("tool"):
                    tool_name = call["tool"]
                    tool_args = call.get("arguments") or {}
                    if tool_name in AGENT_BLOCKED_TOOLS:
                        result = f"ERROR: agents may not call '{tool_name}'"
                    else:
                        # never let an agent block waiting on another agent
                        if "wait" in tool_args:
                            tool_args["wait"] = False
                        try:
                            result = _tool_executor(tool_name, tool_args)
                        except Exception as e:
                            result = f"ERROR calling {tool_name}: {e}"
                    result = str(result)
                    if len(result) > 4000:
                        result = result[:4000] + "\n... [truncated]"
                    agent.history.append(f"TOOL {tool_name}({json.dumps(tool_args)[:200]}) -> {result[:300]}")
                    transcript += f"\n[you called {tool_name}] result: {result}"

            elif action == "delegate":
                target = _ask_delegation(client, transcript, agent)
                if target:
                    name, message = target.get("agent"), target.get("message")
                    dest = None
                    for a in list_agents():
                        if a.id == name or a.name.lower() == str(name).lower():
                            dest = a
                            break
                    if dest:
                        send_message(dest.id, message, sender=agent.name, sender_id=agent.id, kind="agent")
                        agent.history.append(f"DELEGATED to {dest.name}: {message[:200]}")
                        transcript += f"\n[you delegated to {dest.name}] {message}"
                    else:
                        agent.history.append(f"DELEGATION FAILED - no agent named {name}")

            else:  # reply
                reply = _ask_reply(client, system_prompt, transcript) or reply
                agent.history.append(f"REPLY: {reply[:300]}")
                transcript += f"\n[you replied] {reply}"
                break

        # 3) Ensure there's a final answer
        if not reply:
            reply = _ask_reply(client, system_prompt, transcript) or "(no reply)"

    finally:
        agent.last_reply = reply
        if agent.status not in ("stopped", "removed"):
            agent.status = "idle"
        agent._busy = False
        agent.updated_at = time.time()
        with _LOCK:
            agent.history.append(f"TURN done in {steps} step(s)")
            if len(agent.history) > MAX_HISTORY:
                del agent.history[: len(agent.history) - MAX_HISTORY]
            # Mark the processed messages read only once the turn is done
            processed = {m["id"] for m in unread}
            for m in agent.inbox:
                if m["id"] in processed:
                    m["read"] = True
        _save()

        # Report to the lead (without waking it, to avoid agent ping-pong loops)
        lead = get_lead_agent(auto_create=False)
        if lead and lead.id != agent.id:
            report = Message(
                id=_new_id(),
                sender=agent.name,
                sender_id=agent.id,
                content=reply[:2000],
                kind="report",
            )
            _append_message(lead, report)


# --------------------------------------------------------------------------
# LLM helpers
# --------------------------------------------------------------------------

def _ask_tool_call(client: SubQClient, system: str, transcript: str, agent: Agent) -> Optional[dict]:
    tools = [t["name"] for t in _get_tools() if t["name"] not in AGENT_BLOCKED_TOOLS]
    prompt = (
        f"{transcript}\n\n"
        "Pick ONE tool to call next, or none. Available tools:\n"
        + "\n".join(f"- {t}" for t in tools)
        + "\n\nRespond with ONLY JSON: {\"tool\": \"<name>\", \"arguments\": {...}} "
        "or {\"tool\": null} if no tool is needed."
    )
    msg = client.generate_text(
        [{"role": "system", "content": system}, {"role": "user", "content": prompt}],
        max_tokens=800,
        reasoning_effort="low",
    )
    return _extract_json(msg.get("content") or "")


def _ask_delegation(client: SubQClient, transcript: str, agent: Agent) -> Optional[dict]:
    others = [a.name for a in list_agents() if a.id != agent.id]
    if not others:
        return None
    prompt = (
        f"{transcript}\n\n"
        f"You are {agent.name}. Other agents: {', '.join(others)}.\n"
        "Write a delegation. Respond with ONLY JSON: {\"agent\": \"<name>\", \"message\": \"<task>\"}."
    )
    msg = client.generate_text(
        [{"role": "user", "content": prompt}],
        max_tokens=500,
        reasoning_effort="low",
    )
    return _extract_json(msg.get("content") or "")


def _ask_reply(client: SubQClient, system: str, transcript: str) -> str:
    prompt = (
        f"{transcript}\n\n"
        "Write the final reply now. Be concise and include concrete results "
        "(file paths, numbers, errors) if any tool was used."
    )
    msg = client.generate_text(
        [{"role": "system", "content": system}, {"role": "user", "content": prompt}],
        max_tokens=2000,
        reasoning_effort="low",
    )
    return (msg.get("content") or "").strip()


def _extract_json(text: str) -> Optional[dict]:
    """Extract the first JSON object from a model reply."""
    text = text.strip()
    if text.startswith("```"):
        text = text.strip("`")
        if text.lower().startswith("json"):
            text = text[4:]
    start = text.find("{")
    depth = 0
    for i in range(start, len(text)):
        if text[i] == "{":
            depth += 1
        elif text[i] == "}":
            depth -= 1
            if depth == 0:
                try:
                    return json.loads(text[start : i + 1])
                except json.JSONDecodeError:
                    return None
    return None


# --------------------------------------------------------------------------
# Background-task integration
# --------------------------------------------------------------------------

def run_agent_turn_task(agent_id: str, timeout: float = 300.0) -> str:
    """Run one agent turn synchronously (used by the background task system).

    Wakes the agent's runtime and waits for its turn to finish, so a turn is
    never processed twice concurrently.
    """
    agent = get_agent(agent_id)
    if not agent:
        return f"ERROR: agent not found: {agent_id}"
    if not any(not m.get("read") for m in agent.inbox):
        return f"ERROR: agent {agent.name} has no unread messages to process"

    turns_before = agent.turns
    _ensure_runtime(agent)
    agent._wake.set()

    deadline = time.time() + timeout
    while time.time() < deadline:
        if agent.turns > turns_before and not agent._busy:
            if agent.status == "error":
                return f"ERROR: agent {agent.name} failed: {agent.last_error}"
            return f"Agent {agent.name} replied: {agent.last_reply[:2000]}"
        time.sleep(0.25)
    return f"ERROR: agent {agent.name} turn did not finish within {timeout}s"


# --------------------------------------------------------------------------
# Stats
# --------------------------------------------------------------------------

def get_stats() -> dict:
    agents = list_agents()
    return {
        "total_agents": len(agents),
        "lead": next((a.name for a in agents if a.is_lead), None),
        "by_status": {
            s: sum(1 for a in agents if a.status == s)
            for s in {a.status for a in agents}
        },
        "total_turns": sum(a.turns for a in agents),
        "unread_messages": sum(sum(1 for m in a.inbox if not m.get("read")) for a in agents),
    }
