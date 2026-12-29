# Verification

The bridge's protocol and dashboard are covered by reproducible local checks:

```bash
python3 -m unittest discover -s tests -v
```

The checks cover message routing, correlation, submission deduplication, exact saved-session reuse, custom adapter replies, and read-only dashboard authorization.

Additional smoke checks on macOS confirmed free-form Codex replies, persistent Pi context across two messages, Pi's explicit MCP reply operation without duplicate automatic replies, and rendering of the conversation dashboard. All fixtures were synthetic.

Native Codex queue acceptance does not imply a receiving model has started a turn. A conversation that is not loaded may need to be reopened. Platform and adapter limitations are documented in the README.

## v0.7 – result-first experience

- A fresh Desktop Codex conversation initiated a normal naming request, sent one message to Pi, immediately published the dashboard link in its next commentary, and automatically received and incorporated Pi's suggestions without a human relay.
- The native Codex receipt observer verified the exact corresponding user-message envelope and matching task_complete turn in local synthetic conversations. It records receipt/turn end, not business success, without requiring another model call.
- The dashboard was viewed in the real browser with prior conversation data: latest peer reply at the top, safe Markdown rendering, compact message previews, original-chat link, and per-message expandable execution details.
- Automated checks cover exact-session receipt matching, no completion inference for unrelated turns, explicit acknowledgement idempotency, compact conversation responses, and safe onboarding skill updates. The setup check confirmed both installed integrations without changing permissions.
