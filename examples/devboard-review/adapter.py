"""Independent reference renderer for the three-card DevBoard contract."""
from collections import Counter
from datetime import datetime, timedelta, timezone
from html import escape

CARDS = {"assigned_issues": "指派给我", "review_issues": "需要我评审", "ready_for_task": "待拆 Task"}

def evidence(receipt):
    calls = receipt["processing"]["calls"]
    cards = {c["arguments"]["card_id"]: c["response"] for c in calls if c["tool_id"] == "devboard/workbench_card"}
    user = next(c["response"]["username"] for c in calls if c["tool_id"] == "devboard/current_user")
    return {"scheduled_at": receipt["arguments"]["scheduled_at"], "username": user, "cards": cards}

def expected(sample):
    groups = {}
    for card in CARDS:
        page = sample["cards"][card]
        if len(page["items"]) < page["total"]:
            raise ValueError("incomplete input")
        groups[card] = {r["id"]: r for r in page["items"] if
                        r["status"].casefold() not in ("archived", "closed", "resolved", "done", "canceled", "cancelled")
                        and (card != "ready_for_task" or r.get("assignee") == sample["username"])}
    rows = {}
    for group in groups.values():
        for key, issue in group.items():
            rows.setdefault(key, issue)
    counts = Counter()
    body = []
    def row(values):
        cells = [escape(" ".join(str(v).splitlines())).replace("|", "&#124;") for v in values]
        return "| " + " | ".join(cells) + " |"
    for key in sorted(rows, key=lambda k: rows[k].get("updated_at", ""), reverse=True):
        issue = rows[key]
        status = {"Todo":"待处理", "In Progress":"进行中", "Review":"评审中"}.get(issue["status"], issue["status"])
        counts[status] += 1
        body.append(row([issue["issue_key"], issue["title"], status, "、".join(CARDS[c] for c in CARDS if key in groups[c])]))
    when = datetime.fromisoformat(sample["scheduled_at"].replace("Z", "+00:00")).astimezone(timezone(timedelta(hours=8)))
    lines = ["# DevBoard 待处理 Issue", "", f"更新时间 {when:%Y-%m-%d %H:%M:%S}（上海） · 共 {len(rows)} 项",
             "", "| 状态 | 数量 |", "| --- | ---: |"]
    lines.extend(row(pair) for pair in (counts or {"暂无待处理 Issue": 0}).items())
    lines.extend(["", "| Issue | 标题 | 状态 | 处理原因 |", "| --- | --- | --- | --- |"])
    return {"action": "notify", "data": {"markdown": "\n".join(lines + body) + "\n"}}

def replay_case(sample):
    calls = [{"tool_id":"devboard/current_user", "arguments":{"fields":["username"]},
              "response":{"username": sample["username"]}}]
    calls.extend({"tool_id":"devboard/workbench_card", "arguments":{"card_id":key,"all":True,"limit":1000},
                  "response": sample["cards"][key]} for key in CARDS)
    return {"arguments":{"scheduled_at":sample["scheduled_at"]},"calls":calls,"expected":expected(sample)}
