"""Shared durable state and process helpers for Agent Collab."""
import contextlib
import datetime
import fcntl
import hashlib
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import uuid
import time

ROOT = Path(os.environ.get("AGENT_COLLAB_STATE", str(Path.home() / ".local/state/agent-collab"))).expanduser()
def now():
    return datetime.datetime.now(datetime.timezone.utc).isoformat()


def atomic_json(path, obj):
    tmp = path.with_suffix(".tmp")
    with tmp.open("w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=2)
        f.write("\n")
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)
    fd = os.open(str(path.parent), os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def run_process(argv, cwd, logfile, timeout):
    # A process group lets us stop the entire worker on timeout/interruption.
    with logfile.open("wb") as out, logfile.with_suffix(".stderr").open("wb") as err:
        proc = subprocess.Popen(argv, cwd=cwd, stdin=subprocess.DEVNULL,
                                stdout=out, stderr=err, start_new_session=True)
        try:
            result = proc.wait(timeout=timeout)
        except (subprocess.TimeoutExpired, KeyboardInterrupt):
            with contextlib.suppress(ProcessLookupError):
                os.killpg(proc.pid, signal.SIGTERM)
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                pass
            with contextlib.suppress(ProcessLookupError):
                os.killpg(proc.pid, signal.SIGKILL)
            proc.wait()
            raise
        if result != 0:
            raise RuntimeError(f"{argv[0]} exited {result}; see {logfile.name} / {logfile.with_suffix('.stderr').name}")


def events(path):
    with path.open(encoding="utf-8") as f:
        for line in f:
            try:
                item = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(item, dict):
                yield item


def pi_session_header(path):
    with Path(path).open(encoding="utf-8") as f:
        header = json.loads(f.readline(1024 * 1024))
    if header.get("type") != "session" or not isinstance(header.get("id"), str):
        raise RuntimeError("Not a valid Pi session file")
    return header


def resolve_pi_session(selector, idle_confirmed):
    if selector is None:
        return None
    if not idle_confirmed:
        raise RuntimeError("Confirm the existing Pi session is closed/idle before reusing it")
    # A path is exact; full IDs are resolved by filename + header in configured
    # session directories. Never use --session ID from a different cwd: Pi can
    # offer to fork rather than resume.
    raw = Path(selector).expanduser()
    if raw.is_absolute() or "/" in selector or selector.endswith(".jsonl"):
        if not raw.is_absolute():
            raise ValueError("Use the absolute Pi session JSONL path or full UUID")
        path = raw.resolve(strict=True)
    else:
        exact = str(uuid.UUID(selector))
        if exact != selector.lower():
            raise ValueError("Use the full Pi session UUID, not a prefix")
        agent_dir = Path(os.environ.get("PI_CODING_AGENT_DIR", str(Path.home()/".pi/agent"))).expanduser()
        roots = [agent_dir/"sessions"]
        configured = os.environ.get("PI_CODING_AGENT_SESSION_DIR")
        if configured:
            roots.append(Path(configured).expanduser())
        settings = agent_dir/"settings.json"
        if settings.is_file():
            try:
                option = json.loads(settings.read_text()).get("sessionDir")
                if isinstance(option, str) and option:
                    roots.append(Path(option).expanduser())
            except (OSError, ValueError):
                pass
        matches = set()
        for root in roots:
            if root.is_dir():
                for candidate in root.rglob(f"*{exact}*.jsonl"):
                    if pi_session_header(candidate).get("id") == exact:
                        matches.add(candidate.resolve())
        if len(matches) != 1:
            raise RuntimeError("Cannot uniquely locate Pi session; provide its absolute JSONL path")
        path = matches.pop()
    if not path.is_file():
        raise RuntimeError("Pi session must be an existing regular JSONL file")
    header = pi_session_header(path)
    return {"path": str(path), "id": header["id"]}


@contextlib.contextmanager
def session_lock(path, timeout=1800):
    """Serialize bridge-owned accesses. External interactive clients must close first."""
    path = Path(path).resolve()
    locks = ROOT / "session-locks"
    locks.mkdir(parents=True, mode=0o700, exist_ok=True)
    key = hashlib.sha256(os.fsencode(path)).hexdigest()
    with (locks / (key + ".lock")).open("a") as f:
        deadline = time.monotonic() + timeout
        while True:
            try:
                fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise RuntimeError("Session is busy; message not executed")
                time.sleep(.1)
        yield

