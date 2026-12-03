#!/usr/bin/env python3
"""PR을 자동으로 병합할 것과 사람이 볼 것으로 분류합니다(triage). 모델을 쓰지 않습니다.
필수 확인 규칙(경로와 종류)과 검증 에이전트의 판정을 읽어 사람 확인 라벨을 붙이고, PR의 마지막 커밋에 triage 상태를 남깁니다.
언제나 기본 브랜치의 이 파일로 돌고 PR 코드를 실행하지 않습니다. PR 내용은 데이터로만 읽습니다.
사용법: triage.py | triage.py --pr 12 | triage.py --report [--days 14]"""
import json
import os
import re
import sys
from datetime import datetime, timedelta, timezone

sys.dont_write_bytecode = True  # checkout에 __pycache__를 남기지 않습니다

from coordlib import GitHub, csv, labels, load_config, matches, run_url, timestamp
from events import TESTS, thinned_tests

CONTEXT = "triage"
VERDICT = re.compile(r"<!-- verify:(\{.*?\}) -->", re.S)
MARK = re.compile(r"<!-- triage:(\{.*?\}) -->", re.S)
# 테스트를 건너뛰게 하거나 하나만 돌게 하는 표시입니다. 추가된 줄에서만 찾습니다.
SKIP = re.compile(r"\b(?:it|test|describe)\.(?:skip|only|todo)\s*\(|\bx(?:it|describe|test)\s*\(|@pytest\.mark\.(?:skip|xfail)|@unittest\.skip|\bt\.Skip\(|@Disabled\b|@Ignore\b")
RULE_FILES = "AGENTS.md, **/AGENTS.md, CLAUDE.md, **/CLAUDE.md, REVIEW.md, CODEOWNERS, docs/CODEOWNERS, .github/**, .claude/**, .codex/**, .coord/**"
BASELINES = "**/__screenshots__/**, **/*-snapshots/**, **/__image_snapshots__/**"
WORDS = {"ok": "통과", "waiting": "검증 대기", "fix": "고칠 것 있음", "human": "사람 확인"}
OBJECTED = "변경을 요청했습니다"  # 팀원의 변경 요청 리뷰가 남았을 때의 이유 문구입니다. report가 이 문구로 가려냅니다.
# 누가 누구의 댓글을 지웠는지입니다. REST의 이벤트 기록에는 지운 계정만 있어 GraphQL로 조회합니다.
ERASED = """query($owner: String!, $name: String!, $number: Int!) {
  repository(owner: $owner, name: $name) { pullRequest(number: $number) {
    timelineItems(itemTypes: [COMMENT_DELETED_EVENT], first: 100) {
      pageInfo { hasNextPage }
      nodes { ... on CommentDeletedEvent { actor { __typename login } deletedCommentAuthor { __typename login } } }
    }
  } }
}"""


def setting(cfg, name, fallback):
    return cfg.get("triage", name, fallback=fallback)


def names(items, limit=6):
    more = f" 외 {len(items) - limit}개" if len(items) > limit else ""
    return "`" + "`, `".join(items[:limit]) + "`" + more


def floor_patterns(cfg):
    """필수 확인 규칙의 경로입니다. 이미 적어 둔 [floor], [contract], [promises]와 의존성 같은 핫 모듈 묶음, 병합 규칙을 바꾸는 파일입니다."""
    groups = set(csv(setting(cfg, "floor_groups", "deps")))
    hot = [pattern for pattern, group in cfg["hot_modules"].items() if group in groups] if cfg.has_section("hot_modules") else []
    listed = [p for section in ("floor", "contract", "promises") for p in csv(cfg.get(section, "paths", fallback=""))]
    return listed + hot + csv(setting(cfg, "paths", RULE_FILES))


