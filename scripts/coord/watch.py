#!/usr/bin/env python3
"""정해진 시간마다 도는 감시, 아침 알림, 주간 지표입니다. 모델을 쓰지 않습니다. 사용법: watch.py [--digest | --report]"""
import os
import statistics
import sys
import urllib.error
import urllib.parse
from datetime import datetime, timedelta, timezone
from enum import StrEnum

sys.dont_write_bytecode = True  # checkout에 __pycache__를 남기지 않습니다

from coordlib import TEAM_REVIEW, GitHub, assignee, labels, linked_ticket, load_config, meta, notify, project_repos, timestamp

WAITING = {"needs-human": "사람 판단", "status:lead-approval": "배정 대기", "status:question": "질문", "status:handoff": "인계", "status:rejected": "거절"}


class Digest(StrEnum):
    """일일 요약 알림 문구입니다. 0건일 때도 머리글만 보냅니다."""
    HEADER = "사람이 볼 것 {count}건"
    ROW = "- #{number} {title} ({why}) {url}"


def ci_failures(gh, cfg, branch):
    query = urllib.parse.urlencode({"branch": branch, "status": "failure", "per_page": 1})
    try:
        return gh.call("GET", f"actions/workflows/{cfg['git']['ci_workflow']}/runs?{query}").get("total_count", 0)
    except urllib.error.HTTPError as exc:  # 워크플로 이름이 달라도 나머지 감시는 계속합니다.
        print(f"CI 기록을 읽지 못했습니다: {exc.code}")
        return 0


def watch(gh, cfg, now):
    limits, lead = cfg["limits"], cfg["team"]["lead"]
    stall = timedelta(minutes=limits.getint("stall_minutes"))
    pulls = [(client, p) for client in project_repos(gh, cfg) for p in client.pulls()]
    by_ticket = {linked_ticket(p): p for _, p in pulls}
    for issue in gh.issues(label="status:in-progress"):
        number, pr = issue["number"], by_ticket.get(issue["number"])
        pr_time = timestamp(pr["updated_at"]) if pr else None
        if "stalled" in labels(issue):
            if pr_time and now - pr_time < stall:
                gh.remove_label(number, "stalled")
        elif now - max(timestamp(issue["updated_at"]), pr_time or timestamp(issue["updated_at"])) > stall:
            gh.add_label(number, "stalled")
            gh.comment(number, f"@{assignee(issue)} 활동이 {limits['stall_minutes']}분 넘게 없습니다. 막혔으면 `QUESTION:`, 한도가 찼으면 `HANDOFF:` 댓글을 남겨 주세요.")
            notify(f"#{number} 정지 의심: {issue['title']} (@{assignee(issue)})")
    for client, pr in pulls:
        if pr["draft"]:
            continue
        number = pr["number"]
        # 자동 리뷰는 사람 리뷰가 아니므로 대기 시간과 왕복 수에 넣지 않습니다.
        reviews = [r for r in client.call("GET", f"pulls/{number}/reviews?per_page=100") if TEAM_REVIEW not in (r.get("body") or "")]
        if not reviews and now - timestamp(pr["updated_at"]) > timedelta(hours=limits.getint("review_wait_hours")) and "review-nudged" not in labels(pr):
            client.add_label(number, "review-nudged")
            client.comment(number, f"리뷰 대기가 {limits['review_wait_hours']}시간을 넘었습니다. @{lead} 리뷰어를 정해 주세요.")
            notify(f"PR {client.repo}#{number} 리뷰 대기: {pr['title']}")
        rounds = sum(r["state"] == "CHANGES_REQUESTED" for r in reviews)
        failures = ci_failures(client, cfg, pr["head"]["ref"])
        if (rounds > limits.getint("review_rounds") or failures > limits.getint("ci_rounds")) and "needs-human" not in labels(pr):
            client.add_label(number, "needs-human")
            client.comment(number, f"수정 왕복이 상한을 넘었습니다(리뷰 {rounds}회, CI 실패 {failures}회). @{lead} 범위를 다시 정해 주세요.")
            notify(f"PR {client.repo}#{number} 왕복 상한 초과 (@{lead})")


def digest(gh, cfg, now):
    """사람이 볼 것만 하루 한 번 모아 알립니다. 0건이어도 보냅니다. 알림이 없는 것 자체가 예약 실행 누락의 신호입니다."""
    rows = {}
    for client in project_repos(gh, cfg):
        for name, why in WAITING.items():
            for item in client.call("GET", f"issues?state=open&per_page=100&labels={urllib.parse.quote(name)}"):
                rows.setdefault((client.repo, item["number"]), (item, why))
    listing = [Digest.ROW.format(number=n, title=item["title"], why=why, url=item.get("html_url", "")).rstrip() for (_, n), (item, why) in sorted(rows.items())]
    notify("\n".join([Digest.HEADER.format(count=len(rows))] + listing))


