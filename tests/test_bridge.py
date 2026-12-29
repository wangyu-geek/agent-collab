import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest

CLI = Path(__file__).resolve().parents[1] / "bridge.py"
CODEX_ID = "12345678-1234-1234-1234-123456789abc"
COD = {"agent": "codex", "session": CODEX_ID}
MAIL = {"agent": "mailbox", "session": "alice"}
PI = r'''#!/usr/bin/env python3
import json,sys,time,uuid
from pathlib import Path
path=Path(sys.argv[sys.argv.index("--session")+1])
if not path.exists():
 path.write_text(json.dumps({"type":"session","id":str(uuid.uuid4()),"cwd":str(Path.cwd())})+"\n")
header=json.loads(path.read_text().splitlines()[0])
print(json.dumps({"type":"session","id":header["id"]}),flush=True)
time.sleep(.2)
print(json.dumps({"type":"message_end","message":{"role":"assistant","content":[{"type":"text","text":"Free-form reply: hello from Pi"}]}}))
print(json.dumps({"type":"agent_end"}))
'''
CODEX = r'''#!/usr/bin/env python3
import json,sys,os
from pathlib import Path
if sys.argv[1]=="queue":
 with Path(os.environ["FIXTURE_CALLBACKS"]).open("a") as f: f.write(json.dumps(sys.argv[1:])+"\n")
 print("Queued message")
else:
 Path(sys.argv[sys.argv.index("-o")+1]).write_text("Free-form Codex response")
 print(json.dumps({"type":"thread.started","thread_id":"abcdefab-1234-1234-1234-123456789abc"}))
 print(json.dumps({"type":"turn.completed"}))
'''
EXTERNAL = r'''#!/usr/bin/env python3
import json,sys
from pathlib import Path
env=json.loads(Path(sys.argv[-1]).read_text())
assert env["text"]
print(json.dumps({"type":"progress","message":"Processing peer message"}))
print(json.dumps({"type":"reply","text":"Custom adapter reply"}))
'''