def floor_reasons(files, cfg):
    """모델의 판단과 상관없이 사람이 봐야 하는 이유입니다."""
    reasons = []
    floor = floor_patterns(cfg)
    touched = sorted({name for f in files for name in (f["filename"], f.get("previous_filename")) if name and matches(name, floor)})
    if touched:
        reasons.append(f"필수 확인 규칙의 경로를 고쳤습니다: {names(touched)}")
    thinned = thinned_tests(files, cfg)
    if thinned:
        reasons.append(f"기존 테스트에서 줄이 빠졌습니다: {names(thinned)}")
    tests = csv(cfg.get("guard", "tests", fallback=TESTS))
    skipped = sorted(f["filename"] for f in files if matches(f["filename"], tests) and any(
        SKIP.search(line[1:]) for line in (f.get("patch") or "").splitlines() if line.startswith("+") and not line.startswith("+++")))
    if skipped:
        reasons.append(f"테스트를 건너뛰게 하는 표시가 늘었습니다: {names(skipped)}")
    baselines = csv(setting(cfg, "baselines", BASELINES))
    redrawn = sorted(f["filename"] for f in files if matches(f["filename"], baselines) and f.get("status") != "added")
    if redrawn:
        reasons.append(f"스크린샷 비교의 기준 이미지를 바꿨습니다: {names(redrawn)}")
    ignore = csv(setting(cfg, "size_ignore", "*.md, docs/**"))
    lines = sum(f.get("additions", 0) + f.get("deletions", 0) for f in files if not matches(f["filename"], ignore))
    limit = int(setting(cfg, "max_lines", "400"))
    if lines > limit:
        reasons.append(f"바뀐 줄이 {lines}줄입니다(상한 {limit}줄). 변경이 크면 검증이 놓치는 것이 늘어납니다")
    return reasons


def verdicts(gh, cfg, pr):
    """검증 에이전트마다 마지막 커밋에 대한 판정, 고칠 것이 나온 커밋들, 커밋에 남길 기록입니다.
    판정은 verdict.py가 남긴 댓글 표식에서 읽고, [triage] bots에 적은 봇은 그 봇의 리뷰에서 읽습니다.
    봇의 리뷰는 한 커밋의 것을 모두 봅니다. 인라인 코멘트가 하나라도 있으면 고칠 것 있음이고, 마지막 커밋에서 그렇게 보면 그 커밋에 기록을 남깁니다.
    인라인 코멘트는 쓰기 권한이 있으면 지울 수 있지만 커밋 상태는 지우거나 고칠 수 없습니다.
    판정 댓글은 [team] members가 단 것만 읽습니다. 공개 저장소에서는 누구나 댓글을 달 수 있어 표식을 위조할 수 있기 때문입니다."""
    sha, number = pr["head"]["sha"], pr["number"]
    known = csv(setting(cfg, "verifiers", "claude, codex"))
    members = set(csv(cfg.get("team", "members", fallback="")))
    found, fixed_at, keep = {}, set(), []
    for comment in gh.pages(f"issues/{number}/comments"):
        if (comment.get("user") or {}).get("login") not in members:
            continue
        for raw in VERDICT.findall(comment.get("body") or ""):
            try:
                data = json.loads(raw)
            except ValueError:
                continue
            if data.get("by") not in known or data.get("verdict") not in ("pass", "fix", "human"):
                continue
            if data["verdict"] == "fix":
                fixed_at.add(data.get("sha"))
            if data.get("sha") == sha:
                found[data["by"]] = {"verdict": data["verdict"], "reason": str(data.get("reason") or "")[:300]}
    bots = dict(x.split(":", 1) for x in csv(setting(cfg, "bots", "")) if ":" in x)
    if bots:
        reviews = gh.pages(f"pulls/{number}/reviews")
        inline = gh.pages(f"pulls/{number}/comments")
        for name, login in bots.items():
            if name not in known:
                continue
            notes = {}  # 이 봇이 리뷰한 커밋마다 지금 남아 있는 인라인 코멘트 수입니다.
            for review in (r for r in reviews if (r.get("user") or {}).get("login") == login):
                notes[review.get("commit_id")] = notes.get(review.get("commit_id"), 0) + sum(c.get("pull_request_review_id") == review.get("id") for c in inline)
            for commit, count in notes.items():
                context = f"{CONTEXT}/{name}"
                seen = bool(commit) and any(s.get("context") == context and s.get("state") == "failure" for s in gh.pages(f"commits/{commit}/statuses"))
                if count and commit == sha and not seen:  # 지난 커밋은 강제 push로 사라졌을 수 있어 마지막 커밋에만 남깁니다.
                    keep.append((commit, {"state": "failure", "context": context, "description": f"@{login}의 인라인 코멘트 {count}건. 새 커밋에서 다시 판정받습니다"}))
                if count or seen:
                    fixed_at.add(commit)
                if commit == sha:
                    found[name] = {"verdict": "fix" if count or seen else "pass", "reason": f"@{login}의 인라인 코멘트 {count}건" if count else ""}
    return found, fixed_at, keep


