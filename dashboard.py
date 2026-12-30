#!/usr/bin/env python3
"""Read-only local dashboard for Agent Collab desktop jobs."""
import argparse
import contextlib
from collections import OrderedDict
import datetime as dt
import fcntl
import hmac
import http.server
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
import time
import threading
import urllib.request
import urllib.error
import urllib.parse
import re

import runtime
import receipts

HOME = runtime.ROOT / "dashboard"
TASKS = runtime.ROOT / "messages"
ASSETS = Path(__file__).resolve().with_name("dashboard")
ENDPOINT = HOME / "endpoint.json"
ID = re.compile(r"^[0-9a-f]{12}$")
ACTIVE = {"accepted", "running"}
MAX_TAIL = 512 * 1024
MAX_OUTPUT = 1600
# Bounded cache of compact, redacted histories, not raw model events.
_LOG_CACHE = OrderedDict()
_LOG_LOCK = threading.Lock()
_LOG_CACHE_SIZE = 16


def endpoint():
    try:
        value = json.loads(ENDPOINT.read_text(encoding="utf-8"))
        if not (isinstance(value["port"], int) and 1 <= value["port"] <= 65535
                and isinstance(value["token"], str) and len(value["token"]) >= 32):
            return None
        return value
    except (OSError, KeyError, ValueError, TypeError):
        return None


def url(ep, task=None):
    return f"http://127.0.0.1:{ep['port']}/#token={ep['token']}" + (f"&message={task}" if task else "")


def health(ep):
    if not ep:
        return False
    request = urllib.request.Request(f"http://127.0.0.1:{ep['port']}/api/health",
                                     headers={"Authorization": "Bearer " + ep["token"]})
    try:
        with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(request, timeout=.4) as response:
            return json.load(response).get("service") == "agent-collab-dashboard"
    except (OSError, ValueError, urllib.error.URLError):
        return False


