#!/usr/bin/env python3
"""GitHub 이벤트에 모델 없이 반응합니다: 댓글 명령, 의존 해제, 변경 통지, 겹침 경고, PR 검사.
pull_request_target으로 돌기 때문에 PR 코드를 실행하지 않고, PR 내용은 데이터로만 읽습니다."""
import json
import os
import subprocess
import sys
import urllib.error

sys.dont_write_bytecode = True  # checkout에 __pycache__를 남기지 않습니다

from coordlib import ACTIVE, ROOT, TICKET_LINK, TYPE_LABEL, ChangeType, GitHub, assignee, commit_type, csv, git, git_ok, jira_key, jira_title_problem, labels, linked_ticket, load_config, load_owner_rules, matches, meta, notify, owners_of, pick_change_type, signatures, status, ticket_board, type_label

GUARD_OK = "guard-ok"
TESTS = "tests/**, test/**, **/test_*, **/*_test.*, **/*.test.*, **/*.spec.*"


def on_closed(gh, cfg, issue):
    data = meta(issue)
    if not data:
        return
    number, lead = issue["number"], cfg["team"]["lead"]
    finished = issue.get("state_reason") in (None, "completed")
    still_open = gh.issues()
    for other in still_open:
        if number not in (meta(other) or {}).get("depends_on", []):
            continue
        if not finished:
            gh.comment(other["number"], f"선행 티켓 #{number}이 완료되지 않은 채 닫혔습니다. @{lead} 확인이 필요합니다.")
            gh.add_label(other["number"], "needs-human")
        elif status(other) == "blocked" and gh.status_after_dependencies(other) == "ready":
            gh.set_status(other, "ready")
            gh.comment(other["number"], f"선행 티켓이 모두 끝났습니다. @{assignee(other)} 작업을 시작할 수 있습니다.")
            notify(f"#{other['number']} 작업 시작 가능: {other['title']} (@{assignee(other)})")
    parent = data.get("parent")
    if parent and not any((meta(o) or {}).get("parent") == parent for o in still_open if o["number"] != number):
        parent_issue = gh.call("GET", f"issues/{parent}")
        if "integration-check" not in labels(parent_issue):
            gh.add_label(parent, "integration-check")
            gh.comment(parent, f"하위 티켓이 모두 닫혔습니다. @{lead} 통합 검증 후 이 이슈를 닫아 주세요.")
            notify(f"#{parent} 통합 검증 필요 (@{lead})")


def on_comment(gh, cfg, event):
    issue, comment = event["issue"], event["comment"]
    text, sender = comment["body"].strip(), comment["user"]["login"]
    lead = cfg["team"]["lead"]
    data = meta(issue)
    if "pull_request" in issue or not data or sender not in csv(cfg["team"]["members"]) or not text:
        return
    number, command = issue["number"], text.split()[0]
    rest = text[len(command):].strip()
    current = status(issue)
    if command in ("/approve", "/assign"):
        approvers = csv(cfg["team"].get("approvers", lead))
        if sender not in approvers:
            gh.comment(number, f"`{command}`는 팀리더와 승인자({', '.join(approvers)})만 쓸 수 있습니다.")
            return
        if command == "/approve" and current != "lead-approval":
            gh.comment(number, f"팀리더 승인 대기 상태가 아닙니다: {current}")
            return
        who = rest.lstrip("@") or data["owner"]
        if who not in csv(cfg["team"]["members"]):
            gh.comment(number, f"팀에 없는 담당자입니다: {who}")
            return
        gh.set_assignee(issue, who)
        new = gh.status_after_dependencies(issue)
        gh.set_status(issue, new)
        notify(f"#{number} 배정: {issue['title']} (@{who}, {new})")
    elif command == "/reject":
        if not rest:
            gh.comment(number, "거절 사유를 한 줄로 적어 주세요: `/reject 사유`")
        elif current in ("ready", "blocked", "lead-approval"):
            gh.add_label(number, "was-rejected")
            issue["labels"].append({"name": "was-rejected"})
            gh.set_assignee(issue, None)
            gh.set_status(issue, "rejected")
            notify(f"#{number} 거절: {rest} (@{lead} 재배정 필요)")
    elif command == "/resume" and current in ("question", "handoff"):
        gh.set_status(issue, "in-progress")
    elif command == "QUESTION:":
        gh.set_status(issue, "question")
        notify(f"#{number} 질문: {rest[:200]} (@{assignee(issue)} @{lead})")
    elif command == "HANDOFF:":
        gh.set_assignee(issue, None)
        gh.set_status(issue, "handoff")
        notify(f"#{number} 인계 요청: {rest[:200]} (@{lead} 재배정 필요)")