def record(gh, keep):
    """봇의 지적을 본 커밋에 기록을 남깁니다. 뒤에 인라인 코멘트가 지워져도 그 커밋은 고칠 것 있음으로 남습니다."""
    for commit, body in keep:
        gh.call("POST", f"statuses/{commit}", body)


def person(actor):
    """이벤트 기록에 남은 행위자입니다. (로그인, 봇인지)"""
    login = (actor or {}).get("login") or ""
    return login, (actor or {}).get("type") == "Bot" or login.endswith("[bot]")


def account(node):
    """GraphQL의 계정을 (로그인, 봇인지)로 읽습니다. GraphQL에서는 봇의 로그인에 [bot]이 붙지 않습니다."""
    return (node or {}).get("login") or "", (node or {}).get("__typename") == "Bot"


def erased(gh, cfg, pr, team):
    """검증 봇의 댓글을 지운 계정들입니다. 인라인 코멘트는 지워도 누가 누구의 댓글을 지웠는지가 PR에 남고, 그 기록은 지워지지 않습니다.
    triage가 보기 전에 지워진 지적은 이 기록으로만 알 수 있습니다. 봇이 스스로 지운 것과 작성자가 아닌 팀원이 지운 것은 제외합니다.
    기록이 한 번에 읽는 양(100건)을 넘으면 None입니다."""
    logins = [x.split(":", 1)[1] for x in csv(setting(cfg, "bots", "")) if ":" in x]
    if not logins:
        return []
    bots = {(login[:-5], True) if login.endswith("[bot]") else (login, False) for login in logins}
    owner, name = gh.repo.split("/", 1)
    items = gh.graphql(ERASED, {"owner": owner, "name": name, "number": pr["number"]})["repository"]["pullRequest"]["timelineItems"]
    if items["pageInfo"]["hasNextPage"]:
        return None
    who = set()
    for node in items["nodes"]:
        actor, author = account(node.get("actor")), account(node.get("deletedCommentAuthor"))
        if author in bots and actor != author and not (actor[0] in team and not actor[1]):
            who.add((actor[0] or "알 수 없는 계정") + ("[bot]" if actor[1] else ""))
    return sorted(who)


def asked_by(events, pr, label, team):
    """사람 확인을 요청한 사람들과, 풀 권한이 없는 쪽이 라벨을 뗀 적이 있는지입니다. 스크립트가 붙인 라벨은 요청이 아닙니다.
    라벨은 누구나 뗄 수 있으므로 지금 붙어 있는지가 아니라 이벤트 기록을 봅니다. 기록은 오래된 것부터 오고 지워지지 않습니다(2026-11-19 확인).
    요청은 요청한 사람이 떼거나 작성자가 아닌 팀원이 떼어야 풀립니다."""
    rows = [e for e in events if e.get("event") in ("labeled", "unlabeled") and (e.get("label") or {}).get("name") == label]
    asked, ignored = set(), False
    for row in rows:
        who, bot = person(row.get("actor"))
        if row["event"] == "labeled":
            if not bot:
                asked.add(who or "사람")
        elif who in team and not bot:
            asked.clear()
        elif who in asked and not bot:
            asked.discard(who)
        elif asked:
            ignored = True
        ignored = ignored and bool(asked)
    if label in labels(pr) and not any(row["event"] == "labeled" for row in rows):
        asked.add("사람")  # 누가 붙였는지 기록이 없으면 사람이 붙인 것으로 봅니다.
    return sorted(asked), ignored


