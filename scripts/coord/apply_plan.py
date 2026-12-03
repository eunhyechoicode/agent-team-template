#!/usr/bin/env python3
"""플래너의 JSON을 고정 규칙으로 검증한 뒤 티켓을 만듭니다. 모델은 GitHub에 직접 쓰지 않습니다.
사용법: apply_plan.py plan.json --parent <번호> [--dry-run]"""
import argparse
import json
import os
import re
import sys
import urllib.error

sys.dont_write_bytecode = True  # checkout에 __pycache__를 남기지 않습니다

from coordlib import GitHub, assignee, csv, labels, load_config, load_owner_rules, matches, meta, notify, owners_of, status

REQUIRED = ("id", "title", "coupling", "route", "assignee", "paths", "depends_on", "wave", "acceptance")


def parse_plan(text):
    data = json.loads(text)
    if isinstance(data, dict) and "tickets" not in data:  # claude -p --output-format json 의 겉봉투
        result = data.get("result") or ""
        data = json.loads(result[result.find("{"):result.rfind("}") + 1])
    return data


def ticket_errors(t, ids, team, open_numbers):
    missing = [f for f in REQUIRED if f not in t]
    if missing:
        return [f"필드 없음: {', '.join(missing)}"]
    errors = []
    if t["coupling"] not in ("L0", "L1", "L2", "L3"):
        errors.append(f"결합 수준 오류: {t['coupling']}")
    if t["route"] not in ("auto", "lead"):
        errors.append(f"라우팅 오류: {t['route']}")
    if t["assignee"] not in team:
        errors.append(f"팀에 없는 담당자: {t['assignee']}")
    if type(t["wave"]) is not int or t["wave"] < 1:
        errors.append(f"차수 오류: {t['wave']}")
    if not t["acceptance"] or not isinstance(t["acceptance"], list):
        errors.append("인수 기준 없음")
    if not isinstance(t["paths"], list) or any(not isinstance(p, str) or p.startswith("/") or ".." in p or re.search(r"[<>`\n]", p) for p in t["paths"]):
        errors.append(f"경로 오류: {t['paths']}")
    errors += [f"알 수 없는 선행: {d}" for d in t["depends_on"] if d not in ids and d not in open_numbers]
    return errors


def touches(paths, pattern):
    return any(matches(p, [pattern]) for p in paths)


def conflict_keys(paths, cfg):
    ignore = csv(cfg["overlap"]["ignore"])
    keys = {p for p in paths if not matches(p, ignore)}
    return keys | {f"묶음 {group}" for pattern, group in cfg["hot_modules"].items() if touches(paths, pattern)}