def text_conflict(a, b):
    """실행하지 않고 병합되는지만 확인합니다. 의미 충돌은 잡지 못하고 그건 병합 상태 CI의 몫입니다."""
    git("fetch", "-q", "origin", f"+pull/{a}/head:refs/coord/{a}", f"+pull/{b}/head:refs/coord/{b}", check=False)
    code = subprocess.run(["git", "merge-tree", "--write-tree", f"refs/coord/{a}", f"refs/coord/{b}"], cwd=ROOT, capture_output=True).returncode
    return {0: "없음", 1: "있음"}.get(code, "확인 못 함")


def hot_group(path, cfg):
    return next((group for pattern, group in cfg["hot_modules"].items() if matches(path, [pattern])), None)


def declared(path, ticket_paths, cfg):
    """티켓이 이 파일을 쥐었는지 봅니다. 같은 파일, 같은 패턴, 같은 핫 모듈 묶음이면 쥔 것입니다."""
    if matches(path, ticket_paths):
        return True
    group = hot_group(path, cfg)
    return group is not None and any(hot_group(p, cfg) == group for p in ticket_paths)


def override_by_approver(gh, cfg, pr):
    """승인자가 붙인 guard-ok만 인정합니다. 작성자와 그 에이전트는 붙여도 풀리지 않습니다."""
    if GUARD_OK not in labels(pr):
        return False
    added = [e for e in gh.pages(f"issues/{pr['number']}/events") if e.get("event") == "labeled" and (e.get("label") or {}).get("name") == GUARD_OK]
    actor = (added[-1].get("actor") or {}).get("login") if added else None
    return actor in csv(cfg["team"].get("approvers", cfg["team"]["lead"])) and actor != pr["user"]["login"]


def guard_problems(gh, cfg, pr, ticket):
    """PR 검사가 막는 문제입니다. 티켓 밖의 계약·핵심 파일, 남의 전담 경로, 코드 오너가 없는 파일입니다."""
    changed = [f["filename"] for f in gh.files(pr["number"]) if f.get("status") != "removed"]
    ticket_paths = (meta(ticket) or {}).get("paths", []) if ticket else []
    guarded = csv(cfg["contract"]["paths"]) + list(cfg["hot_modules"])
    outside = [p for p in changed if matches(p, guarded) and not declared(p, ticket_paths, cfg)]
    base_rules = load_owner_rules()
    exclusive = csv(cfg.get("exclusive", "paths", fallback=""))
    foreign = [p for p in changed if matches(p, exclusive) and pr["user"]["login"] not in owners_of(p, base_rules)]
    problems = []
    if (outside or foreign) and override_by_approver(gh, cfg, pr):
        outside, foreign = [], []
    if outside:
        problems.append(f"티켓의 예상 파일에 없는 계약·핵심 파일을 고쳤습니다: `{'`, `'.join(outside[:8])}`. 되돌리거나, 티켓에 `QUESTION:`으로 알리고 승인자가 `{GUARD_OK}` 라벨을 붙입니다.")
    if foreign:
        problems.append(f"전담 경로는 코드 오너만 고칩니다: `{'`, `'.join(foreign[:8])}`. 코드 오너에게 티켓으로 요청합니다.")
    ref = f"refs/coord/{pr['number']}"
    # PR 검사 잡은 얕게 받은 저장소입니다. 끝 커밋 하나만 받아 CODEOWNERS를 읽습니다.
    shallow = git("rev-parse", "--is-shallow-repository", check=False) == "true"
    git("fetch", "-q", *(["--depth=1"] if shallow else []), "origin", f"+pull/{pr['number']}/head:{ref}", check=False)
    head_rules = load_owner_rules(ref=ref) if git_ok("rev-parse", "--verify", "-q", ref) else None
    orphans = [p for p in changed if head_rules is not None and not owners_of(p, head_rules)]
    if orphans:
        problems.append(f"코드 오너가 없는 파일입니다: `{'`, `'.join(orphans[:8])}`. 같은 PR에서 `.github/CODEOWNERS`에 코드 오너 줄을 추가합니다.")
    return problems