def human_reviews(gh, pr, events, team):
    """팀원이 남긴 마지막 리뷰입니다. 작성자와 봇, 팀 밖의 리뷰는 인정하지 않습니다. (마지막 커밋을 승인한 사람들, 변경을 요청한 사람들, 그중 리뷰가 dismiss됐는데도 요청이 유효한 사람들)
    리뷰는 쓰기 권한이 있으면 dismiss할 수 있습니다. 변경 요청 리뷰는 작성자가 아닌 팀원이 dismiss해야 철회된 것으로 봅니다."""
    last = {}
    for review in gh.pages(f"pulls/{pr['number']}/reviews"):
        user = review.get("user") or {}
        if user.get("login") in team and user.get("type") != "Bot" and review.get("state") in ("APPROVED", "CHANGES_REQUESTED", "DISMISSED"):
            last[user["login"]] = review
    approved = sorted(who for who, r in last.items() if r["state"] == "APPROVED" and r.get("commit_id") == pr["head"]["sha"])
    dismissals = {(e.get("dismissed_review") or {}).get("review_id"): e for e in events if e.get("event") == "review_dismissed"}
    objected, kept = [], []
    for who, review in sorted(last.items()):
        if review["state"] == "CHANGES_REQUESTED":
            objected.append(who)
        elif review["state"] == "DISMISSED":
            dismissal = dismissals.get(review.get("id"))
            by, bot = person((dismissal or {}).get("actor"))
            # dismiss한 사람의 기록이 없으면 풀지 않습니다. dismiss된 승인은 변경 요청이 아닙니다.
            if not dismissal or ((dismissal.get("dismissed_review") or {}).get("state") != "approved" and (bot or by not in team)):
                objected.append(who)
                kept.append(who)
    return approved, objected, kept


def decide(gh, cfg, pr):
    files = gh.files(pr["number"])
    reasons = floor_reasons(files, cfg)
    known = csv(setting(cfg, "verifiers", "claude, codex"))
    found, fixed_at, keep = verdicts(gh, cfg, pr)
    events = gh.pages(f"issues/{pr['number']}/events")
    team = set(csv(cfg["team"].get("members", ""))) - {pr["user"]["login"]}
    asked, ignored = asked_by(events, pr, setting(cfg, "label", "사람 확인"), team)
    if asked:
        reasons.append(f"@{', @'.join(asked)}가 사람 확인을 요청했습니다" + (". 요청한 사람이나 작성자가 아닌 팀원이 라벨을 떼어야 풀립니다" if ignored else ""))
    for name in known:
        if found.get(name, {}).get("verdict") == "human":
            reasons.append(f"검증 {name}가 사람 확인을 요청했습니다: {found[name]['reason'] or '이유 없음'}")
    gone = erased(gh, cfg, pr, team)
    if gone is None:
        reasons.append("댓글 삭제 기록이 100건을 넘어 다 읽지 못했습니다")
    elif gone:
        reasons.append(f"@{', @'.join(gone)}가 검증 봇의 댓글을 지웠습니다")
    fixing = [name for name in known if found.get(name, {}).get("verdict") == "fix"]
    limit = int(setting(cfg, "max_rounds", "2"))
    if fixing and len(fixed_at) > limit:
        reasons.append(f"수정을 {limit}번 했는데도 검증 {', '.join(fixing)}의 지적이 남았습니다")
    approved, objected, kept = human_reviews(gh, pr, events, team)
    if objected:
        reasons.append(f"@{', @'.join(objected)}가 {OBJECTED}" + (f". @{', @'.join(kept)}의 리뷰는 dismiss됐지만 요청은 그대로 유효합니다. 작성자가 아닌 팀원이 dismiss해야 철회된 것으로 봅니다" if kept else ""))
    missing = [name for name in known if name not in found]
    state = "human" if reasons else "fix" if fixing else "waiting" if missing else "ok"
    return {"state": state, "reasons": reasons, "missing": missing, "fixing": fixing, "approved": approved, "objected": objected, "keep": keep, "sha": pr["head"]["sha"]}


