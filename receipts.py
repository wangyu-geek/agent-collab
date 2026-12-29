"""Best-effort evidence adapter for local Codex conversations.

Reads only the rollout for the exact addressed session and recognizes a peer
envelope plus its turn ID. Never returns unrelated messages or model content.
Unknown formats, missing files, or truncated history remain unknown.
"""
import json
import os
from pathlib import Path
import re
import threading
import uuid
import time

import runtime

MAX_BYTES = 2 * 1024 * 1024
MARKER = "[Agent Collab peer message]\n"
LOCK = threading.Lock()
PATH_CACHE = {}
SCAN_CACHE = {}


def log_path(session):
    root = Path(os.environ.get("CODEX_HOME", str(Path.home()/".codex"))).expanduser().resolve() / "sessions"
    key = (str(root), session)
    cached = PATH_CACHE.get(key)
    if cached and cached[0] and cached[0].is_file():
        return cached[0]
    if cached and time.monotonic() - cached[1] < 10:
        return None
    try:
        matches = [p for p in root.rglob(f"*-{session}.jsonl") if p.is_file()
                   and not p.is_symlink() and p.resolve().is_relative_to(root.resolve())] if root.is_dir() else []
    except OSError:
        matches = []
    path = matches[0] if len(matches) == 1 else None
    if len(PATH_CACHE) >= 512:
        PATH_CACHE.clear()
    PATH_CACHE[key] = (path, time.monotonic())
    return path


def events(path):
    try:
        with path.open("rb") as f:
            size = path.stat().st_size
            offset = max(0, size-MAX_BYTES)
            f.seek(offset)
            if offset:
                f.readline()
            data = f.read(MAX_BYTES)
        lines = data.splitlines()
        if data and not data.endswith(b"\n"):
            lines = lines[:-1]
        for line in lines:
            # Restrict parsing to transport events, not agent messages.
            try:
                e = json.loads(line)
                if isinstance(e, dict) and e.get("type") == "event_msg":
                    yield e
            except (ValueError, UnicodeError):
                continue
    except OSError:
        return


def matching_input(payload, state):
    if payload.get("type") != "item_completed" or payload.get("thread_id") != state["recipient"]["session"]:
        return False
    item = payload.get("item") or {}
    if not isinstance(item, dict) or item.get("type") != "UserMessage":
        return False
    content = item.get("content")
    if not isinstance(content, list):
        return False
    for block in content:
        if not isinstance(block, dict):
            continue
        text = block.get("text")
        if not isinstance(text, str) or not text.startswith(MARKER):
            continue
        try:
            meta = json.loads(text[len(MARKER):].split("\n", 1)[0])
        except (ValueError, IndexError):
            continue
        if not isinstance(meta, dict):
            continue
        recipient, sender = meta.get("recipient"), meta.get("sender")
        if not isinstance(recipient, dict) or not isinstance(sender, dict):
            continue
        if (meta.get("id") == state["id"] and meta.get("conversation_id") == state["conversation_id"]
                and recipient.get("session") == state["recipient"]["session"]
                and sender.get("agent") == state["sender"]["agent"]):
            return True
    return False


def observe(state, folder):
    target = state.get("recipient") or {}
    if os.environ.get("AGENT_COLLAB_CODEX_OBSERVE") == "0" or target.get("agent") != "codex" or state.get("status") != "queued":
        return {}
    session = target.get("session")
    try:
        if str(uuid.UUID(session)) != session:
            return {}
    except (TypeError, ValueError, AttributeError):
        return {}
    meta_file = folder / "observed-receipt.json"
    with LOCK:
        try:
            previous = json.loads(meta_file.read_text(encoding="utf-8"))
            if previous.get("message_id") != state["id"] or previous.get("session") != session:
                previous = {}
        except (OSError, ValueError, AttributeError):
            previous = {}
        if previous.get("handled_at"):
            return previous
        path = log_path(session)
        if not path:
            return previous
        try:
            stat = path.stat()
        except OSError:
            return previous
        key = (str(path), state["id"])
        marker = (stat.st_mtime_ns, stat.st_size)
        if SCAN_CACHE.get(key) == marker:
            return previous
        if len(SCAN_CACHE) >= 1024:
            SCAN_CACHE.clear()
        SCAN_CACHE[key] = marker
        result = dict(previous)
        turn = result.get("turn_id")
        for e in events(path):
            payload = e.get("payload") or {}
            if not isinstance(payload, dict):
                continue
            if not turn and matching_input(payload, state) and isinstance(payload.get("turn_id"), str):
                turn = payload["turn_id"]
                result = {"message_id": state["id"], "session": session, "turn_id": turn,
                          "received_at": e.get("timestamp") or runtime.now(), "source": "local_codex_turn"}
            if turn and payload.get("turn_id") == turn and payload.get("type") == "task_complete":
                result["handled_at"] = e.get("timestamp") or runtime.now()
                break
        if result and result != previous:
            try:
                runtime.atomic_json(meta_file, result)
            except OSError:
                pass
        return result
