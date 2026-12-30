import fcntl
import http.client
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest

CLI = Path(__file__).resolve().parents[1] / "dashboard.py"
MID="123456789abc"

class Dashboard(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.root=Path(self.tmp.name)
        self.folder=self.root/"messages"/MID;self.folder.mkdir(parents=True)
        self.state={"id":MID,"conversation_id":"conversation","sender":{"agent":"codex","session":"source"},
                    "recipient":{"agent":"pi","session":"target"},"text":"Hello peer","status":"running",
                    "created_at":"2025-01-01T10:00:00+00:00","updated_at":"2025-01-01T10:01:00+00:00"}
        self.save()
        self.lock=(self.folder/"worker.lock").open("w");fcntl.flock(self.lock,fcntl.LOCK_EX)
        events=[{"type":"progress","message":"Doing work"},{"type":"message_update","private":"PRIVATE REASONING"},
                {"type":"tool_execution_end","toolCallId":"1","toolName":"bash",
                 "result":{"content":[{"type":"text","text":"OK\napi_key=synthetic_hidden"}]}}]
        (self.folder/"agent.jsonl").write_text("\n".join(json.dumps(e) for e in events)+"\n{unfinished")
        env=dict(os.environ,AGENT_COLLAB_STATE=str(self.root),AGENT_COLLAB_DASHBOARD_PORT="0")
        self.proc=subprocess.Popen([sys.executable,str(CLI),"serve"],env=env,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
        ep=self.root/"dashboard"/"endpoint.json";until=time.monotonic()+5
        while not ep.exists() and time.monotonic()<until:time.sleep(.03)
        self.endpoint=json.loads(ep.read_text())
    def tearDown(self):
        self.proc.terminate();self.proc.wait(timeout=5);self.lock.close();self.tmp.cleanup()
    def save(self):
        (self.folder/"state.json").write_text(json.dumps(self.state))
    def get(self,path,auth=True,host=None):
        conn=http.client.HTTPConnection("127.0.0.1",self.endpoint["port"],timeout=3);headers={}
        if auth:headers["Authorization"]="Bearer "+self.endpoint["token"]
        if host:headers["Host"]=host
        conn.request("GET",path,headers=headers);r=conn.getresponse();result=r.status,r.read().decode();conn.close();return result
    def test_read_only_capability(self):
        self.assertEqual(self.get("/",False)[0],200)
        self.assertEqual(self.get("/api/messages",False)[0],401)
        self.assertEqual(self.get("/api/messages",True,"evil.test")[0],403)
        self.assertEqual(self.get("/api/messages/../../state.json")[0],404)
        self.assertEqual(self.get("/api/messages")[0],200)
    def test_message_state_and_private_event_filter(self):
        status,data=self.get("/api/messages/"+MID);self.assertEqual(status,200)
        self.assertNotIn("PRIVATE REASONING",data);self.assertNotIn("synthetic_hidden",data)
        self.assertEqual(json.loads(data)["sender"]["agent"],"codex")
        localized=json.loads(data)
        self.assertEqual(localized["activity_en"], "bash finished")
        self.assertEqual(localized["events"][-1]["title_en"], "bash finished")
        self.assertIn("Doing work", [e["title_en"] for e in localized["events"]])
        self.state.update(status="responded",result={"text":"A free-form response"})
        self.save();self.assertEqual(json.loads(self.get("/api/messages/"+MID)[1])["result_text"],"A free-form response")
    def test_conversation_receipt_does_not_infer_business_completion(self):
        self.state.update(status="completed", expect_reply=True, title="Friendly title")
        self.save()
        rid="abcdef123456";folder=self.root/"messages"/rid;folder.mkdir()
        child={"id":rid,"conversation_id":"conversation","sender":self.state["recipient"],
               "recipient":self.state["sender"],"reply_to":MID,"expect_reply":False,
               "text":"**Actual peer reply**","status":"queued",
               "created_at":"2026-12-29T10:02:00+00:00","updated_at":"2026-12-29T10:02:01+00:00"}
        (folder/"state.json").write_text(json.dumps(child))
        c=json.loads(self.get("/api/conversations/conversation")[1])
        self.assertEqual(c["kind"],"returned")
        self.assertIn("尚未确认",c["description"])
        self.assertEqual(c["label_en"],"Returned to Codex")
        self.assertIn("not confirmed",c["description_en"])
        self.assertEqual(c["title"],"Friendly title")
        self.assertEqual(c["latest_reply_id"],rid)
        self.assertNotIn("text",c["messages"][0])
        (folder/"receipt.json").write_text(json.dumps({"received_at":"2026-12-29T10:03:00+00:00"}))
        c=json.loads(self.get("/api/conversations/conversation")[1])
        self.assertEqual(c["kind"],"received")
        self.assertIn("原会话",c["description"])
        self.assertEqual(c["label_en"],"Codex received")
        self.assertIn("original conversation",c["description_en"])
        self.assertEqual(json.loads(self.get("/api/messages/"+rid)[1])["activity"],"接收方已确认收到")

    def test_tool_invocations_collapse_by_id(self):
        events=[
            {"type":"tool_execution_start","toolCallId":"a","toolName":"bash","args":{"command":"echo first"}},
            {"type":"tool_execution_start","toolCallId":"b","toolName":"bash","args":{"command":"echo second"}},
            {"type":"tool_execution_end","toolCallId":"b","toolName":"bash","isError":True,
             "result":{"content":[{"type":"text","text":"failed"}]}},
            {"type":"tool_execution_end","toolCallId":"a","toolName":"bash","durationMs":42,
             "result":{"content":[{"type":"text","text":"first output"}]}},
            {"type":"tool_execution_start","toolCallId":"c","toolName":"bash","args":{"command":"echo third"}},
            {"type":"item.started","item":{"id":"item_1","type":"command_execution","command":"echo codex"}},
            {"type":"item.completed","item":{"id":"item_1","type":"command_execution","exit_code":0,"aggregated_output":"codex output"}},
        ]
        (self.folder/"agent.jsonl").write_text("\n".join(map(json.dumps,events))+"\n")
        data=json.loads(self.get("/api/messages/"+MID)[1])
        rows=data["events"]
        self.assertEqual([r["kind"] for r in rows],["error","end","start","end"])
        self.assertEqual([r["detail"] for r in rows],["echo second","echo first","echo third","echo codex"])
        self.assertEqual(rows[1]["output"],"first output")
        self.assertEqual(rows[1]["duration_ms"],42)
        self.assertEqual(rows[-1]["output"],"codex output")
        self.assertEqual(data["recent_tool_ends"],3)
        self.assertEqual(data["recent_tool_errors"],1)

    def test_missing_invocation_id_is_not_guessed(self):
        events=[
            {"type":"tool_execution_start","toolName":"bash","args":{"command":"echo one"}},
            {"type":"tool_execution_end","toolName":"bash"},
            {"type":"tool_execution_start","toolName":"bash","args":{"command":"echo two"}},
        ]
        (self.folder/"agent.jsonl").write_text("\n".join(map(json.dumps,events))+"\n")
        rows=json.loads(self.get("/api/messages/"+MID)[1])["events"]
        self.assertEqual([r["kind"] for r in rows],["start","end","start"])

    def test_history_survives_large_output_and_completion(self):
        log=self.folder/"agent.jsonl"
        log.write_text("")
        def append(*events):
            with log.open("a") as f:
                for event in events:
                    f.write(json.dumps(event)+"\n")
        def rows():
            return json.loads(self.get("/api/messages/"+MID)[1])["events"]
        # More than the old 20-row limit, with later raw model output far beyond
        # the old 512 KiB tail. Each invocation stays visible across polls.
        for n in range(30):
            key=str(n)
            append({"type":"tool_execution_start","toolCallId":key,"toolName":"bash","args":{"command":f"echo {n}"}})
            running=rows()
            self.assertEqual(len(running),n+1)
            self.assertEqual(running[-1]["kind"],"start")
            append({"type":"tool_execution_end","toolCallId":key,"toolName":"bash","isError":n==5})
            finished=rows()
            self.assertEqual(len(finished),n+1)
            self.assertEqual(finished[-1]["kind"],"error" if n==5 else "end")
        append({"type":"message_update","private":"x"*1024*1024})
        self.assertEqual(rows(),finished)
        append({"type":"agent_end","private":"y"*1024*1024})
        self.state.update(status="responded",result={"text":"Done"})
        self.save()
        self.assertEqual(rows(),finished)
        # Every original invocation is recoverable when a new dashboard starts.
        self.proc.terminate();self.proc.wait(timeout=5)
        ep=self.root/"dashboard"/"endpoint.json";ep.unlink()
        env=dict(os.environ,AGENT_COLLAB_STATE=str(self.root),AGENT_COLLAB_DASHBOARD_PORT="0")
        self.proc=subprocess.Popen([sys.executable,str(CLI),"serve"],env=env,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
        until=time.monotonic()+5
        while not ep.exists() and time.monotonic()<until:time.sleep(.03)
        self.endpoint=json.loads(ep.read_text())
        self.assertEqual(rows(),finished)

    def test_partial_line_is_processed_once_when_complete(self):
        log=self.folder/"agent.jsonl"
        start={"type":"tool_execution_start","toolCallId":"1","toolName":"bash","args":{"command":"echo hi"}}
        log.write_text(json.dumps(start)+"\n")
        data=lambda:json.loads(self.get("/api/messages/"+MID)[1])
        self.assertEqual(data()["events"][0]["kind"],"start")
        end=json.dumps({"type":"tool_execution_end","toolCallId":"1","toolName":"bash"})
        with log.open("a") as f:f.write(end[:20])
        self.assertEqual(data()["events"][0]["kind"],"start")
        with log.open("a") as f:f.write(end[20:]+"\n")
        for _ in range(3):
            d=data()
            self.assertEqual(len(d["events"]),1)
            self.assertEqual(d["events"][0]["kind"],"end")
            self.assertEqual(d["recent_tool_ends"],1)

    def test_interruption_is_read_only(self):
        fcntl.flock(self.lock,fcntl.LOCK_UN)
        self.assertTrue(json.loads(self.get("/api/messages/"+MID)[1])["interrupted"])
        self.assertEqual(json.loads((self.folder/"state.json").read_text())["status"],"running")

if __name__=="__main__":
    unittest.main()