def gate(result, block):
    """triage 상태의 값과 설명입니다. 라벨만 붙이는 동안은 늘 통과입니다."""
    state = result["state"]
    if state == "human":
        text = f"사람 확인 {len(result['reasons'])}건: {result['reasons'][0]}"
    elif state == "fix":
        text = f"검증 {', '.join(result['fixing'])}가 고칠 것을 찾았습니다"
    elif state == "waiting":
        text = f"검증 {', '.join(result['missing'])}의 판정을 기다립니다"
    else:
        text = "검증이 모두 통과했고 사람 확인 라벨이 없습니다"
    if not block:
        return "success", ("[라벨만] " + text)[:140]
    if state == "ok":
        return "success", text[:140]
    # 변경을 요청한 사람이 있으면 다른 사람의 승인으로 통과하지 않습니다. 그 사람이 다시 승인하거나 작성자가 아닌 팀원이 리뷰를 dismiss해야 합니다.
    if result["approved"] and not result["objected"]:
        return "success", (f"@{', @'.join(result['approved'])} 승인. " + text)[:140]
    # 사람이나 검증을 기다리는 것은 pending, 고쳐야 하는 것은 failure입니다. 둘 다 병합을 막습니다.
    return ("failure" if state == "fix" else "pending"), text[:140]


def last_mark(gh, number):
    marks = [m for c in gh.pages(f"issues/{number}/comments") for m in MARK.findall(c.get("body") or "")]
    try:
        return json.loads(marks[-1]) if marks else None
    except ValueError:
        return None


def apply(gh, cfg, pr, result):
    """라벨, 댓글, 상태를 PR에 남깁니다. 사람의 요청이 남아 있으면 판정이 사람 확인이므로 그 라벨은 떼지 않습니다."""
    number, label = pr["number"], setting(cfg, "label", "사람 확인")
    block = cfg.getboolean("triage", "block", fallback=False)
    record(gh, result["keep"])
    marked = label in labels(pr)
    if result["state"] == "human" and not marked:
        gh.add_label(number, label)
    elif result["state"] != "human" and marked:
        gh.remove_label(number, label)
    before = last_mark(gh, number)
    now = {"human": result["state"] == "human", "reasons": result["reasons"]}
    if now != before and (now["human"] or (before or {}).get("human")):
        mark = "<!-- triage:" + json.dumps(now, ensure_ascii=False) + " -->"
        if now["human"]:
            how = "팀원 한 사람이 GitHub 웹 화면에서 승인하면 통과합니다. 작성자의 승인은 인정하지 않습니다." if block else "지금은 라벨만 붙입니다. `[triage] block = true`가 되면 팀원의 승인이 있어야 병합됩니다."
            gh.comment(number, "**사람 확인이 필요합니다**\n" + "\n".join(f"- {r}" for r in result["reasons"]) + f"\n\n{how}\n{mark}")
        else:
            gh.comment(number, f"**사람 확인이 풀렸습니다.** 걸렸던 이유가 없어졌습니다.\n{mark}")
    state, text = gate(result, block)
    body = {"state": state, "context": CONTEXT, "description": text}
    if run_url():
        body["target_url"] = run_url()
    gh.call("POST", f"statuses/{result['sha']}", body)
    print(f"#{number} {WORDS[result['state']]}: {text}")