def validate(plan, cfg, active=(), low=(), owner_rules=None):
    """(티켓, 오류, 알림)을 돌려줍니다. 오류가 있으면 적용하지 않습니다. 겹침과 위험은 거절 대신 규칙으로 고칩니다.
    owner_rules는 CODEOWNERS를 읽은 것입니다. 코드 오너가 아닌 담당자는 알림만 남깁니다."""
    limits = cfg["limits"]
    tickets = plan.get("tickets") or []
    ids = [t.get("id") for t in tickets]
    open_numbers = {a["number"] for a in active}
    errors, notes = [], []
    if not tickets:
        errors.append("티켓이 없습니다")
    if len(tickets) > limits.getint("max_tickets"):
        errors.append(f"티켓이 너무 많습니다: {len(tickets)}")
    if len(set(ids)) != len(ids):
        errors.append("id가 중복됐습니다")
    for t in tickets:
        errors += [f"{t.get('id', '?')}: {e}" for e in ticket_errors(t, ids, csv(cfg["team"]["members"]), open_numbers)]
    if errors:
        return tickets, errors, notes
    wave = {t["id"]: t["wave"] for t in tickets}
    for t in tickets:
        errors += [f"{t['id']}: 선행 {d}가 앞 차수가 아닙니다" for d in t["depends_on"] if isinstance(d, str) and wave[d] >= t["wave"]]
    if errors:
        return tickets, errors, notes

    floor = re.compile(cfg["floor"]["keywords"], re.I)
    floor_paths = csv(cfg["floor"]["paths"])
    in_review = sum(a["status"] == "in-review" for a in active)
    paused = in_review >= limits.getint("review_queue")
    auto_levels = csv(limits.get("auto_levels", "L0, L1, L2"))
    if paused:
        notes.append("리뷰 대기가 쌓여 모든 티켓을 승인 대기로 보냅니다")
    for t in tickets:
        # 인수 기준은 보지 않습니다. "토큰이 로그에 남지 않는다" 같은 문장까지 잡으면 승인 요청이 불필요하게 늡니다.
        text = " ".join([t["title"], t.get("goal", "")])
        reason = None
        if t["coupling"] == "L3":
            reason = "L3"
        elif t["coupling"] not in auto_levels:
            reason = f"자동 배정 등급 밖({t['coupling']})"
        elif floor.search(text) or any(matches(p, floor_paths) for p in t["paths"]):
            reason = "필수 확인 규칙"
        elif t["assignee"] in low and t["coupling"] != "L0":
            reason = "담당자 한도 부족"
        if reason and t["route"] != "lead":
            t["route"] = "lead"
            notes.append(f"{t['id']}: {reason} 때문에 팀리더 승인으로 바꿨습니다")
        if paused:
            t["route"] = "lead"
        owners = {who for p in t["paths"] for who in owners_of(p, owner_rules)}
        if owners and t["assignee"] not in owners:
            notes.append(f"{t['id']}: 담당자 {t['assignee']}는 코드 오너({', '.join(sorted(owners))})가 아닙니다")

    # 파일이나 핫 모듈이 겹치면 순서를 붙입니다. 항상 앞에서 뒤로만 잇기 때문에 순환이 생기지 않습니다.
    ordered = sorted(tickets, key=lambda t: t["wave"])
    keys = {t["id"]: conflict_keys(t["paths"], cfg) for t in ordered}
    for i, later in enumerate(ordered):
        for earlier in ordered[:i]:
            shared = keys[earlier["id"]] & keys[later["id"]]
            if shared and earlier["id"] not in later["depends_on"]:
                later["depends_on"].append(earlier["id"])
                if earlier["wave"] == later["wave"]:
                    notes.append(f"{later['id']}: {earlier['id']}와 {sorted(shared)[0]}가 겹쳐 뒤로 미뤘습니다")
        for a in active:
            same_repo = (later.get("repo") or "") == (a.get("repo") or "")
            if same_repo and keys[later["id"]] & conflict_keys(a["paths"], cfg) and a["number"] not in later["depends_on"]:
                later["depends_on"].append(a["number"])
                notes.append(f"{later['id']}: 진행 중인 #{a['number']}와 파일이 겹쳐 뒤로 미뤘습니다")
    return ordered, errors, notes


def render(t, parent, deps):
    data = {"parent": parent, "id": t["id"], "coupling": t["coupling"], "route": t["route"], "owner": t["assignee"], "paths": t["paths"], "depends_on": deps}
    if t.get("repo"):
        data["repo"] = t["repo"]
    lines = [f"<!-- coord:{json.dumps(data, ensure_ascii=False)} -->", f"부모: #{parent} · 결합: {t['coupling']} · 제안 담당: {t['assignee']}", "", "## 목표", t.get("goal") or t["title"], "", "## 인수 기준"]
    lines += [f"- [ ] {a}" for a in t["acceptance"]] + ["", "## 예상 파일"] + [f"- `{p}`" for p in t["paths"]]
    if deps:
        lines += ["", "## 선행"] + [f"- #{d}" for d in deps]
    if t.get("reason"):
        lines += ["", "## 판단 근거", t["reason"]]
    return "\n".join(lines)


def best_effort(gh, path, body):
    """하위 이슈와 의존성 표시는 화면용입니다. 실패해도 해제 판단은 본문 메타데이터로 합니다."""
    try:
        gh.call("POST", path, body)
    except urllib.error.HTTPError as exc:
        print(f"표시용 연결 실패 {path}: {exc.code}")


