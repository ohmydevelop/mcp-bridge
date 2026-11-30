def run(args, ctx):
    import datetime
    import html
    from collections import Counter

    user = ctx.call_tool("devboard/current_user", {"fields": ["username"]})["username"]
    cards = [("assigned_issues", "指派给我"), ("review_issues", "需要我评审"), ("ready_for_task", "待拆 Task")]
    closed = {"done", "resolved", "closed", "cancelled", "canceled", "archived"}
    labels = {"Todo": "待处理", "In Progress": "进行中", "Review": "评审中"}
    rows = {}
    for key, reason in cards:
        card = ctx.call_tool("devboard/workbench_card", {"card_id": key, "all": True, "limit": 1000})
        if len(card["items"]) < card["total"]:
            raise ValueError("Incomplete workbench card: " + key)
        for issue in card["items"]:
            if issue["status"].lower() in closed or (key == "ready_for_task" and issue.get("assignee") != user):
                continue
            _, reasons = rows.setdefault(issue["id"], (issue, []))
            if reason not in reasons:
                reasons.append(reason)
    ordered = sorted(rows.values(), key=lambda row: row[0].get("updated_at", ""), reverse=True)
    counts = Counter(labels.get(issue["status"], issue["status"]) for issue, _ in ordered)
    stamp = datetime.datetime.fromisoformat(args["scheduled_at"].replace("Z", "+00:00"))
    local = stamp.astimezone(datetime.timezone(datetime.timedelta(hours=8)))
    def cell(value):
        return html.escape(" ".join(str(value).splitlines())).replace("|", "&#124;")
    lines = ["# DevBoard 待处理 Issue", "", f"更新时间 {local:%Y-%m-%d %H:%M:%S}（上海） · 共 {len(rows)} 项", "",
             "| 状态 | 数量 |", "| --- | ---: |"]
    lines.extend(f"| {cell(status)} | {count} |" for status, count in counts.items())
    if not rows:
        lines.append("| 暂无待处理 Issue | 0 |")
    lines.extend(["", "| Issue | 标题 | 状态 | 处理原因 |", "| --- | --- | --- | --- |"])
    for issue, reasons in ordered:
        cells = [issue["issue_key"], issue["title"], labels.get(issue["status"], issue["status"]), "、".join(reasons)]
        lines.append("| " + " | ".join(map(cell, cells)) + " |")
    return {"action": "notify", "data": {"markdown": "\n".join(lines) + "\n"}}
