import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import receipts

SESSION="12345678-1234-1234-1234-123456789abc"
MID="abcdef123456"

class Receipts(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.root=Path(self.tmp.name)
        self.folder=self.root/"message";self.folder.mkdir()
        sessions=self.root/"sessions";sessions.mkdir()
        self.file=sessions/("rollout-fixture-"+SESSION+".jsonl")
        self.state={"id":MID,"conversation_id":"conversation","sender":{"agent":"pi"},
                    "recipient":{"agent":"codex","session":SESSION},"status":"queued"}
        self.env=patch.dict(os.environ,{"CODEX_HOME":str(self.root),"AGENT_COLLAB_CODEX_OBSERVE":"1"})
        self.env.start()
    def tearDown(self):
        self.env.stop();self.tmp.cleanup()
    def write(self,*events):
        self.file.write_text("\n".join(json.dumps(x) for x in events)+"\n")
    def input(self, ident=MID, turn="turn-1"):
        meta={"id":ident,"conversation_id":"conversation","sender":{"agent":"pi"},"recipient":{"session":SESSION}}
        return {"timestamp":"2025-01-01T00:00:00Z","type":"event_msg","payload":{"type":"item_completed","thread_id":SESSION,
            "turn_id":turn,"item":{"type":"UserMessage","content":[{"type":"text","text":receipts.MARKER+json.dumps(meta)+"\nPeer message: fixture"}]}}}
    def end(self,turn):
        return {"timestamp":"2025-01-01T00:01:00Z","type":"event_msg","payload":{"type":"task_complete","turn_id":turn}}
    def test_exact_input_and_same_turn_completion(self):
        self.write(self.input("wrong"),self.end("turn-1"))
        self.assertEqual(receipts.observe(self.state,self.folder),{})
        self.write(self.input(),self.end("unrelated"))
        data=receipts.observe(self.state,self.folder)
        self.assertTrue(data["received_at"])
        self.assertNotIn("handled_at",data)
        self.write(self.input(),self.end("unrelated"),self.end("turn-1"))
        data=receipts.observe(self.state,self.folder)
        self.assertEqual(data["handled_at"],"2025-01-01T00:01:00Z")
        self.assertNotIn("Peer message",json.dumps(data))
    def test_opt_out_keeps_status_unknown(self):
        self.write(self.input(),self.end("turn-1"))
        with patch.dict(os.environ,{"AGENT_COLLAB_CODEX_OBSERVE":"0"}):
            self.assertEqual(receipts.observe(self.state,self.folder),{})