def target(gh, name, event):
    """이 이벤트가 가리키는 PR입니다. 판정 표식이 없는 댓글과 닫힌 PR은 None입니다."""
    if name == "issue_comment":
        issue = event["issue"]
        if "pull_request" not in issue or not VERDICT.search(event["comment"].get("body") or ""):
            return None
        pr = gh.call("GET", f"pulls/{issue['number']}")
    else:
        pr = event.get("pull_request")
        # 이벤트에 실린 PR은 그때의 모습입니다. 라벨과 마지막 커밋을 다시 읽습니다.
        pr = gh.call("GET", f"pulls/{pr['number']}") if pr else None
    return pr if pr and pr["state"] == "open" else None


def report(gh, cfg, days):
    """라벨만 붙이는 동안 triage가 사람의 판단과 맞았는지 봅니다. 병합된 PR마다 판정을 다시 계산합니다."""
    since = datetime.now(timezone.utc) - timedelta(days=days)
    merged = [p for p in gh.pages("pulls?state=closed&sort=updated&direction=desc", limit=5) if p.get("merged_at") and timestamp(p["merged_at"]) >= since]
    flagged, quiet, missed, unverified = [], [], [], []
    for pr in merged:
        result = decide(gh, cfg, pr)
        objected = bool(result["objected"]) or any(r.get("state") == "CHANGES_REQUESTED" and (r.get("user") or {}).get("login") in csv(cfg["team"].get("members", "")) for r in gh.pages(f"pulls/{pr['number']}/reviews"))
        # 병합된 뒤에는 "변경을 요청했다"가 이유로 남으므로, 그것만으로 붙은 라벨은 집계하지 않습니다.
        own = [r for r in result["reasons"] if OBJECTED not in r]
        (flagged if own else quiet).append(pr)
        if not own and objected:
            missed.append(pr)
        if result["missing"]:
            unverified.append(pr)
    lines = [f"triage 판정 대조 (최근 {days}일, 병합된 PR {len(merged)}건)"]
    if merged:
        lines.append(f"- 사람 확인 라벨 {len(flagged)}건({len(flagged) * 100 // len(merged)}%), 라벨 없음 {len(quiet)}건")
        agree = f"(일치 {(len(quiet) - len(missed)) * 100 // len(quiet)}%)" if quiet else ""
        lines.append(f"- 라벨 없음 중 사람이 변경을 요청한 PR {len(missed)}건{agree}")
        lines += [f"  - #{p['number']} {p['title']}" for p in missed]
        lines.append(f"- 검증 판정이 빠진 채 병합된 PR {len(unverified)}건" + (": " + ", ".join(f"#{p['number']}" for p in unverified) if unverified else ""))
    print("\n".join(lines))


def main():
    gh, cfg = GitHub(), load_config()
    if "--report" in sys.argv:
        days = int(sys.argv[sys.argv.index("--days") + 1]) if "--days" in sys.argv else 14
        return report(gh, cfg, days)
    if "--pr" in sys.argv:
        pr = gh.call("GET", f"pulls/{int(sys.argv[sys.argv.index('--pr') + 1])}")
    else:
        event = json.load(open(os.environ["GITHUB_EVENT_PATH"], encoding="utf-8"))
        pr = target(gh, os.environ["GITHUB_EVENT_NAME"], event)
    if not pr:
        return print("분류할 PR이 없습니다.")
    if pr.get("draft"):
        record(gh, verdicts(gh, cfg, pr)[2])  # 초안일 때 나온 봇의 지적도 남겨 둡니다.
        gh.call("POST", f"statuses/{pr['head']['sha']}", {"state": "pending", "context": CONTEXT, "description": "초안입니다. Ready가 되면 분류합니다"})
        return print(f"#{pr['number']} 초안")
    apply(gh, cfg, pr, decide(gh, cfg, pr))


if __name__ == "__main__":
    main()