def apply(gh, cfg, number, tickets, notes, notice):
    numbers, ids, rows = {}, {}, []
    for t in tickets:
        deps = [numbers[d] if isinstance(d, str) else d for d in t["depends_on"]]
        new = "lead-approval" if t["route"] == "lead" else ("blocked" if deps else "ready")
        issue = gh.call("POST", "issues", {"title": t["title"], "body": render(t, number, deps), "labels": [f"status:{new}", f"route:{t['route']}", t["coupling"]], "assignees": [] if t["route"] == "lead" else [t["assignee"]]})
        numbers[t["id"]], ids[issue["number"]] = issue["number"], issue["id"]
        best_effort(gh, f"issues/{number}/sub_issues", {"sub_issue_id": issue["id"]})
        for d in deps:
            ids.setdefault(d, gh.call("GET", f"issues/{d}")["id"])
            best_effort(gh, f"issues/{issue['number']}/dependencies/blocked_by", {"issue_id": ids[d]})
        rows.append(f"| #{issue['number']} {t['title']} | {t['coupling']} | {new} | {t['assignee']} | {', '.join(f'#{d}' for d in deps) or '없음'} |")
    summary = ["## 코디네이터 계획", "| 티켓 | 결합 | 상태 | 담당(제안) | 선행 |", "|---|---|---|---|---|", *rows]
    summary += ["", "거절은 티켓에 `/reject 사유`, 팀리더 승인은 `/approve`입니다."]
    if notes:
        summary += ["", "### 규칙으로 조정한 것", *[f"- {n}" for n in notes]]
    if notice:
        summary += ["", f"**팀 공지:** {notice}"]
    gh.comment(number, "\n".join(summary))
    waiting = sum(t["route"] == "lead" for t in tickets)
    notify(f"#{number} 계획 적용: 티켓 {len(tickets)}개, 팀리더 승인 대기 {waiting}개 (@{cfg['team']['lead']})")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("plan")
    parser.add_argument("--parent", type=int, required=True)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    gh, cfg = GitHub(), load_config()
    active = []
    for issue in gh.issues():
        data = meta(issue)
        if data and status(issue) != "rejected":
            active.append({"number": issue["number"], "status": status(issue), "assignee": assignee(issue), "paths": data["paths"], "repo": data.get("repo", "")})
    low = csv(os.environ.get("COORD_CAP_LOW"))
    try:
        plan = parse_plan(open(args.plan, encoding="utf-8").read())
        tickets, errors, notes = validate(plan, cfg, active, low, load_owner_rules())
    except (ValueError, AttributeError, TypeError) as exc:
        plan, tickets, errors, notes = {}, [], [f"계획 형식 오류: {exc}"], []
    for t in tickets:
        print(f"{t.get('id')} {t.get('coupling')} {t.get('route')} {t.get('assignee')} 차수 {t.get('wave')} 선행 {t.get('depends_on')} : {t.get('title')}")
    print("\n".join(notes))
    if errors:
        print("검증 실패:\n" + "\n".join(errors), file=sys.stderr)
    if args.dry_run:
        sys.exit(1 if errors else 0)
    parent = gh.call("GET", f"issues/{args.parent}")
    if "planned" in labels(parent):
        sys.exit(f"#{args.parent}에는 이미 계획을 적용했습니다")
    if errors:
        gh.comment(args.parent, "## 코디네이터 계획 거절\n" + "\n".join(f"- {e}" for e in errors) + "\n\n`needs-plan` 라벨을 다시 붙이면 재시도합니다.")
        gh.call("PATCH", f"issues/{args.parent}", {"labels": sorted((labels(parent) - {"needs-plan"}) | {"needs-human"})})
        sys.exit(1)
    # 중간에 실패해도 중복 생성되지 않도록 먼저 표시합니다.
    gh.call("PATCH", f"issues/{args.parent}", {"labels": sorted((labels(parent) - {"needs-plan"}) | {"planned"})})
    try:
        apply(gh, cfg, args.parent, tickets, notes, plan.get("notice_for_team"))
    except urllib.error.URLError as exc:
        gh.comment(args.parent, f"계획 적용이 중간에 실패했습니다: {exc}. 만들어진 티켓을 확인해 주세요.")
        gh.add_label(args.parent, "needs-human")
        raise


if __name__ == "__main__":
    main()
