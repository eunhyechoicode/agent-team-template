#!/usr/bin/env python3
"""자동 리뷰를 돌릴지 정하고, 결과를 PR 댓글로 답니다. 모델을 쓰지 않습니다.
사용법: review.py decide <PR 번호> / review.py post <결과 JSON> <PR 번호>"""
import json
import os
import re
import sys
import urllib.error
from pathlib import Path

sys.dont_write_bytecode = True  # checkout에 __pycache__를 남기지 않습니다

from coordlib import TEAM_REVIEW, GitHub, csv, labels, linked_ticket, load_config, run_url, ticket_board

FAILED = "<!-- team-review-failed -->"
HUNK = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,\d+)? @@")
MAX_INLINE = 20


def said(gh, number, mark):
    rows = gh.call("GET", f"pulls/{number}/reviews?per_page=100") + gh.call("GET", f"issues/{number}/comments?per_page=100")
    return any(mark in (x.get("body") or "") for x in rows)


def decide(gh, cfg, number):
    """리뷰는 PR마다 한 번입니다. 다시 받으려면 review-again 라벨을 붙입니다."""
    pr = gh.call("GET", f"pulls/{number}")
    names = labels(pr)
    if pr["draft"] or os.environ.get("HAS_KEY") != "true":
        return False, ""
    skip = set(csv(cfg.get("review", "skip_labels", fallback="no-ticket")))
    if "review-again" not in names and (names & skip or said(gh, number, TEAM_REVIEW)):
        return False, ""
    ticket = {}
    if linked_ticket(pr):
        try:
            ticket = ticket_board(gh, cfg).call("GET", f"issues/{linked_ticket(pr)}")
        except urllib.error.HTTPError:
            pass
    full = set(csv(cfg.get("review", "full_levels", fallback="L3")))
    return True, "high --max-findings all" if (labels(ticket) | names) & full else "high"


def load_result(path):
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def read_result(path):
    """모델의 응답을 돌려줍니다. /code-review는 키가 잘못돼도 is_error 없이 오류 문구를 result에 담아 끝나므로, 비용이 0이면 모델이 돌지 않은 것으로 봅니다."""
    data = load_result(path)
    if data.get("is_error") or data.get("subtype", "success") != "success" or not data.get("total_cost_usd"):
        return None
    return data.get("result") or None


def failure_reason(path):
    """실패한 실행의 CLI 오류 문구입니다. 잘못된 키나 한도 초과 같은 사유가 여기에 있습니다."""
    data = load_result(path)
    subtype = data.get("subtype", "success")
    return clean(data.get("result") or (subtype if subtype != "success" else ""))[:200]


def parse_findings(text):
    """/code-review의 응답은 설명 글과 ```json 블록이 섞여 있습니다. 배열을 못 찾으면 None입니다."""
    stripped = text.strip()
    candidates = re.findall(r"```json\s*(\[.*?\])\s*```", text, re.S)[-1:]
    candidates += [stripped] if stripped.startswith("[") else []
    candidates += [text[text.find("["):text.rfind("]") + 1]] if "[" in text else []
    for raw in candidates:
        try:
            rows = json.loads(raw)
        except ValueError:
            continue
        if isinstance(rows, list) and all(isinstance(x, dict) for x in rows):
            return rows
    return None


def commentable(patch):
    """PR diff에서 인라인 코멘트를 달 수 있는 새 파일 쪽 줄 번호입니다."""
    lines, current = set(), 0
    for row in (patch or "").split("\n"):
        head = HUNK.match(row)
        if head:
            current = int(head.group(1))
        elif row and not row.startswith(("-", "\\")) and current:
            lines.add(current)
            current += 1
    return lines


def clean(text):
    """모델이 쓴 글로 사람을 호출하지 않습니다."""
    return str(text or "").replace("@", "@​")


def post(gh, path, number):
    result = read_result(path)
    if result is None:
        if not said(gh, number, FAILED):
            reason = failure_reason(path)
            head = f"자동 리뷰를 끝내지 못했습니다: {reason}" if reason else "자동 리뷰를 끝내지 못했습니다."
            gh.comment(number, f"{FAILED}\n{head}\n\n다음 push 때 다시 실행됩니다. 바로 돌리려면 `review-again` 라벨을 붙입니다. 이 PR을 막지는 않습니다. {run_url()}".rstrip())
    else:
        publish(gh, result, number)
    if "review-again" in labels(gh.call("GET", f"pulls/{number}")):
        gh.remove_label(number, "review-again")


def publish(gh, result, number):
    rows = parse_findings(result)
    if rows is None:
        gh.comment(number, f"{TEAM_REVIEW}\n**자동 리뷰** 형식을 읽지 못해 원문을 답니다. 의견이고 승인이 아닙니다.\n\n{clean(result)}")
    else:
        changed = {f["filename"]: commentable(f.get("patch")) for f in gh.files(number)}
        inline, rest = [], []
        for row in rows:
            where, line = row.get("file"), row.get("line")
            text = f"**{clean(row.get('summary'))}**\n\n{clean(row.get('failure_scenario'))}".strip()
            if line in changed.get(where, ()) and len(inline) < MAX_INLINE:
                inline.append({"path": where, "line": line, "side": "RIGHT", "body": text})
            else:
                rest.append(f"- `{clean(where)}:{line}` {text}")
        head = f"{TEAM_REVIEW}\n**자동 리뷰** 지적 {len(rows)}건. 의견이고 승인이 아닙니다. 버그, 보안, 데이터 손상은 이번 PR에서 고치고, 나머지는 이유를 답한 뒤 스레드를 해결합니다." if rows else f"{TEAM_REVIEW}\n**자동 리뷰** 지적 없음. 승인이 아닙니다."
        body = head + ("\n\n줄에 달지 못한 지적:\n" + "\n".join(rest) if rest else "")
        try:
            gh.call("POST", f"pulls/{number}/reviews", {"event": "COMMENT", "body": body, "comments": inline})
        except urllib.error.HTTPError:  # 리뷰 중에 PR이 움직이면 인라인 코멘트가 거부됩니다.
            lines = rest + [f"- `{c['path']}:{c['line']}` {c['body']}" for c in inline]
            gh.comment(number, head + "\n\n" + "\n".join(lines))


def main():
    gh, cfg = GitHub(), load_config()
    if sys.argv[1] == "decide":
        needed, args = decide(gh, cfg, int(sys.argv[2]))
        print(f"needed={'true' if needed else 'false'}")
        print(f"args={args}")
    elif sys.argv[1] == "post":
        post(gh, sys.argv[2], int(sys.argv[3]))


if __name__ == "__main__":
    main()
