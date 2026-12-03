#!/usr/bin/env python3
"""플래너 입력을 출력합니다: 부모 이슈, 팀, 이미 열려 있는 티켓. 사용법: collect.py <부모 이슈 번호>"""
import json
import os
import sys

sys.dont_write_bytecode = True  # checkout에 __pycache__를 남기지 않습니다

from coordlib import CATCH_ALL, GitHub, assignee, csv, load_config, load_owner_rules, meta, status


def collect(gh, cfg, number):
    parent = gh.call("GET", f"issues/{number}")
    open_tickets = []
    for issue in gh.issues():
        data = meta(issue)
        if data and status(issue) != "rejected":
            open_tickets.append({"number": issue["number"], "title": issue["title"], "status": status(issue), "assignee": assignee(issue), "paths": data["paths"], "repo": data.get("repo", "")})
    rules = load_owner_rules() or []
    return {
        "parent": {"number": parent["number"], "title": parent["title"], "body": parent["body"]},
        "members": csv(cfg["team"]["members"]),
        "lead": cfg["team"]["lead"],
        "low_capacity": csv(os.environ.get("COORD_CAP_LOW")),
        "owners": [{"pattern": pattern, "owners": owners} for pattern, owners, _ in rules if pattern not in CATCH_ALL],
        "contract": csv(cfg["contract"]["paths"]),
        "hot_modules": dict(cfg["hot_modules"]),
        "active": open_tickets,
        "repos": csv(cfg.get("project", "repos", fallback="")),
    }


if __name__ == "__main__":
    config = load_config()
    if config.get("team", "assign_by", fallback="human") != "ai":
        sys.exit("지금은 사람이 티켓을 만들고 배정하는 단계입니다. AI에게 맡기려면 .coord/config.ini의 [team] assign_by를 ai로 바꿉니다.")
    print(json.dumps(collect(GitHub(), load_config(), int(sys.argv[1])), ensure_ascii=False, indent=1))