class Bridge(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.root=Path(self.tmp.name)
        for name,program in [("pi",PI),("codex",CODEX),("custom",EXTERNAL)]:
            p=self.root/name;p.write_text(program);p.chmod(0o700)
        self.state=self.root/"state";self.state.mkdir()
        (self.state/"adapters.json").write_text(json.dumps({"custom":[str(self.root/"custom")]}))
        self.env=dict(os.environ,AGENT_COLLAB_STATE=str(self.state),
            AGENT_COLLAB_PI=str(self.root/"pi"), AGENT_COLLAB_CODEX=str(self.root/"codex"),
            AGENT_COLLAB_CODEX_WORKER=str(self.root/"codex"), AGENT_COLLAB_DASHBOARD="0",
            FIXTURE_CALLBACKS=str(self.root/"callbacks"))

    def tearDown(self):
        self.tmp.cleanup()

    def send(self, sender, recipient, text="Hello peer", *extra):
        return subprocess.run([sys.executable,str(CLI),"send","--sender",json.dumps(sender),
             "--recipient",json.dumps(recipient),"--text",text,*extra],env=self.env,text=True,capture_output=True)

    def reply(self, mid, sender, text="Acknowledged", *extra):
        return subprocess.run([sys.executable,str(CLI),"reply",mid,"--sender",json.dumps(sender),
             "--text",text,*extra],env=self.env,text=True,capture_output=True)

    def result(self, p):
        self.assertEqual(p.returncode,0,p.stdout+p.stderr)
        return json.loads(p.stdout)

    def wait(self, mid, wanted):
        f=self.state/"messages"/mid/"state.json"
        until=time.monotonic()+12
        while time.monotonic()<until:
            s=json.loads(f.read_text())
            if s["status"] in wanted:return s
            if s["status"]=="failed":self.fail(s.get("reason"))
            time.sleep(.04)
        self.fail("message did not settle: "+repr(s))

    def test_pi_reply_routes_back_to_exact_codex_session(self):
        m=self.result(self.send(COD,{"agent":"pi"},"Free-form request","--request-id","one"))
        dup=self.result(self.send(COD,{"agent":"pi"},"Free-form request","--request-id","one"))
        self.assertEqual(m["message_id"],dup["message_id"])
        parent=self.wait(m["message_id"],{"responded"})
        child=self.wait(parent["reply_id"],{"queued"})
        self.assertEqual(child["recipient"],COD)
        self.assertEqual(child["conversation_id"],parent["conversation_id"])
        self.assertEqual(child["reply_to"],parent["id"])
        self.assertIn("Free-form reply",child["text"])
        self.assertEqual(len((self.root/"callbacks").read_text().splitlines()),1)
        self.assertNotEqual(self.send(COD,{"agent":"pi"},"Different","--request-id","one").returncode,0)

    def test_explicit_bidirectional_conversation(self):
        m=self.result(self.send(MAIL,COD,"Hello from mailbox"))
        p=self.wait(m["message_id"],{"queued"})
        answer=self.result(self.reply(p["id"],COD,"Plain answer"))
        self.assertEqual(self.wait(answer["message_id"],{"delivered"})["recipient"],MAIL)
        self.assertNotEqual(self.reply(p["id"],{"agent":"mailbox","session":"other"}).returncode,0)
        follow=self.result(self.reply(answer["message_id"],MAIL,"Follow-up","--expect-reply"))
        self.assertEqual(self.wait(follow["message_id"],{"queued"})["conversation_id"],p["conversation_id"])

    def test_receipt_is_idempotent_and_does_not_create_peer_message(self):
        m=self.result(self.send(MAIL,COD,"Acknowledge only","--title","A short label"))
        parent=self.wait(m["message_id"],{"queued"})
        a=self.result(subprocess.run([sys.executable,str(CLI),"reply",parent["id"],
             "--sender",json.dumps(COD),"--ack"],env=self.env,text=True,capture_output=True))
        b=self.result(subprocess.run([sys.executable,str(CLI),"reply",parent["id"],
             "--sender",json.dumps(COD),"--ack"],env=self.env,text=True,capture_output=True))
        self.assertEqual(a["status"],"received")
        self.assertEqual(a["received_at"],b["received_at"])
        self.assertEqual(len(list((self.state/"messages").glob("*/state.json"))),1)
        self.assertEqual(len((self.root/"callbacks").read_text().splitlines()),1)
        self.assertEqual(parent["title"],"A short label")
        wrong=subprocess.run([sys.executable,str(CLI),"reply",parent["id"],"--sender",json.dumps(MAIL),"--ack"],
             env=self.env,text=True,capture_output=True)
        self.assertNotEqual(wrong.returncode,0)

    def test_existing_pi_session_is_reused_and_requires_confirmation(self):
        session=self.root/"existing.jsonl";header={"type":"session","id":"saved-session","cwd":str(self.root)}
        session.write_text(json.dumps(header)+"\n")
        bad=self.send(MAIL,{"agent":"pi","session":str(session)})
        self.assertNotEqual(bad.returncode,0)
        t=self.result(self.send(MAIL,{"agent":"pi","session":str(session),"idle_confirmed":True}))
        p=self.wait(t["message_id"],{"responded"})
        self.assertEqual(p["result"]["session_id"],"saved-session")
        self.wait(p["reply_id"],{"delivered"})
        self.assertEqual(json.loads(session.read_text().splitlines()[0]),header)

    def test_custom_adapter_plain_text(self):
        m=self.result(self.send(MAIL,{"agent":"custom"}))
        p=self.wait(m["message_id"],{"responded"})
        self.assertEqual(self.wait(p["reply_id"],{"delivered"})["text"],"Custom adapter reply")

    def test_new_codex_worker_returns_free_form(self):
        m=self.result(self.send(MAIL,{"agent":"codex"}))
        p=self.wait(m["message_id"],{"responded"})
        self.assertEqual(self.wait(p["reply_id"],{"delivered"})["text"],"Free-form Codex response")

    def test_mcp_only_message_primitives(self):
        req='{"jsonrpc":"2.0","id":1,"method":"tools/list"}\n'
        p=subprocess.run([sys.executable,str(CLI),"mcp"],input=req,text=True,capture_output=True,env=self.env)
        self.assertEqual({x["name"] for x in json.loads(p.stdout)["result"]["tools"]},{"send_message","reply_message"})

if __name__=="__main__":
    unittest.main()
