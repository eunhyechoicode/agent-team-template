#!/usr/bin/env python3
"""사람이 티켓을 만들고 담당자를 정합니다. 뼈대가 갖춰질 때까지 쓰는 방법입니다.
열린 티켓과 같은 파일이나 같은 핫 모듈 묶음을 건드리면 그 티켓을 선행으로 넣습니다. 묶음마다 한 번에 하나씩입니다.
사용법: new_ticket.py "제목" --to 로그인 [--level L1] [--goal 목표] [--accept 기준 ...] [--paths a,b] [--depends 12,13] [--parent 50] [--repo 조직/저장소]"""
import argparse
import json
import sys

sys.dont_write_bytecode = True  # checkout에 __pycache__를 남기지 않습니다

from apply_plan import conflict_keys
from coordlib import GitHub, csv, load_config, meta, status, ticket_board


def body_of(args, deps, number_parent):
    data = {"parent": number_parent, "id": "사람", "coupling": args.level, "route": "human", "owner": args.to, "paths": csv(args.paths), "depends_on": deps}
    if args.repo:
        data["repo"] = args.repo
    lines = [f"<!-- coord:{json.dumps(data, ensure_ascii=False)} -->", "", "## 목표", args.goal or args.title, "", "## 인수 기준"]
    lines += [f"- [ ] {a}" for a in args.accept] or ["- [ ] 적어 주세요"]
    if csv(args.paths):
        lines += ["", "## 예상 파일"] + [f"- `{p}`" for p in csv(args.paths)]
    if deps:
        lines += ["", "## 선행"] + [f"- #{d}" for d in deps]
    return "\n".join(lines)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("title")
    parser.add_argument("--to", required=True)
    parser.add_argument("--level", default="L1", choices=["L0", "L1", "L2", "L3"])
    parser.add_argument("--goal", default="")
    parser.add_argument("--accept", action="append", default=[])
    parser.add_argument("--paths", default="")
    parser.add_argument("--depends", default="")
    parser.add_argument("--parent", type=int)
    parser.add_argument("--repo", default="", help="여러 저장소일 때 코드가 있는 저장소")
    args = parser.parse_args()
    gh, cfg = GitHub(), load_config()
    if args.to not in csv(cfg["team"]["members"]):
        sys.exit(f"팀에 없는 담당자입니다: {args.to}")
    board = ticket_board(gh, cfg)
    deps = [int(x) for x in csv(args.depends)]
    issues = board.issues()
    mine = conflict_keys(csv(args.paths), cfg)
    for other in issues:
        data = meta(other)
        if not data or status(other) == "rejected" or other["number"] in deps or data.get("repo", "") != args.repo:
            continue
        shared = mine & conflict_keys(data["paths"], cfg)
        if shared:
            deps.append(other["number"])
            print(f"#{other['number']}와 {sorted(shared)[0]}가 겹쳐 선행으로 넣었습니다")
    open_numbers = {x["number"] for x in issues}
    new = "blocked" if set(deps) & open_numbers else "ready"
    labels = [f"status:{new}", "route:human", args.level]
    issue = board.call("POST", "issues", {"title": args.title, "body": body_of(args, deps, args.parent), "labels": labels, "assignees": [args.to]})
    print(f"티켓 #{issue['number']} {new}, 담당 @{args.to}")


if __name__ == "__main__":
    main()
