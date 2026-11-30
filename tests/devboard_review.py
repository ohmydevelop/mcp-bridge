"""Reproduce a missed business fault, promote the suite, restart, then approve a fix."""
from contextlib import closing
import json
import os
from pathlib import Path
import secrets
import socket
import subprocess
import sys
import tempfile
import urllib.request

import acceptance
from acceptance import Agent, eventually
ROOT = Path(__file__).resolve().parents[1]
PILOT = ROOT / "examples/devboard-review"
sys.path[:0] = [str(PILOT), str(ROOT / "examples/qa-maintenance")]
import adapter
import suite_worker
from journal import Journal

def sample(number, overlap=True):
    def issue(key, status="Todo", assignee="operator"):
        return {"id":key,"issue_key":"DB-"+key,"status":status,"assignee":assignee,
                "updated_at":key,"title":"sample | <"+key+">"}
    target = issue(str(number))
    lists = [[target,issue("closed","Done")],[target] if overlap else [],[issue("other",assignee="another"),issue("zz","Review")]]
    return {"username":"operator","scheduled_at":f"2026-01-{number:02}T22:00:00Z",
            "cards":{key:{"items":items,"total":len(items)} for key,items in zip(adapter.CARDS,lists)}}

def source(path):
    for line in sys.stdin:
        req=json.loads(line)
        if "id" not in req:continue
        if req["method"]=="initialize":
            res={"protocolVersion":"2025-06-18","capabilities":{"tools":{}},"serverInfo":{"name":"devboard","version":"1"}}
        elif req["method"]=="tools/list":
            res={"tools":[{"name":n,"inputSchema":{"type":"object"},"annotations":{"readOnlyHint":True}}
                          for n in ("current_user","workbench_card")]}
        elif req["method"]=="tools/call":
            snap=json.loads(path.read_text())
            params=req["params"]
            val={"username":snap["username"]} if params["name"]=="current_user" else snap["cards"][params["arguments"]["card_id"]]
            res={"content":[{"type":"text","text":json.dumps(val)}],"structuredContent":val}
        else:res={}
        print(json.dumps({"jsonrpc":"2.0","id":req["id"],"result":res}),flush=True)

