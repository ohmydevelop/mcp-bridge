"""Durable review of completed runs. Each queue belongs to one trigger and adapter."""
import argparse
from contextlib import closing
import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import time

from journal import Journal

def enqueue(journal, trigger, delivery):
    event = delivery["event"]
    data = event["data"]
    if delivery["source_id"] != "bridge.builtin" or event["name"] != "trigger.run.completed" or data["trigger_id"] != trigger:
        raise ValueError("unexpected review event")
    with closing(journal.connect()) as db, db:
        db.execute("INSERT OR IGNORE INTO jobs VALUES(?,'pending',NULL)", (data["run_id"],))

def process(journal, client, trigger, adapter, propose):
    with closing(journal.connect()) as db:
        row = db.execute("SELECT run FROM jobs WHERE status='pending' ORDER BY rowid LIMIT 1").fetchone()
    if not row:
        return False
    run, = row
    state = client.call("get_trigger", trigger_id=trigger)
    receipt = client.call("get_trigger", trigger_id=trigger, run_id=run)
    version = receipt["suite_revision"]
    recent = receipt.get("suite_review", {})
    if recent.get("run_id") == run and recent.get("suite_revision") == version:
        report = recent
    elif version != state["trigger"]["suite_revision"] or receipt["handler"] != state["trigger"]["handler"]:
        report = {"decision": "stale"}
    elif "result" not in receipt.get("processing", {}):
        report = {"decision": "no_result"}
    else:
        evidence = adapter.evidence(receipt)
        expected = adapter.expected(evidence)
        actual = receipt["processing"]["result"]
        if actual == expected:
            report = {"decision": "no_gap"}
        else:
            # Only the input is supplied by the proposer. The trusted adapter labels it.
            proposed = propose({"input": evidence, "expected": expected, "actual": actual})
            case = adapter.replay_case(proposed)
            report = client.call("review_trigger_suite", trigger_id=trigger, run_id=run,
                                 trigger_revision=state["revision"], suite_revision=version,
                                 expected=expected, proposal=case)
    with closing(journal.connect()) as db, db:
        db.execute("UPDATE jobs SET status=?,report=? WHERE run=? AND status='pending'",
                   (report["decision"], json.dumps(report), run))
    return True

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, required=True)
    parser.add_argument("--trigger", required=True)
    parser.add_argument("--enqueue", action="store_true")
    parser.add_argument("--once", action="store_true", help="handle one queued run and exit")
    parser.add_argument("--adapter", type=Path)
    parser.add_argument("--state", type=Path)
    parser.add_argument("--binary", type=Path)
    parser.add_argument("--proposer", nargs=argparse.REMAINDER)
    args = parser.parse_args()
    journal = Journal(args.db, [])
    if args.enqueue:
        enqueue(journal, args.trigger, json.load(sys.stdin))
        return
    if not all((args.adapter, args.state, args.binary, args.proposer)):
        parser.error("worker requires --adapter, --state, --binary and --proposer COMMAND")
    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tests"))
    import acceptance
    acceptance.binary = str(args.binary.resolve())
    spec = importlib.util.spec_from_file_location("business_adapter", args.adapter)
    adapter = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(adapter)
    def propose(request):
        result = subprocess.run(args.proposer, input=json.dumps(request), check=True,
                                capture_output=True, text=True, timeout=180)
        return json.loads(result.stdout)
    while True:
        with closing(journal.connect()) as db:
            job = db.execute("SELECT run FROM jobs WHERE status='pending' ORDER BY rowid LIMIT 1").fetchone()
        if job:
            try:
                with closing(acceptance.Agent(args.state)) as client:
                    process(journal, client, args.trigger, adapter, propose)
            except Exception as exc:
                journal.failed_attempt(job[0], type(exc).__name__)
                if args.once: raise
                time.sleep(2)
        elif not args.once:
            time.sleep(.5)
        if args.once:return

if __name__ == "__main__":
    main()
