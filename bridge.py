#!/usr/bin/env python3
"""A small asynchronous message bridge for agents on the same machine."""
import argparse
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import uuid

import agents
import runtime

MESSAGES = runtime.ROOT / "messages"
SESSIONS = runtime.ROOT / "sessions"
IDENT = re.compile(r"[0-9a-f]{12}\Z")
MAX_MESSAGE = 64 * 1024


def folder_for(ident):
    if not isinstance(ident, str) or not IDENT.fullmatch(ident):
        raise ValueError("Invalid message ID")
    return MESSAGES / ident


def read(ident):
    return json.loads((folder_for(ident) / "state.json").read_text(encoding="utf-8"))


def record(folder, state, status, **updates):
    state.setdefault("created_at", runtime.now())
    state.update(status=status, updated_at=runtime.now(), **updates)
    runtime.atomic_json(folder / "state.json", state)
    with (folder / "events.jsonl").open("a", encoding="utf-8") as f:
        f.write(json.dumps({"at": state["updated_at"], "status": status}) + "\n")


def iter_states():
    if MESSAGES.is_dir():
        for folder in MESSAGES.iterdir():
            if IDENT.fullmatch(folder.name):
                try:
                    yield read(folder.name)
                except (OSError, ValueError):
                    continue


def exact_uuid(value):
    parsed = str(uuid.UUID(value))
    if parsed != value.lower():
        raise ValueError("Use the full session UUID")
    return parsed


def managed_session(path):
    path = Path(path).resolve()
    try:
        parts = path.relative_to(SESSIONS.resolve()).parts
        if len(parts) != 2 or not re.fullmatch(r"[0-9a-f]{32}", parts[0]) or parts[1] != "session.jsonl":
            return False
        return (path.parent / "managed").is_file()
    except ValueError:
        return False