def exercise(tmp, proposer=None):
    state=tmp/"state"
    token=secrets.token_hex(24)
    with socket.socket() as probe:
        probe.bind(("127.0.0.1",0))
        addr=f"127.0.0.1:{probe.getsockname()[1]}"
    env={**os.environ,"BRIDGE_MASTER_KEY":secrets.token_hex(32),"BRIDGE_TOKENS":json.dumps({"other":token})}
    def start():
        proc=subprocess.Popen([acceptance.binary,"serve","-data",state,"-listen",addr],env=env)
        def ready():
            try:
                with urllib.request.urlopen("http://"+addr+"/healthz",timeout=1) as r:return r.status==200
            except OSError:return False
        eventually(ready)
        return proc
    trigger="devboard-report"
    snapshot=tmp/"snapshot.json"
    snapshot.write_text(json.dumps(sample(3)))
    report=tmp/"report.md"
    queue=tmp/"review.sqlite"
    journal=Journal(queue,[])
    worker=Path(suite_worker.__file__)
    good=(PILOT/"handler.py").read_text()
    bad=good.replace("if reason not in reasons:", "if not reasons:")
    another=good.replace('"、".join(reasons)', '"、".join(reasons[-1:])')
    uses=["devboard/current_user","devboard/workbench_card"]
    proc=start()
    try:
        with closing(Agent(state)) as a:
            a.call("bridge_create_source",source={"id":"devboard","type":"stdio","command":sys.executable,"args":[str(Path(__file__).resolve()),"--source",str(snapshot)]})
            for name,cmd in [("report",[str(PILOT/"write_report.py"),str(report)]),("enqueue",[str(worker),"--db",str(queue),"--trigger",trigger,"--enqueue"])]:
                a.call("bridge_save_destination",destination={"id":name,"type":"cli_process","command":sys.executable,"args":cmd,"cwd":str(tmp),"input_format":"json"},revision=0)
            def save(name,script,revision=0):
                return a.call("bridge_save_tool",name=name,description="DevBoard replay "+name,input_schema={"type":"object"},uses=uses,script=script,revision=revision)
            base=save("daily",bad)
            defect=save("drops_first",another)
            control=save("reference",good)
            policy={"mode":"manual","metric":"reads","holdout":[adapter.replay_case(sample(1,False))],
                    "blind":[adapter.replay_case(sample(9))],"defects":[defect],"controls":[control]}
            a.call("save_trigger",trigger_id=trigger,destination_id="report",when={"type":"schedule","cron":"0 0 1 1 *","timezone":"UTC"},handler=base,replay=True,promotion=policy)
            a.call("save_trigger",trigger_id="maintain",destination_id="enqueue",when={"type":"event","source_id":"bridge.builtin","event_name":"trigger.run.completed","filter":{"trigger_id":trigger}})
            get=lambda:a.call("get_trigger",trigger_id=trigger)
            run=a.call("run_trigger_now",trigger_id=trigger)["run_id"]
            eventually(report.exists)
            def queued():
                with closing(journal.connect()) as db:return db.execute("SELECT 1 FROM jobs WHERE run=?",(run,)).fetchone()
            eventually(queued)
            before=report.read_text(encoding="utf-8")
            fix=save("daily",good,1)
            eventually(lambda:get().get("review"))
            proposer_cmd=([sys.executable,str(worker.parent/"propose_input.py"),proposer] if proposer
                          else [sys.executable,str(Path(__file__).resolve()),"--propose"])
            command=[sys.executable,str(worker),"--db",str(queue),"--trigger",trigger,"--once","--adapter",str(PILOT/"adapter.py"),
                     "--state",str(state),"--binary",acceptance.binary,"--proposer",*proposer_cmd]
            subprocess.run(command,check=True,timeout=200)
            # Recover the gap between committing a suite in Bridge and acknowledging the local job.
            with closing(journal.connect()) as db, db:
                db.execute("UPDATE jobs SET status='pending',report=NULL WHERE run=?",(run,))
            subprocess.run(command,check=True,timeout=15)
            result=get()
            assert result["suite_review"]["decision"]=="promoted",result
            assert result["trigger"]["handler"]==base
        proc.terminate();proc.wait(timeout=10);proc=start()
        with closing(Agent(state)) as a:
            def pending():
                review=get().get("review",{})
                return review if review.get("suite_revision")==2 and review["decision"]=="pending_approval" else None
            review=eventually(pending)
            assert review["baseline_cost"]==review["candidate_cost"]
            assert report.read_text(encoding="utf-8")==before
            def decide(review, decision, client=a):
                try:
                    return client.rpc("tools/call",{"name":"review_trigger_candidate","arguments":{"trigger_id":trigger,"review_id":review["review_id"],"decision":decision}})
                except urllib.error.HTTPError as exc:
                    return {"isError": True, "detail":exc.read().decode()}
                except RuntimeError as exc:
                    return {"isError": True, "detail":str(exc)}
            other=acceptance.HttpAgent("http://"+addr,token)
            assert "trigger unavailable" in str(decide(review,"approve",other))
            assert decide(review,"reject")["structuredContent"]["decision"]=="rejected"
            assert decide(review,"approve")["isError"]
            assert get()["trigger"]["handler"]==base
            fix=save("daily",good+"\n# reviewed again",2)
            def wait_candidate(version):
                return eventually(lambda:(r:=get().get("review",{})).get("revision")==version and r.get("decision")=="pending_approval" and r)
            older=wait_candidate(3)
            fix=save("daily",good+"\n# final correction",3)
            assert decide(older,"approve")["isError"]
            review=wait_candidate(4)
            approve={"trigger_id":trigger,"review_id":review["review_id"],"decision":"approve"}
            assert a.call("review_trigger_candidate",**approve)==a.call("review_trigger_candidate",**approve)
            assert get()["trigger"]["handler"]==fix
            run=a.call("run_trigger_now",trigger_id=trigger)["run_id"]
            def receipt():
                r=a.call("get_trigger",trigger_id=trigger,run_id=run)
                return r if r.get("delivery_result") else None
            r=eventually(receipt)
            expected=adapter.expected(adapter.evidence(r))
            assert report.read_text(encoding="utf-8")==expected["data"]["markdown"] and r["suite_revision"]==2
            markdown=report.read_text(encoding="utf-8")
            assert "| DB-3 | sample &#124; &lt;3&gt; | 待处理 | 指派给我、需要我评审 |" in markdown
            assert markdown.index("| DB-zz")<markdown.index("| DB-3") and "DB-closed" not in markdown and "DB-other" not in markdown
            assert "| 评审中 | 1 |" in markdown and "| 待处理 | 1 |" in markdown
            assert r["handler"]==fix and r["processing"]["reads"]==4
            previous=report.read_bytes()
            short=sample(8)
            short["cards"]["assigned_issues"]["total"]+=1
            snapshot.write_text(json.dumps(short))
            failed=a.call("run_trigger_now",trigger_id=trigger)["run_id"]
            eventually(lambda:a.call("get_trigger",trigger_id=trigger,run_id=failed)["status"]=="failed")
            assert report.read_bytes()==previous
            current=get()["revision"]
            a.call("save_trigger",trigger_id=trigger,revision=current,handler=base,promotion={"enabled":False})
            assert get()["trigger"]["handler"]==base
            return {"proposer":"codex" if proposer else "fixture","data_source":"synthetic DevBoard cards","next_run_reads":r["processing"]["reads"],"next_run_suite":r["suite_revision"],"suite_review":result["suite_review"],"handler_review":review,"approved_handler":fix,"rollback_verified":True,"final_run":run}
    finally:
        proc.terminate();proc.wait(timeout=10)

if __name__=="__main__":
    if "--propose" in sys.argv:print(json.dumps(sample(5)))
    elif "--source" in sys.argv:source(Path(sys.argv[-1]))
    else:
        with tempfile.TemporaryDirectory() as tmp:
            print(json.dumps(exercise(Path(tmp), sys.argv[2] if sys.argv[1:2]==["--codex"] else None),ensure_ascii=False,indent=2))