def thinned_tests(files, cfg):
    """기존 테스트에서 줄이 빠진 파일입니다. 테스트를 약하게 고쳐 통과시킨 변경을 리뷰어가 보게 합니다. 막지는 않습니다."""
    tests = csv(cfg.get("guard", "tests", fallback=TESTS))
    return [f["filename"] for f in files if matches(f["filename"], tests) and f.get("status") != "added" and (f.get("status") == "removed" or f.get("deletions", 0) > 0)]


def warn_overlap(gh, cfg, pr, ticket):
    ignore = csv(cfg["overlap"]["ignore"])
    files = gh.files(pr["number"])
    mine = {f["filename"] for f in files}
    lines = []
    for other in gh.pulls():
        if other["number"] == pr["number"]:
            continue
        shared = sorted(p for p in mine & {f["filename"] for f in gh.files(other["number"])} if not matches(p, ignore))
        if shared:
            lines.append(f"- #{other['number']}와 겹침: `{'`, `'.join(shared[:5])}`. 텍스트 충돌 {text_conflict(pr['number'], other['number'])}")
    outside = sorted(mine - set((meta(ticket) or {}).get("paths", []))) if ticket else []
    if outside:
        lines.append(f"- 티켓의 예상 파일 밖 변경: `{'`, `'.join(outside[:5])}`")
    parts = ["**겹침 경고** (막지는 않습니다)\n" + "\n".join(lines)] if lines else []
    thinned = thinned_tests(files, cfg)
    if thinned:
        parts.append(f"**테스트 변경** (막지는 않습니다)\n- 기존 테스트에서 줄이 빠졌습니다: `{'`, `'.join(thinned[:8])}`. 리뷰어는 테스트가 약해지지 않았는지 봅니다.")
    problems = guard_problems(gh, cfg, pr, ticket)
    if problems:
        block = cfg.getboolean("guard", "block", fallback=False)
        head = "**PR 검사** 고칠 때까지 병합이 막힙니다." if block else "**PR 검사** 지금은 경고만 합니다. `[guard] block = true`가 되면 막힙니다."
        parts.append(head + "\n" + "\n".join(f"- {p}" for p in problems))
    if parts:
        gh.comment(pr["number"], "\n\n".join(parts))


def on_merged(gh, board, cfg, pr, ticket):
    files = gh.files(pr["number"])
    changed = {f["filename"] for f in files}
    contract = [f for f in files if matches(f["filename"], csv(cfg["contract"]["paths"]))]
    sigs = [s for f in (contract or files) for s in signatures(f.get("patch"))][:10]
    where = f"{gh.repo}#{pr['number']}" if board is not gh else f"#{pr['number']}"
    text = f"CHANGE: {where} {pr['title']} 병합. 바뀐 파일: `{'`, `'.join(sorted(changed)[:8])}`"
    if sigs:
        text += "\n```diff\n" + "\n".join(sigs) + "\n```"
    number = ticket["number"] if ticket else None
    for issue in board.issues():
        data = meta(issue)
        same_repo = data and data.get("repo", gh.repo) == gh.repo
        if data and status(issue) in ACTIVE and issue["number"] != number and (contract or (same_repo and changed & set(data["paths"]))):
            board.comment(issue["number"], text + "\n작업 전에 `origin/main`으로 rebase하세요.")
    # `Closes #번호`가 있으면 GitHub가 티켓을 닫고 issues 이벤트가 동시에 옵니다. 여기서도 처리하면 알림이 겹칩니다.
    if ticket and not TICKET_LINK.search(pr.get("body") or ""):
        board.call("PATCH", f"issues/{number}", {"state": "closed", "state_reason": "completed"})
        on_closed(board, cfg, ticket)
    # strict에서는 main이 움직이면 auto-merge가 멈추므로, 가장 오래된 PR 하나만 최신화를 요청합니다.
    waiting = sorted((p for p in gh.pulls() if p.get("auto_merge") and not p["draft"]), key=lambda p: p["created_at"])
    if waiting:
        head = waiting[0]
        gh.comment(head["number"], f"main이 움직였습니다. @{head['user']['login']} `gh pr update-branch {head['number']}`를 실행해 주세요.")


def coordinator_ticket(gh, number):
    """브랜치 이름의 숫자가 우연히 다른 이슈나 없는 번호일 수 있습니다. 코디네이터 티켓만 다룹니다."""
    try:
        issue = gh.call("GET", f"issues/{number}")
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return None
        raise
    return issue if meta(issue) else None


