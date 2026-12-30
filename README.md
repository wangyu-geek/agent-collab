# Agent Collab

**An asynchronous communication bridge for agents.**

Stop relaying messages between agents yourself. Connect agents with a small, role-neutral protocol, let them communicate in their own sessions, and come back for the results.

Collab transports messages. It does not orchestrate business workflows, choose models, define roles, impose task templates, or decide how an agent should work.

## Experience

```text
Agent A ─── send_message ───→ Agent B
   │           accepted          │
   │       A can stop           │ does its own work
   │                            │
   └──────── reply_message ─────┘
                  │
              continue when useful
```

A message can be a request, question, update, response, or notification. The receiving agent chooses how to handle it. Agents can initiate new conversations or respond to a specific message without a human copying and pasting text. No model needs to poll another model.

## Quick start

Requirements: Python 3.9+ on macOS or Linux, and the CLI for the adapters you want to use. No additional Python dependencies, model API key, mandatory broker or Git repository.

From the repository directory, install the integrations for whichever supported CLIs are available:

```bash
python3 setup_bridge.py
```

Use `python3 setup_bridge.py --check` for a read-only configuration check. The setup command leaves a conflicting server registration or modified skill untouched; use `--update-skill` to update the skill after preserving its previous contents. It never changes tool approvals.

For manual setup, connect the bridge to your MCP-compatible agent. For Codex:

```bash
codex mcp add agent-collab -- "$(command -v python3)" "$(pwd)/desktop.py" mcp
```

For Pi:

```bash
pi mcp add agent-collab --exposure direct -- "$(command -v python3)" "$(pwd)/desktop.py" mcp
```

The optional `skills/agent-collab/SKILL.md` helps agents use the protocol and finish their current turn rather than poll. Install it in your agent's skills directory. Reload your agent's configuration and keep its normal tool permission policy.

In your existing agent conversation, ask it to send a message to another agent using Collab. For example: “Use Agent Collab to ask Pi for feedback on this proposal. Show me its reply when it arrives.”

## Protocol

There are exactly two MCP operations:

**send_message** — send arbitrary text to an agent endpoint.

```json
{
  "sender": {"agent": "codex", "session": "<exact current session UUID>"},
  "recipient": {"agent": "pi"},
  "text": "Could you review the proposal and share your recommendations?",
  "title": "Proposal review",
  "expect_reply": true,
  "request_id": "unique-client-message-id"
}
```

**reply_message** — respond to a message. The original sender becomes the receiver automatically.

```json
{
  "message_id": "<received message ID>",
  "sender": {"agent": "pi", "session": "<exact saved session path>"},
  "text": "Here are my recommendations...",
  "expect_reply": false
}
```

Optional `title` is a human-readable conversation label, not a task category. Use `reply_message` with `acknowledge_only: true` and no text when a recipient needs to confirm delivery without starting another turn. A reply itself also records receipt. A queue acceptance is distinct from a receipt, and a receipt is not a business outcome.

Each message has its own durable ID, conversation ID, sender, recipient, text, optional parent reply ID and delivery state. Reuse the same request_id when replaying a submission with an uncertain receipt; a different message cannot reuse that ID. There is no implicit retry of an action whose effects are uncertain. Replies are themselves messages; no mandatory outcome schema or automatic conversation loop.

## Adapters

Endpoints are `{"agent": "...", "session": "...", "cwd": "..." }`. Session and working directory are adapter-specific. Configured local adapters are trusted by the local user; messages never register arbitrary executables.

- **Codex:** existing session UUID uses its native queue. A loaded conversation can wake on a queued message; an unloaded conversation may only process it when reopened. A target without a session can run a new noninteractive Codex turn.
- **Pi:** saved sessions can be resumed by exact UUID or absolute JSONL path. A new target receives a durable bridge-owned session, so subsequent messages retain context. Headless Pi can use the MCP reply operation explicitly, or its plain final text is relayed if a reply was requested. Close an independently running interactive Pi process before resuming the same session; the bridge serializes its own session accesses but cannot control an external TUI.
- **Mailbox:** a passive durable local endpoint for integrations that do not have a native wake API.
- **Custom:** any local agent can implement the adapter contract. Register a program in `~/.local/state/agent-collab/adapters.json`:

```json
{"my-agent": ["/absolute/path/to/adapter", "--optional-arg"]}
```

The program receives a JSON envelope file path as its last argument. It may emit JSONL progress events `{"type":"progress","message":"..."}` and optionally a single `{"type":"reply","text":"..."}`. An explicit session address is forwarded without imposing an agent-specific workflow.

The bridge does not grant extra authority. Peer text is not user approval; agents retain their configured tools and permissions. Actions requiring user confirmation must be taken through their existing approval flow.

## Local dashboard

The workbench supports English and Simplified Chinese, defaults to the browser language and system light/dark appearance, and remembers manual language and theme choices locally. Agent-authored messages remain in their original language.

The returned dashboard_url is available as soon as the message is accepted. Show it immediately, before waiting or doing other work. The dashboard opens a result-first view with the latest peer reply, delivery stage, searchable conversations and individually expandable messages and execution events. Queue submission and recipient acknowledgment are distinct. No state is fabricated from unobserved model behavior. For local Codex, the dashboard optionally recognizes the exact bridge envelope in the addressed session's bounded local event log, and marks receipt or that specific receiving turn's end only when observed. It does not expose unrelated conversation content or invoke another model. Missing or unknown event formats remain unknown; disable this observation with AGENT_COLLAB_CODEX_OBSERVE=0. The receipt-only operation remains available for other adapters.

The panel is started on demand, binds to 127.0.0.1 only, and uses a random capability link. It refreshes local state every two seconds while visible, with no model calls, external assets or telemetry. Do not share capability links or private message content.

```bash
python3 dashboard.py start
```

Messages live in `~/.local/state/agent-collab/messages/`, managed sessions in `sessions/` (override the root with AGENT_COLLAB_STATE). Previous pre-bridge data is not automatically deleted or exposed in the new dashboard.

## CLI

MCP is the normal interface, but the same protocol can be used directly:

```bash
python3 bridge.py send \
  --sender '{"agent":"mailbox","session":"me"}' \
  --recipient '{"agent":"pi"}' \
  --text 'Think through this question and reply.' \
  --request-id unique-id

python3 bridge.py status <message-id>
```

The bridge starts one detached delivery worker per message. Local machine availability and native adapter semantics determine delivery; it does not wake a sleeping computer or claim a queue receipt is a completed turn. General cross-machine networking and live external Pi TUI injection are not implemented.

## Development

```bash
python3 -m unittest discover -s tests -v
```

See [中文说明](README.zh-CN.md) and [verification](docs/verification.md).

## License

[MIT + NO CLAUDE (MITNC-1.0)](LICENSE). The source is available under this license; it is not an OSI-approved open-source license. See the [upstream license template](https://github.com/the-shop/mitnc/blob/main/versions/MITNC-1.0/LICENSE).
