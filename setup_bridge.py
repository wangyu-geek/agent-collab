#!/usr/bin/env python3
"""Install or check local Agent Collab integrations without changing approvals."""
import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

import agents

ROOT = Path(__file__).resolve().parent
ENTRY = ROOT / "desktop.py"
SKILL = ROOT / "skills" / "agent-collab" / "SKILL.md"


def matching(config):
    if not isinstance(config, dict):
        return False
    config = config.get("transport", config)
    args = config.get("args")
    if not isinstance(args, list) or len(args) != 2 or args[1] != "mcp":
        return False
    return Path(args[0]).expanduser().resolve() == ENTRY


def codex_settings(binary):
    result = subprocess.run([binary, "mcp", "get", "agent-collab", "--json"], text=True, capture_output=True)
    if result.returncode == 0:
        return json.loads(result.stdout)
    if "No MCP server named" in result.stderr:
        return None
    raise RuntimeError("Could not read Codex's agent-collab entry")


def pi_settings(agent_dir):
    path = agent_dir / "mcp.json"
    if not path.exists():
        return None
    return json.loads(path.read_text(encoding="utf-8")).get("mcpServers", {}).get("agent-collab")


def skill_status(dest, apply=False, update=False):
    if dest.is_file():
        if dest.read_bytes() == SKILL.read_bytes():
            return "installed"
        if not update:
            return "different existing skill (use --update-skill to replace)"
        if apply:
            # Preserve a user's local edits; don't overwrite an existing backup.
            backup = dest.with_name("SKILL.previous.md")
            if not backup.exists():
                shutil.copy2(dest, backup)
            dest.write_bytes(SKILL.read_bytes())
            return "updated"
        return "would update"
    if apply:
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(SKILL, dest)
        return "installed"
    return "missing"


def configure(name, binary, apply, update, env_options):
    if name == "codex":
        agent_dir = Path(os.environ.get("CODEX_HOME", str(Path.home()/".codex"))).expanduser()
        existing = codex_settings(binary)
    else:
        agent_dir = Path(os.environ.get("PI_CODING_AGENT_DIR", str(Path.home()/".pi/agent"))).expanduser()
        existing = pi_settings(agent_dir)
    if existing is not None and not matching(existing):
        return "conflict: existing agent-collab registration points elsewhere (left unchanged)"
    if existing is None and apply:
        cmd = [binary, "mcp", "add", "agent-collab"]
        if name == "pi":
            cmd += ["--exposure", "direct", "--description", "Asynchronous peer-agent communication"]
        for key, value in env_options.items():
            cmd += ["--env", key+"="+value]
        cmd += ["--", sys.executable, str(ENTRY), "mcp"]
        subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL)
    status = "registered" if existing is not None or apply else "not registered"
    if existing and existing.get("enabled") is False:
        status = "disabled (left unchanged)"
    skill = skill_status(agent_dir/"skills"/"agent-collab"/"SKILL.md", apply, update)
    return f"{status}; skill {skill}"


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--agent",choices=["auto","codex","pi"],default="auto")
    p.add_argument("--check",action="store_true",help="Read-only setup check")
    p.add_argument("--update-skill",action="store_true",help="Update existing skill after preserving its previous contents")
    args=p.parse_args()
    codex=shutil.which("codex") or (str(agents.DESKTOP_CODEX) if agents.DESKTOP_CODEX.is_file() else None)
    pi=shutil.which("pi")
    paths={"codex":codex,"pi":pi}
    env={}
    if pi:env["AGENT_COLLAB_PI"]=pi
    if codex:env["AGENT_COLLAB_CODEX"]=str(agents.DESKTOP_CODEX) if agents.DESKTOP_CODEX.is_file() else codex
    names=paths if args.agent=="auto" else [args.agent]
    found = 0
    failed = False
    for name in names:
        if not paths[name]:
            print(f"{name}: CLI not found")
            if args.agent != "auto":
                failed = True
            continue
        found += 1
        try:
            status = configure(name,paths[name],not args.check,args.update_skill,env)
            print(f"{name}: {status}")
            if status.startswith(("conflict", "disabled")):
                failed = True
        except Exception as exc:
            failed = True
            print(f"{name}: {exc}",file=sys.stderr)
    if not args.check and found:
        print("Reload your agent's MCP configuration. Then ask: Use Agent Collab to message another agent.")
        import dashboard
        print("Dashboard:",dashboard.ensure_dashboard())
    return int(failed or not found)


if __name__=="__main__":
    sys.exit(main())