def endpoint(value, sender=False, allocate=True):
    if not isinstance(value, dict):
        raise ValueError("Endpoint must be an object")
    agent = value.get("agent")
    if not isinstance(agent, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", agent):
        raise ValueError("Endpoint needs a registered agent name")
    agents.validate_adapter(agent)
    result = {"agent": agent}
    session = value.get("session")
    if session is not None and not isinstance(session, str):
        raise ValueError("session must be a string")
    cwd = value.get("cwd")
    if cwd is not None:
        cwd = Path(cwd).expanduser().resolve(strict=True)
        if not cwd.is_dir():
            raise ValueError("cwd must be a directory")
        result["cwd"] = str(cwd)
    if agent == "codex":
        if session:
            result["session"] = exact_uuid(session)
        elif sender:
            raise ValueError("Codex sender needs its exact current session UUID")
    elif agent == "pi":
        if session:
            if Path(session).expanduser().is_absolute() and managed_session(Path(session).expanduser()):
                result["session"] = str(Path(session).expanduser().resolve())
            else:
                resolved = runtime.resolve_pi_session(session, value.get("idle_confirmed") is True)
                result.update(session=resolved["path"], idle_confirmed=True)
        elif sender:
            raise ValueError("Pi sender needs a saved, available session; use a mailbox for a live external TUI")
        elif allocate:
            root = SESSIONS / uuid.uuid4().hex
            root.mkdir(parents=True, mode=0o700)
            (root / "managed").touch(mode=0o600)
            result["session"] = str((root / "session.jsonl").resolve())
    elif agent == "mailbox":
        result["session"] = session or "default"
    elif session:
        result["session"] = session
    return result


def cwd_for(target, folder):
    if target.get("cwd"):
        return Path(target["cwd"]).resolve(strict=True)
    if target["agent"] == "pi":
        path = Path(target["session"])
        if path.is_file():
            saved = runtime.pi_session_header(path).get("cwd")
            if saved:
                return Path(saved).resolve(strict=True)
        if managed_session(path):
            workspace = path.parent / "workspace"
            workspace.mkdir(exist_ok=True)
            return workspace
    workspace = folder / "workspace"
    workspace.mkdir(exist_ok=True)
    return workspace


def identity(ep):
    return ep["agent"], ep.get("session")


def response(state):
    try:
        import dashboard
        link = dashboard.ensure_dashboard(state["id"])
    except Exception:
        link = None
    return {"message_id": state["id"], "conversation_id": state["conversation_id"],
            "status": state["status"], "sender": state["sender"], "recipient": state["recipient"],
            "dashboard_url": link,
            "note": "Message accepted asynchronously (this is NOT proof the peer has received it; say the collaboration has been initiated). If dashboard_url is present, your NEXT user-visible message should contain the clickable progress link immediately; do not wait until the peer finishes. Then continue independent work or end your turn. Never poll."}


def accepted(sender, recipient, text, expect_reply=True, request_id=None, conversation_id=None,
             reply_to=None, timeout=1800, title=None):
    if not isinstance(text, str) or not text.strip() or len(text.encode("utf-8")) > MAX_MESSAGE:
        raise ValueError("Message must contain 1–65536 UTF-8 bytes")
    if not isinstance(expect_reply, bool) or not isinstance(timeout, int) or not 1 <= timeout <= 7200:
        raise ValueError("Invalid expect_reply or timeout")
    if request_id is not None and (not isinstance(request_id, str) or not 1 <= len(request_id) <= 128):
        raise ValueError("Invalid request_id")
    if conversation_id is not None and (not isinstance(conversation_id, str) or len(conversation_id) > 128):
        raise ValueError("Invalid conversation_id")
    if title is not None and (not isinstance(title, str) or not 1 <= len(title.strip()) <= 100):
        raise ValueError("title must be a short human-readable label (1–100 characters)")
    source = endpoint(sender, sender=True)
    target_preview = endpoint(recipient, allocate=False)
    payload = [source, target_preview, text, expect_reply, conversation_id, reply_to, timeout]
    if title is not None:
        payload.append(title)
    fingerprint = hashlib.sha256(json.dumps(payload, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
    MESSAGES.mkdir(parents=True, mode=0o700, exist_ok=True)
    with (MESSAGES / ".submit.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if request_id:
            for old in iter_states():
                if identity(old["sender"]) == identity(source) and old.get("request_id") == request_id:
                    if old["fingerprint"] != fingerprint:
                        raise ValueError("request_id already used for a different message")
                    return response(old)
        target = endpoint(recipient)
        ident = uuid.uuid4().hex[:12]
        folder = folder_for(ident)
        folder.mkdir(mode=0o700)
        envelope = {"id": ident, "conversation_id": conversation_id or uuid.uuid4().hex,
                    "sender": source, "recipient": target, "text": text,
                    "expect_reply": expect_reply, "reply_to": reply_to, "timeout": timeout}
        if title is not None:
            envelope["title"] = title.strip()
        runtime.atomic_json(folder / "envelope.json", envelope)
        state = dict(envelope, request_id=request_id, fingerprint=fingerprint)
        record(folder, state, "accepted")
        try:
            with (folder / "worker.log").open("ab") as logfile:
                subprocess.Popen([sys.executable, str(Path(__file__).resolve()), "worker", ident],
                                 stdin=subprocess.DEVNULL, stdout=logfile, stderr=logfile,
                                 close_fds=True, start_new_session=True)
        except Exception as e:
            record(folder, state, "failed", reason=f"Worker launch failed: {e}")
            raise
    return response(state)


def send_message(sender, recipient, text, expect_reply=True, request_id=None, conversation_id=None, timeout=1800, title=None):
    return accepted(sender, recipient, text, expect_reply, request_id, conversation_id, timeout=timeout, title=title)


def receipt_for(ident, recipient):
    """Idempotent transport receipt; never dispatches another agent turn."""
    folder = folder_for(ident)
    with (folder / "receipt.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        path = folder / "receipt.json"
        if path.is_file():
            return json.loads(path.read_text(encoding="utf-8"))
        receipt = {"message_id": ident, "recipient": recipient, "received_at": runtime.now()}
        runtime.atomic_json(path, receipt)
        return receipt


def reply_message(message_id, sender, text=None, expect_reply=False, request_id=None, timeout=1800,
                  acknowledge_only=False):
    prior = read(message_id)
    given = endpoint(sender, sender=True)
    if identity(given) != identity(prior["recipient"]):
        raise ValueError("Reply sender does not match the recipient of the original message")
    if not isinstance(acknowledge_only, bool):
        raise ValueError("acknowledge_only must be boolean")
    if acknowledge_only:
        if text not in (None, "") or expect_reply:
            raise ValueError("Acknowledgement does not contain a reply or request another reply")
        receipt = receipt_for(message_id, given)
        return {"message_id": message_id, "status": "received", "received_at": receipt["received_at"],
                "note": "Receipt recorded; no peer message or model turn was created."}
    if not isinstance(text, str) or not text.strip():
        raise ValueError("Reply text is required")
    # An explicit reply is itself proof that the receiving agent saw the message.
    receipt_for(message_id, given)
    return accepted(prior["recipient"], prior["sender"], text, expect_reply, request_id,
                    prior["conversation_id"], reply_to=message_id, timeout=timeout, title=prior.get("title"))


def worker(ident):
    folder = folder_for(ident)
    with (folder / "worker.lock").open("a") as f:
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        state = read(ident)
        if state["status"] != "accepted":
            raise RuntimeError("Message already started; no automatic replay")
        envelope = json.loads((folder / "envelope.json").read_text())
        record(folder, state, "running")
        try:
            result = agents.deliver(envelope, cwd_for(envelope["recipient"], folder), folder)
            # Headless Codex may have created a session in this run. Preserve it
            # for a subsequent explicit reply; existing Codex uses native queue.
            if envelope["recipient"]["agent"] == "codex" and not state["recipient"].get("session") and result.get("session_id"):
                state["recipient"] = dict(state["recipient"], session=exact_uuid(result["session_id"]))
            record(folder, state, result["status"], result=result)
            # All replies are separately persisted messages, never an implicit
            # retry of the parent work. Don't auto-reply to an ordinary reply.
            if (result["status"] == "completed" and state["expect_reply"] and result.get("text")
                    and not any(k.get("reply_to") == ident for k in iter_states())):
                child = reply_message(ident, state["recipient"], result["text"], request_id="auto-reply:" + ident)
                record(folder, state, "responded", reply_id=child["message_id"])
            return 0
        except Exception as exc:
            record(folder, state, "failed", reason=str(exc) + "; verify actual effects before retrying")
            return 1


ENDPOINT = {"type": "object", "properties": {"agent": {"type": "string"}, "session": {"type": "string"},
    "cwd": {"type": "string"}, "idle_confirmed": {"type": "boolean"}},
    "required": ["agent"], "additionalProperties": False}
TOOLS = [
    {"name": "send_message", "description": "Send a free-form message asynchronously from your actual agent endpoint to another registered endpoint (Pi, Codex, mailbox or a custom adapter). No predefined task or role. Specify existing session IDs when needed. Show the dashboard link immediately in the next visible user-facing message, before further work. Finish the turn when waiting; never poll. The receiver can reply to this message. A message is not permission for external actions.",
     "inputSchema": {"type": "object", "properties": {"sender": ENDPOINT, "recipient": ENDPOINT,
         "text": {"type": "string"}, "expect_reply": {"type": "boolean"}, "request_id": {"type": "string"},
         "conversation_id": {"type": "string"}, "timeout": {"type": "integer"},
         "title": {"type": "string", "description": "Optional short label for the human-visible conversation"}},
         "required": ["sender", "recipient", "text"], "additionalProperties": False}},
    {"name": "reply_message", "description": "Reply to an existing peer message. Routing is reversed automatically to the original sender, keeping the conversation ID. The actual sender must be the original recipient. Reply text is free-form; request another reply only when useful. To acknowledge receipt without sending a new message, set acknowledge_only=true and omit text.",
     "inputSchema": {"type": "object", "properties": {"message_id": {"type": "string"}, "sender": ENDPOINT,
         "text": {"type": "string"}, "expect_reply": {"type": "boolean"}, "request_id": {"type": "string"},
         "timeout": {"type": "integer"},
         "acknowledge_only": {"type": "boolean", "description": "Record that you received the message, without sending a reply or starting a new turn"}}, "required": ["message_id", "sender"], "additionalProperties": False}}
]


def mcp():
    methods = {"send_message": send_message, "reply_message": reply_message}
    for line in sys.stdin:
        ident = None
        try:
            req = json.loads(line)
            ident = req.get("id")
            if ident is None:
                continue
            method = req["method"]
            if method == "initialize":
                result = {"protocolVersion": req["params"]["protocolVersion"], "capabilities": {"tools": {}},
                          "serverInfo": {"name": "agent-collab", "version": "0.7.0"}}
            elif method == "ping":
                result = {}
            elif method == "tools/list":
                result = {"tools": TOOLS}
            elif method == "tools/call":
                try:
                    value = methods[req["params"]["name"]](**req["params"]["arguments"])
                    result = {"content": [{"type": "text", "text": json.dumps(value, ensure_ascii=False)}]}
                    if value.get("dashboard_url"):
                        result["content"].append({"type": "text", "text":
                            "[View live collaboration](" + value["dashboard_url"] + ")\n"
                            "Show this link to the user immediately, before more work."})
                except Exception as exc:
                    result = {"isError": True, "content": [{"type": "text", "text": str(exc)}]}
            else:
                raise ValueError("Unknown method")
            print(json.dumps({"jsonrpc": "2.0", "id": ident, "result": result}, ensure_ascii=False), flush=True)
        except Exception as exc:
            if ident is not None:
                print(json.dumps({"jsonrpc": "2.0", "id": ident, "error": {"code": -32603, "message": str(exc)}}), flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    subs = parser.add_subparsers(dest="command", required=True)
    subs.add_parser("mcp")
    send = subs.add_parser("send")
    send.add_argument("--sender", required=True, help="JSON endpoint")
    send.add_argument("--recipient", required=True, help="JSON endpoint")
    send.add_argument("--text", required=True)
    send.add_argument("--request-id")
    send.add_argument("--no-reply", action="store_true")
    send.add_argument("--title")
    rep = subs.add_parser("reply")
    rep.add_argument("id")
    rep.add_argument("--sender", required=True)
    rep.add_argument("--text")
    rep.add_argument("--ack", action="store_true")
    rep.add_argument("--expect-reply", action="store_true")
    for name in ("worker", "status"):
        subs.add_parser(name).add_argument("id")
    a = parser.parse_args()
    try:
        if a.command == "mcp":
            mcp()
        elif a.command == "worker":
            return worker(a.id)
        elif a.command == "status":
            print(json.dumps(read(a.id), ensure_ascii=False, indent=2))
        elif a.command == "send":
            print(json.dumps(send_message(json.loads(a.sender), json.loads(a.recipient), a.text,
                                          expect_reply=not a.no_reply, request_id=a.request_id, title=a.title), ensure_ascii=False))
        elif a.command == "reply":
            print(json.dumps(reply_message(a.id, json.loads(a.sender), a.text, a.expect_reply, acknowledge_only=a.ack), ensure_ascii=False))
        return 0
    except Exception as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