def ensure_dashboard(task=None):
    if os.environ.get("AGENT_COLLAB_DASHBOARD") == "0":
        return None
    HOME.mkdir(parents=True, mode=0o700, exist_ok=True)
    with (HOME / "startup.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        ep = endpoint()
        if health(ep):
            return url(ep, task)
        # Preserve the capability and port after an ordinary restart, unless the
        # previous port now belongs to another service. The child owns the socket.
        with (HOME / "server.log").open("ab") as logfile:
            subprocess.Popen([sys.executable, str(Path(__file__).resolve()), "serve"],
                             stdin=subprocess.DEVNULL, stdout=logfile, stderr=logfile,
                             close_fds=True, start_new_session=True)
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            ep = endpoint()
            if health(ep):
                return url(ep, task)
            time.sleep(.07)
        raise RuntimeError("Local dashboard did not start")


def json_file(path):
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


def read_task(ident):
    if not ID.fullmatch(ident):
        return None
    folder = TASKS / ident
    if folder.is_symlink():
        return None
    state = json_file(folder / "state.json")
    if not state or state.get("id") != ident:
        return None
    return state


def timestamp(seconds):
    return dt.datetime.fromtimestamp(seconds, dt.timezone.utc).isoformat()


def first_timestamp(folder, state):
    if state.get("created_at"):
        return state["created_at"]
    try:
        with (folder / "events.jsonl").open(encoding="utf-8") as f:
            return json.loads(f.readline()).get("at", state.get("updated_at"))
    except (OSError, ValueError):
        return state.get("updated_at")


def worker_alive(folder):
    lock = folder / "worker.lock"
    try:
        with lock.open("rb") as f:
            try:
                fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return True
            return False
    except OSError:
        return False


def endpoint_view(ep):
    return {"agent": ep.get("agent"), "session": Path(ep["session"]).name if ep.get("session") else None}


def list_view(state):
    folder = TASKS / state["id"]
    status = state.get("status")
    observed = receipts.observe(state, folder)
    direct_receipt = json_file(folder / "receipt.json") or {}
    return {
        "id": state["id"], "conversation_id": state.get("conversation_id"),
        "title": safe_text(state.get("title"), 100),
        "sender": endpoint_view(state.get("sender") or {}),
        "recipient": endpoint_view(state.get("recipient") or {}),
        "text": safe_text(state.get("text"), 12000), "status": status,
        "reply_to": state.get("reply_to"), "expect_reply": state.get("expect_reply"),
        "result_text": safe_text((state.get("result") or {}).get("text"), 12000),
        "updated_at": max((x for x in (state.get("updated_at"), direct_receipt.get("received_at"),
                                     observed.get("received_at"), observed.get("handled_at")) if x), default=None),
        "created_at": first_timestamp(folder, state),
        "received_at": direct_receipt.get("received_at") or observed.get("received_at"),
        "handled_at": observed.get("handled_at"),
        "receipt_source": "explicit" if direct_receipt.get("received_at") else observed.get("source"),
        "interrupted": status == "running" and not worker_alive(folder),
    }


def tasks():
    if not TASKS.is_dir():
        return []
    items = []
    for p in TASKS.iterdir():
        state = read_task(p.name)
        if state:
            items.append(list_view(state))
    return sorted(items, key=lambda item: item.get("created_at") or "", reverse=True)


def tail_events(path):
    """Bounded read of recent complete JSONL events, never include reasoning."""
    try:
        with path.open("rb") as f:
            length = path.stat().st_size
            offset = max(0, length - MAX_TAIL)
            f.seek(offset)
            if offset:
                f.readline()
            data = f.read(MAX_TAIL)
        lines = data.splitlines()
        if data and not data.endswith(b"\n"):
            lines = lines[:-1]
        out = []
        for line in lines:
            try:
                event = json.loads(line)
                if isinstance(event, dict):
                    out.append(event)
            except (ValueError, UnicodeError):
                continue
        return out, offset > 0, timestamp(path.stat().st_mtime)
    except OSError:
        return [], False, None


def safe_text(value, limit=MAX_OUTPUT):
    if not isinstance(value, str):
        return ""
    # Redact obvious secret assignments and authorization headers from display.
    value = re.sub(r"(?i)(authorization\s*[:=]\s*(?:bearer\s+)?|(?:api[_-]?key|access[_-]?token|password|secret)\s*[=:]\s*)[^\s,;]+", r"\1[已隐藏]", value)
    return value[:limit] + ("…" if len(value) > limit else "")


def event_view(events, state=None):
    """Reduce a stream of complete events; only sanitized display rows survive."""
    state = state if state is not None else {}
    calls = state.setdefault("calls", {})
    rows = state.setdefault("rows", {})

    def record(row, key=None):
        # An invocation is a single row, ordered by its most recent lifecycle
        # event. Never merge calls by tool name: identical tools may overlap.
        if key is None:
            key = object()
        previous = rows.pop(key, {})
        if not row.get("detail") and previous.get("detail"):
            row["detail"] = previous["detail"]
        rows[key] = row

    ended, errors = state.get("ended", 0), state.get("errors", 0)
    latest = state.get("latest", "等待 Agent 输出")
    latest_en = state.get("latest_en", "Waiting for agent output")
    for e in events:
        kind = e.get("type")
        if kind == "agent_start":
            latest = "Agent 已开始执行"
            latest_en = "Agent started"
            record({"kind": "info", "title": latest, "title_en": latest_en})
        elif kind == "tool_execution_start":
            ident, name = e.get("toolCallId"), e.get("toolName", "tool")
            arg = e.get("args") or {}
            if not isinstance(arg, dict):
                arg = {}
            # Do not expose the complete tool arguments; just concise command/path.
            desc = safe_text(arg.get("command") or arg.get("path") or arg.get("filePath"), 360)
            key = ("pi", ident) if isinstance(ident, str) and ident else None
            if key is not None:
                calls[key] = (name, desc)
            latest = f"正在执行 {name}"
            latest_en = f"Running {name}"
            record({"kind": "start", "title": latest, "title_en": latest_en, "detail": desc}, key)
        elif kind == "tool_execution_end":
            ident = e.get("toolCallId")
            key = ("pi", ident) if isinstance(ident, str) and ident else None
            name, desc = calls.pop(key, (e.get("toolName", "tool"), ""))
            is_error = bool(e.get("isError"))
            ended += 1
            errors += int(is_error)
            latest = f"{name} " + ("返回异常" if is_error else "执行结束")
            latest_en = f"{name} " + ("failed" if is_error else "finished")
            # Display bounded tool output only, never raw agent messages.
            result = e.get("result") or {}
            if not isinstance(result, dict):
                result = {}
            content = result.get("content")
            output = "\n".join(safe_text(block.get("text"), 900) for block in (content if isinstance(content, list) else [])
                               if isinstance(block, dict) and block.get("type") == "text")
            record({"kind": "error" if is_error else "end", "title": latest, "title_en": latest_en,
                    "detail": desc, "output": safe_text(output),
                    "duration_ms": e.get("durationMs")}, key)
        elif kind == "progress":
            latest = safe_text(e.get("message"), 360) or "Agent 更新进度"
            latest_en = safe_text(e.get("message"), 360) or "Agent reported progress"
            record({"kind": "info", "title": latest, "title_en": latest_en})
        elif kind in ("item.started", "item.completed"):
            item = e.get("item") or {}
            if not isinstance(item, dict):
                continue
            if item.get("type") in ("command_execution", "file_change", "mcp_tool_call", "web_search"):
                name = item.get("type")
                description = safe_text(item.get("command"), 360)
                ident = item.get("id")
                key = ("codex", ident) if isinstance(ident, str) and ident else None
                if kind == "item.started":
                    latest = f"正在执行 {name}"
                    latest_en = f"Running {name}"
                    if key is not None:
                        calls[key] = (name, description)
                    record({"kind": "start", "title": latest, "title_en": latest_en, "detail": description}, key)
                else:
                    calls.pop(key, None)
                    error = item.get("status") == "failed" or (isinstance(item.get("exit_code"), int) and item["exit_code"] != 0)
                    ended += 1
                    errors += int(error)
                    latest = name + (" 返回异常" if error else " 执行结束")
                    latest_en = name + (" failed" if error else " finished")
                    record({"kind": "error" if error else "end", "title": latest, "title_en": latest_en,
                            "detail": description, "output": safe_text(item.get("aggregated_output"))}, key)
        elif kind in ("turn.completed", "turn_end", "result"):
            latest = "Agent 本轮执行结束"
            latest_en = "Agent turn ended"
        elif kind == "message_update" and not calls:
            latest = "Agent 正在分析或生成结果"
            latest_en = "Agent is processing"
        elif kind in ("agent_end", "agent_settled"):
            latest = "Agent 本轮执行结束"
            latest_en = "Agent turn ended"
    state.update(ended=ended, errors=errors, latest=latest, latest_en=latest_en)
    return {"activity": latest, "activity_en": latest_en, "recent_tool_ends": ended, "recent_tool_errors": errors,
            "events": list(rows.values())}


def execution_log(path):
    """Read the whole execution history once, then reduce only newly appended
    complete lines. A rolling raw-byte window would discard completed calls as
    unrelated model output grows. Original logs remain untouched.
    """
    with _LOG_LOCK:
        try:
            with path.open("rb") as f:
                stat = os.fstat(f.fileno())
                identity = (stat.st_dev, stat.st_ino)
                cached = _LOG_CACHE.get(path)
                if (not cached or cached["identity"] != identity
                        or cached["offset"] > stat.st_size):
                    cached = {"identity": identity, "offset": 0, "state": {}}
                    _LOG_CACHE[path] = cached
                _LOG_CACHE.move_to_end(path)
                while len(_LOG_CACHE) > _LOG_CACHE_SIZE:
                    _LOG_CACHE.popitem(last=False)
                f.seek(cached["offset"])

                def appended():
                    # Snapshot the size so a busy writer cannot starve a request.
                    remaining = stat.st_size - cached["offset"]
                    while remaining > 0:
                        line = f.readline(remaining)
                        if not line.endswith(b"\n"):
                            break  # retry a partially written final line next poll
                        remaining -= len(line)
                        cached["offset"] += len(line)
                        try:
                            event = json.loads(line)
                        except (ValueError, UnicodeError):
                            continue
                        if isinstance(event, dict):
                            yield event

                return event_view(appended(), cached["state"]), timestamp(stat.st_mtime)
        except OSError:
            # No native execution output is normal for mailbox/queue delivery.
            # A transient read error must not erase an already observed history.
            cached = _LOG_CACHE.get(path)
            if cached:
                return event_view((), cached["state"]), None
            return event_view(()), None


def detail(ident):
    state = read_task(ident)
    if not state:
        return None
    folder = TASKS / ident
    result = list_view(state)
    result["text"] = safe_text(state.get("text"), 65536)
    log, last_activity = execution_log(folder / "agent.jsonl")
    result.update(log, recent_window=False,
                  last_activity=last_activity or state.get("updated_at"),
                  reason=safe_text(state.get("reason")))
    outcome = state.get("result") or {}
    result["result_text"] = safe_text(outcome.get("text"), 12000)
    result["receipt"] = safe_text(outcome.get("receipt"), 1200)
    if state.get("status") == "queued":
        result["activity"] = ("已观测到接收方本轮结束" if result.get("handled_at")
                              else "接收方已确认收到" if result.get("received_at")
                              else "已提交接收方原生队列，尚未确认收到")
        result["activity_en"] = ("Receiving turn observed to end" if result.get("handled_at")
                                 else "Recipient confirmed receipt" if result.get("received_at")
                                 else "Queued; receipt not confirmed")
    elif state.get("status") == "delivered":
        result["activity"] = "已投递到接收方"
        result["activity_en"] = "Delivered to recipient"
    elif state.get("status") in ("completed", "responded"):
        result["activity"] = "接收方本轮执行结束"
        result["activity_en"] = "Receiving turn ended"
    history, _, _ = tail_events(folder / "events.jsonl")
    result["timeline"] = [{"status": e.get("status"), "at": e.get("at")} for e in history[-20:]]
    return result


def compact_message(message):
    return {k: v for k, v in message.items() if k not in ("text", "result_text")} | {
        "preview": safe_text(message.get("text"), 280),
    }


def agent_name(endpoint):
    name = endpoint.get("agent") or "Agent"
    return {"codex": "Codex", "pi": "Pi"}.get(name, name)


def summarize_conversation(items):
    """Use transport evidence only; never infer a model's state from enqueue."""
    items = sorted(items, key=lambda item: item.get("created_at") or "")
    first, last = items[0], items[-1]
    replied_to = {m.get("reply_to") for m in items if m.get("reply_to")}
    origin = first.get("sender")
    replies = [m for m in items if m.get("reply_to") and m.get("sender") != origin]
    latest_reply = replies[-1] if replies else None
    active = [m for m in items if m["status"] in ACTIVE and not m.get("interrupted")]
    failures = [m for m in items if (m["status"] == "failed" or m.get("interrupted")) and m["id"] not in replied_to]
    waiting = [m for m in items if m.get("expect_reply") and m["status"] in ("queued", "delivered") and m["id"] not in replied_to]
    label = "消息已处理"
    description = "桥接记录已保留。"
    label_en, description_en = "Processed", "Message history is saved."
    kind = "settled"
    focus = last
    if failures:
        kind, focus = "attention", failures[-1]
        label = "需要关注"
        description = "有消息投递或执行异常。请查看详情；不会自动重发。"
        label_en, description_en = "Needs attention", "Delivery or execution failed. See details; messages are not retried automatically."
    elif active:
        kind, focus = "active", active[-1]
        label = f"{agent_name(focus['recipient'])} 正在处理" if focus["status"] == "running" else f"正在交付给 {agent_name(focus['recipient'])}"
        description = "桥接运行中，无需等待发起 Agent。"
        peer = agent_name(focus["recipient"])
        label_en = f"{peer} working" if focus["status"] == "running" else f"Delivering to {peer}"
        description_en = "The bridge is running independently of the sender."
    elif waiting:
        kind, focus = "waiting", waiting[-1]
        label = f"等待 {agent_name(focus['recipient'])} 回复"
        description = ("接收方本轮已结束，尚无桥接回复。" if focus.get("handled_at")
                       else "接收方已确认收到。" if focus.get("received_at") else "已入队或投递，尚无接收回执。")
        label_en = f"Waiting for {agent_name(focus['recipient'])}"
        description_en = ("Receiving turn ended; no bridge reply yet." if focus.get("handled_at")
                          else "Recipient confirmed receipt." if focus.get("received_at") else "Queued or delivered; receipt not confirmed.")
    elif last["status"] == "queued":
        if last.get("handled_at"):
            kind, label = "settled", f"{agent_name(last['recipient'])} 本轮已结束"
            description = "已观测原对话接收并结束本轮；最终结果请在原对话查看。"
            label_en = f"{agent_name(last['recipient'])} turn ended"
            description_en = "Receipt and turn completion observed. See the original conversation for the final result."
        else:
            kind = "received" if last.get("received_at") else "returned"
            label = f"{agent_name(last['recipient'])} 已收到" if last.get("received_at") else f"已回传给 {agent_name(last['recipient'])}"
            description = ("接收方已确认收到消息；后续执行结果以其原会话为准。" if last.get("received_at")
                           else "原生队列已接受消息，尚未确认接收方开始下一轮。")
            peer = agent_name(last["recipient"])
            label_en = f"{peer} received" if last.get("received_at") else f"Returned to {peer}"
            description_en = ("Recipient confirmed receipt; see the original conversation for subsequent results." if last.get("received_at")
                              else "Native queue accepted the message; the next turn is not confirmed.")
    elif latest_reply:
        kind, label, description = "settled", "已有回复", "回复已保留在对话中。"
        label_en, description_en = "Reply received", "Reply is saved in this conversation."
    elif last["status"] in ("completed", "responded"):
        label, description = "接收方本轮已结束", "不代表外部业务动作已经成功。"
        label_en, description_en = "Receiving turn ended", "This does not confirm an external action succeeded."
    title = next((m["title"] for m in items if m.get("title")), None) or re.split(r"[\n。！？]", first.get("text") or "", maxsplit=1)[0][:60] or "Agent conversation"
    participants = list(dict.fromkeys([m["sender"]["agent"] for m in items] + [m["recipient"]["agent"] for m in items]))
    return {"id": first["conversation_id"], "title": title, "participants": participants,
            "created_at": first["created_at"], "updated_at": max((m.get("updated_at") or "" for m in items), default=""),
            "first_message_id": first["id"], "latest_message_id": last["id"],
            "latest_reply_id": latest_reply["id"] if latest_reply else None,
            "latest_reply_preview": safe_text(latest_reply.get("text"), 320) if latest_reply else "",
            "message_count": len(items), "kind": kind, "label": label, "description": description,
            "label_en": label_en, "description_en": description_en,
            "focus_message_id": focus["id"], "focus_created_at": focus.get("created_at"),
            "active_count": len(active), "has_reply": bool(latest_reply)}


def conversations():
    groups = {}
    for message in tasks():
        if isinstance(message.get("conversation_id"), str):
            groups.setdefault(message["conversation_id"], []).append(message)
    return groups


def conversation_list():
    return sorted((summarize_conversation(items) for items in conversations().values()),
                  key=lambda item: item["updated_at"], reverse=True)


def conversation_detail(ident):
    items = conversations().get(ident)
    if not items:
        return None
    summary = summarize_conversation(items)
    summary["messages"] = [compact_message(m) for m in sorted(items, key=lambda m: m.get("created_at") or "")]
    return summary


class Handler(http.server.BaseHTTPRequestHandler):
    server_version = "AgentCollabDashboard/1"
    def log_message(self, *args):
        pass

    def send_body(self, status, body, content_type):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy", "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; img-src 'self'; base-uri 'none'; frame-ancestors 'none'; form-action 'none'")
        self.end_headers()
        with contextlib.suppress(BrokenPipeError, ConnectionResetError):
            self.wfile.write(body)

    def send_json(self, status, payload):
        self.send_body(status, json.dumps(payload, ensure_ascii=False).encode(), "application/json; charset=utf-8")

    def do_GET(self):
        if self.headers.get("Host") != f"127.0.0.1:{self.server.server_port}":
            return self.send_json(403, {"error": "invalid host"})
        public = {"/": ("index.html", "text/html; charset=utf-8"),
                  "/app.js": ("app.js", "text/javascript; charset=utf-8"),
                  "/style.css": ("style.css", "text/css; charset=utf-8")}
        if self.path in public:
            name, content_type = public[self.path]
            return self.send_body(200, (ASSETS / name).read_bytes(), content_type)
        expected = "Bearer " + self.server.token
        if not hmac.compare_digest(self.headers.get("Authorization", ""), expected):
            return self.send_json(401, {"error": "dashboard link authorization required"})
        if self.path == "/api/health":
            return self.send_json(200, {"service": "agent-collab-dashboard"})
        if self.path == "/api/conversations":
            return self.send_json(200, {"conversations": conversation_list()})
        if self.path.startswith("/api/conversations/"):
            ident = urllib.parse.unquote(self.path.removeprefix("/api/conversations/"))
            value = conversation_detail(ident) if len(ident) <= 128 else None
            return self.send_json(200 if value else 404, value or {"error": "conversation not found"})
        if self.path == "/api/messages":
            return self.send_json(200, {"messages": tasks()})
        if self.path.startswith("/api/messages/"):
            state = detail(self.path.removeprefix("/api/messages/"))
            return self.send_json(200 if state else 404, state or {"error": "message not found"})
        return self.send_json(404, {"error": "not found"})


def serve():
    HOME.mkdir(parents=True, mode=0o700, exist_ok=True)
    with (HOME / "server.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return
        old = endpoint() or {}
        port = old.get("port", int(os.environ.get("AGENT_COLLAB_DASHBOARD_PORT", "8765")))
        try:
            server = http.server.ThreadingHTTPServer(("127.0.0.1", port), Handler)
        except OSError:
            server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        server.token = old.get("token") or secrets.token_urlsafe(32)
        with server:
            runtime.atomic_json(ENDPOINT, {"port": server.server_port, "token": server.token, "pid": os.getpid()})
            ENDPOINT.chmod(0o600)
            server.serve_forever(poll_interval=.5)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["start", "serve"])
    a = parser.parse_args()
    if a.action == "serve":
        serve()
    else:
        print(ensure_dashboard())


if __name__ == "__main__":
    main()