def human(item, author):
    """자동 리뷰, 봇, 작성자 자신의 글은 사람 리뷰로 치지 않습니다."""
    login = (item.get("user") or {}).get("login", "")
    bot = (item.get("user") or {}).get("type") == "Bot" or login.endswith("[bot]")
    return TEAM_REVIEW not in (item.get("body") or "") and not bot and login != author


def review_facts(client, pr):
    """병합된 PR 하나의 (사람의 첫 리뷰까지 걸린 시간, 사람 승인 수, 코멘트 없는 승인 수)입니다. 시간은 Ready로 바꾼 때부터 측정합니다."""
    author = pr["user"]["login"]
    reviews = [r for r in client.pages(f"pulls/{pr['number']}/reviews") if human(r, author)]
    talked = {(c.get("user") or {}).get("login") for c in client.pages(f"pulls/{pr['number']}/comments") if human(c, author)}
    talked |= {(r.get("user") or {}).get("login") for r in reviews if (r.get("body") or "").strip()}
    approvals = [r for r in reviews if r.get("state") == "APPROVED"]
    silent = sum((r.get("user") or {}).get("login") not in talked for r in approvals)
    times = [timestamp(r["submitted_at"]) for r in reviews if r.get("submitted_at")]
    if not times:
        return None, len(approvals), silent
    first = min(times)
    ready = [timestamp(e["created_at"]) for e in client.pages(f"issues/{pr['number']}/events") if e.get("event") == "ready_for_review" and timestamp(e["created_at"]) <= first]
    start = max(ready) if ready else timestamp(pr["created_at"])
    return (first - start).total_seconds() / 3600, len(approvals), silent


def report(gh, cfg, now):
    """주간 지표입니다. 완료 단위와 리뷰의 두께를 봅니다. 줄 수, 커밋 수, AI가 쓴 비중은 집계하지 않습니다. 그것이 목표가 되면 리뷰가 얇아집니다."""
    week = now - timedelta(days=7)
    since = week.strftime("%Y-%m-%dT%H:%M:%SZ")
    auto = [x for x in gh.call("GET", f"issues?state=all&labels=route:auto&per_page=100&since={since}") if "pull_request" not in x and timestamp(x["created_at"]) >= week]
    rejected = sum("was-rejected" in labels(x) for x in auto)
    rate = rejected / len(auto) if auto else 0.0
    done = sum(1 for x in gh.call("GET", f"issues?state=closed&per_page=100&since={since}") if "pull_request" not in x and meta(x) and x.get("state_reason") == "completed" and timestamp(x.get("closed_at") or x["updated_at"]) >= week)
    merged = [(client, p) for client in project_repos(gh, cfg) for p in client.call("GET", "pulls?state=closed&sort=updated&direction=desc&per_page=100") if p.get("merged_at") and timestamp(p["merged_at"]) >= week]
    hours = [(timestamp(p["merged_at"]) - timestamp(p["created_at"])).total_seconds() / 3600 for _, p in merged]
    median = f"{statistics.median(hours):.1f}시간" if hours else "없음"
    reverts = sum(p["title"].startswith("Revert") for _, p in merged)
    facts = [review_facts(client, p) for client, p in merged]
    waits = [w for w, _, _ in facts if w is not None]
    wait = f"{statistics.median(waits):.1f}시간" if waits else "없음"
    unapproved = sum(n == 0 for _, n, _ in facts)
    approved, silent = sum(n for _, n, _ in facts), sum(s for _, _, s in facts)
    lines = [
        f"자동 배정 {len(auto)}건, 거절 {rejected}건({rate:.0%})",
        f"끝난 티켓 {done}건, 병합 PR {len(merged)}건(되돌리기 {reverts}건), PR 수명 중앙값 {median}",
        f"사람의 첫 리뷰까지 중앙값 {wait}(Ready부터), 사람 승인 없이 병합 {unapproved}건",
        f"사람 승인 {approved}건 중 코멘트 없는 승인 {silent}건(본문과 인라인 코멘트 없음)",
        f"리뷰 대기 티켓 {len(gh.issues(label='status:in-review'))}건(상한 {cfg['limits']['review_queue']})",
    ]
    if rate > cfg["limits"].getfloat("reject_rate"):
        lines.append("거절률이 상한을 넘었습니다. `.coord/config.ini`의 `assign_by`를 human으로 바꿔 사람이 배정하세요.")
    text = "**코디네이터 주간 지표**\n" + "\n".join(f"- {x}" for x in lines)
    notify(text)
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as f:
            f.write(text + "\n")


if __name__ == "__main__":
    client, config, moment = GitHub(), load_config(), datetime.now(timezone.utc)
    (report if "--report" in sys.argv else digest if "--digest" in sys.argv else watch)(client, config, moment)
