#!/usr/bin/env python3
"""nightly 점검 결과를 GitHub에 남깁니다. 모델을 쓰지 않습니다. 사용법: night.py <결과 폴더>
설정의 mode가 observe면 이슈 1개에 기록만 하고, issue면 문제마다 티켓을 승인 대기로 만듭니다.
기능 목록의 누락과 코드 오너가 없는 파일도 함께 보고합니다. 기록은 이번 주 당번에게 배정하고, 임시 병합 테스트가 찾은 문제는 해당 PR에 알립니다."""
import functools
import hashlib
import json
import os
import re
import sys
import urllib.error
from datetime import date
from http import HTTPStatus
from pathlib import Path

sys.dont_write_bytecode = True  # checkout에 __pycache__를 남기지 않습니다

from coordlib import ROOT, GitHub, csv, load_config, notify, run_url
from promises import gaps
from review import clean, failure_reason, parse_findings, read_result, said

MARK = re.compile(r"<!-- night:([0-9a-f]+) -->")
MAX_FINDINGS = 20
MAX_PR_NOTES = 10


def duty(cfg, today=None):
    """이번 주 당번입니다. [night] duty 순서대로 월요일마다 바뀝니다. 없으면 팀리더입니다."""
    people = csv(cfg.get("night", "duty", fallback="")) or [cfg["team"]["lead"]]
    return people[((today or date.today()).toordinal() - 1) // 7 % len(people)]


def normalize(row, trusted):
    """모델이 쓴 행의 prs와 owner는 버립니다. 알림 대상은 우리 스크립트가 만든 결과에서만 받습니다."""
    title = re.sub(r"\s+", " ", str(row.get("title") or "")).strip()[:120] if isinstance(row, dict) else ""
    if not title:
        return None
    out = {"code": hashlib.sha1(title.encode()).hexdigest()[:12], "title": clean(title), "detail": clean(row.get("detail"))[:2000], "evidence": clean(row.get("evidence"))[:300], "prs": [], "owner": ""}
    if trusted:
        out["prs"] = [int(x) for x in row.get("prs") or [] if str(x).isdigit()]
        out["owner"] = str(row.get("owner") or "")
    return out


def load_findings(folder, extra=()):
    rows = []
    for path in sorted(Path(folder).rglob("*.findings.json")):
        try:
            rows += [normalize(x, True) for x in json.loads(path.read_text(encoding="utf-8"))]
        except ValueError:
            print(f"읽지 못했습니다: {path}")
    for path in sorted(Path(folder).rglob("night.json")):
        rows += [normalize(x, False) for x in parse_findings(read_result(path) or "[]") or []]
    rows += [normalize(x, True) for x in extra]
    seen, out = set(), []
    for row in rows:
        if row and row["code"] not in seen:
            seen.add(row["code"])
            out.append(row)
    return out[:MAX_FINDINGS]


def line(row):
    return f"- **{row['title']}** {row['detail']}" + (f" (근거: {row['evidence']})" if row["evidence"] else "")


def log_issue(gh, who):
    """기록 이슈 번호와 댓글에 쓸 당번 표기를 돌려줍니다. 배정하지 못한 당번은 멘션하지 않습니다."""
    rows = gh.issues(label="night-log")
    issue = rows[0] if rows else gh.call("POST", "issues", {"title": "nightly 점검 기록", "body": "nightly 점검이 찾은 문제를 기록합니다. 사람이 돌아보는 곳이고, 여기 적힌 일은 티켓이 아닙니다. 이번 주 당번에게 배정됩니다.", "labels": ["night-log"]})
    if [x["login"] for x in issue.get("assignees") or []] == [who]:
        return issue["number"], f"@{who}"
    try:
        gh.set_assignee(issue, who)
        return issue["number"], f"@{who}"
    except urllib.error.HTTPError as error:
        # 템플릿의 placeholder처럼 GitHub가 배정할 수 없는 당번이어도 기록은 남깁니다.
        if error.code != HTTPStatus.UNPROCESSABLE_ENTITY:
            raise
        code = error.code
    if issue.get("assignees"):
        gh.set_assignee(issue, None)  # 지난 당번이 이번 주 기록을 맡은 것처럼 보이지 않게 비웁니다.
    # Actions 로그만으로는 아무도 모르니 Slack에도 알립니다.
    notify(f"당번 {who}를 기록 이슈 #{issue['number']}에 배정하지 못했습니다(HTTP {code}). 기록은 남깁니다. .coord/config.ini의 [night] duty와 [team] lead를 확인하세요. {run_url()}".rstrip())
    return issue["number"], f"`{who}`(배정하지 못함, `.coord/config.ini`의 `[night] duty`와 `[team] lead`를 확인하세요)"


def file_ticket(gh, cfg, row, who):
    owner = row["owner"] if row["owner"] in csv(cfg["team"]["members"]) else who
    data = {"parent": None, "id": f"N{row['code']}", "paths": [], "depends_on": [], "owner": owner}
    body = f"{row['detail']}\n\n근거: {row['evidence'] or '없음'}\n\n당번 @{who}가 확인합니다. 사실이면 `/approve`로 @{owner}에게 배정하거나 `/approve @담당자`로 정하고, 아니면 이유를 적고 닫습니다.\n\n<!-- night:{row['code']} -->\n<!-- coord:{json.dumps(data, ensure_ascii=False)} -->"
    return gh.call("POST", "issues", {"title": f"[nightly 점검] {row['title']}", "body": body, "labels": ["night-check", "status:lead-approval", "route:lead"]})["number"]


def tell_prs(gh, rows):
    """임시 병합 테스트가 찾은 문제를 관련 PR에 한 번씩 알립니다. 열린 PR에만 씁니다."""
    open_numbers, sent = {p["number"] for p in gh.pulls()}, 0
    for row in rows:
        for number in row["prs"]:
            mark = f"<!-- night:{row['code']} -->"
            if number in open_numbers and sent < MAX_PR_NOTES and not said(gh, number, mark):
                gh.comment(number, f"{mark}\n**임시 병합 테스트** {row['title']}\n\n{row['detail']}\n\n근거: {row['evidence'] or '없음'} {run_url()}".rstrip())
                sent += 1


def main():
    gh, cfg = GitHub(), load_config()
    who = duty(cfg)
    record = functools.cache(lambda: log_issue(gh, who))  # 한 실행에서 배정을 한 번만 시도합니다.
    if os.environ.get("SWEEP_RESULT") == "failure":  # 전체 점검이 매일 조용히 실패하지 않게 알립니다.
        reasons = [failure_reason(p) for p in sorted(Path(sys.argv[1]).rglob("night.json"))]
        number, name = record()
        text = f"전체 점검 세션이 끝나지 못했습니다{': ' + reasons[0] if reasons and reasons[0] else '.'} 당번 {name} {run_url()}".rstrip()
        gh.comment(number, text)
        notify(text)
    rows = load_findings(sys.argv[1], gaps(ROOT, cfg))
    if not rows:
        print("찾은 문제가 없습니다.")
        return
    tell_prs(gh, [r for r in rows if r["prs"]])
    if cfg.get("night", "mode", fallback="observe") != "issue":
        number, name = record()
        gh.comment(number, f"**기록 모드** 지적 {len(rows)}건. 티켓은 만들지 않았습니다. 당번 {name}\n" + "\n".join(line(r) for r in rows))
        return
    known = {code for issue in gh.issues(label="night-check") for code in MARK.findall(issue.get("body") or "")}
    fresh = [r for r in rows if r["code"] not in known]
    room = cfg.getint("night", "max_issues", fallback=3)
    for row in fresh[:room]:
        print(f"티켓 #{file_ticket(gh, cfg, row, who)}: {row['title']}")
    if fresh[room:]:
        number, name = record()
        gh.comment(number, f"하룻밤 티켓 상한 {room}개를 넘은 지적입니다. 당번 {name}\n" + "\n".join(line(r) for r in fresh[room:]))


if __name__ == "__main__":
    main()