def pr_commits(gh, pr):
    """PR 커밋의 (짧은 SHA, 제목)입니다. merge commit은 뺍니다."""
    rows = gh.pages(f"pulls/{pr['number']}/commits")
    return [(c["sha"][:7], c["commit"]["message"].split("\n", 1)[0]) for c in rows if len(c.get("parents") or []) < 2]


def label_change_type(gh, pr):
    """커밋 제목의 접두어로 `type:` 라벨 하나를 붙이고 다른 `type:` 라벨은 뗍니다. 알 수 있는 종류가 없으면 그대로 둡니다."""
    kind = pick_change_type([k for k in (commit_type(title) for _, title in pr_commits(gh, pr)) if k])
    if kind is None:
        return
    want, have = type_label(kind), labels(pr)
    for name in have:
        if name.startswith(TYPE_LABEL) and name != want:
            gh.remove_label(pr["number"], name)
    if want not in have:
        gh.add_label(pr["number"], want)


def commit_type_problem(gh, pr):
    """커밋 제목의 접두어가 변경 종류가 아니면 그 커밋과 허용 값을 돌려줍니다."""
    bad = [f"`{sha} {title}`" for sha, title in pr_commits(gh, pr) if commit_type(title) is None]
    if not bad:
        return None
    return f"커밋 제목은 `<종류>: 제목` 형식으로 씁니다. 허용 값: {', '.join(k.value for k in ChangeType)}. 고칠 커밋: {', '.join(bad[:8])}"


def on_pull_request(gh, cfg, event):
    action, pr = event["action"], event["pull_request"]
    if action in ("opened", "synchronize"):
        label_change_type(gh, pr)
    board = ticket_board(gh, cfg)
    number = linked_ticket(pr)
    ticket = coordinator_ticket(board, number) if number else None
    if action == "closed":
        if pr.get("merged"):
            on_merged(gh, board, cfg, pr, ticket)
        elif ticket and ticket["state"] == "open" and status(ticket) in ACTIVE:
            board.set_status(ticket, "ready")
            board.comment(number, f"PR #{pr['number']}이 병합 없이 닫혔습니다. 티켓을 다시 작업 시작 가능 상태로 돌립니다.")
    elif action == "converted_to_draft" and ticket:
        board.set_status(ticket, "in-progress")
    elif action == "synchronize" and ticket and "stalled" in labels(ticket):
        board.remove_label(number, "stalled")
    elif action in ("opened", "reopened", "ready_for_review") and not pr["draft"]:
        if ticket:
            board.set_status(ticket, "in-review")
        warn_overlap(gh, cfg, pr, ticket)


def pr_gate(gh, cfg, event):
    pr = event["pull_request"]
    number = linked_ticket(pr)
    if not number and not jira_key(pr) and "no-ticket" not in labels(pr):
        print("PR 본문의 `Closes #번호`, 브랜치 이름의 번호, 또는 브랜치 이름이나 PR 제목의 Jira 티켓 키로 티켓을 연결하세요. 티켓이 필요 없으면 `no-ticket` 라벨을 붙입니다.")
        return 1
    # 제목과 커밋 접두어는 티켓 연결처럼 [guard] block과 상관없이 막습니다. 제목은 draft면 Ready로 바꿀 때 다시 봅니다.
    title_problem = None if "no-ticket" in labels(pr) or pr.get("draft") else jira_title_problem(pr)
    blocking = [p for p in (title_problem, commit_type_problem(gh, pr)) if p]
    ticket = coordinator_ticket(ticket_board(gh, cfg), number) if number else None
    problems = guard_problems(gh, cfg, pr, ticket)
    if blocking:
        print("\n".join([*blocking, *(f"- {p}" for p in problems)]))
        return 1
    if not problems:
        return 0
    block = cfg.getboolean("guard", "block", fallback=False)
    print(("막습니다." if block else "경고만 합니다. [guard] block = true면 막습니다.") + "\n" + "\n".join(f"- {p}" for p in problems))
    return 1 if block else 0


def main():
    event = json.load(open(os.environ["GITHUB_EVENT_PATH"], encoding="utf-8"))
    gh, cfg = GitHub(), load_config()
    if "--pr-gate" in sys.argv:
        sys.exit(pr_gate(gh, cfg, event))
    name = os.environ["GITHUB_EVENT_NAME"]
    if name == "issues" and event["action"] == "closed":
        on_closed(gh, cfg, event["issue"])
    elif name == "issue_comment" and event["action"] == "created":
        on_comment(gh, cfg, event)
    elif name == "pull_request_target":
        on_pull_request(gh, cfg, event)


if __name__ == "__main__":
    main()
