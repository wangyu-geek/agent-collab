# Verification

The bridge's protocol and dashboard are covered by reproducible local checks:

```bash
python3 -m unittest discover -s tests -v
```

The checks cover message routing, correlation, submission deduplication, exact saved-session reuse, custom adapter replies, and read-only dashboard authorization.

Additional smoke checks on macOS confirmed free-form Codex replies, persistent Pi context across two messages, Pi's explicit MCP reply operation without duplicate automatic replies, and rendering of the conversation dashboard. All fixtures were synthetic.

Native Codex queue acceptance does not imply a receiving model has started a turn. A conversation that is not loaded may need to be reopened. Platform and adapter limitations are documented in the README.
