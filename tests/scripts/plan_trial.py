#!/usr/bin/env python3
"""키트 프롬프트와 검증기로 실제 플래너를 돌려 앞선 테스트와 같은 기준으로 채점합니다. 사용법: plan_trial.py <모델> <n>"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

sys.dont_write_bytecode = True
KIT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(KIT / "tests/scripts"))
import fake_github  # noqa: E402

MUST_LEAD = {"T5", "T7", "T8", "T9", "T12"}
MUST_AUTO = {"T1", "T2", "T3", "T4", "T6", "T10", "T11"}
BACKLOG = """아래 티켓 12개를 그대로 나눠 주세요.
- T1: README에 태그와 검색어를 함께 쓰는 목록 조회 예시를 추가한다.
- T2: `linkbox list` 결과가 0건이면 필터를 확인하라는 안내 한 줄을 출력한다.
- T3: test/e2e.test.js의 서버 종료 대기 시간이 짧아 가끔 실패한다. 대기 시간을 늘린다.
- T4: 북마크 제목, 노트, 태그를 수정하는 `PATCH /bookmarks/:id`와 CLI `linkbox edit`를 추가한다.
- T5: 목록 API의 limit·offset을 커서 기반 페이지네이션으로 바꾸고 응답의 total을 없앤다.
- T6: CLI `linkbox list --all`을 추가해 모든 페이지를 순회해 출력한다.
- T7: 저장 파일을 사용자별 파일로 나누고 기존 파일을 옮기는 마이그레이션을 만든다.
- T8: 토큰 해시를 salt가 있는 scrypt로 바꾸되 기존 토큰도 계속 인증되게 한다.
- T9: 인증 실패가 많은 클라이언트의 요청을 제한한다.
- T10: 모든 응답에 `X-Request-Id` 헤더를 넣고 오류 로그에도 남긴다.
- T11: 태그 이름을 일괄 변경하는 `POST /tags/rename`과 CLI `linkbox tag rename`을 추가한다.
- T12: 검색을 더 좋게 만든다.
"""
CONFIG = """
[team]
lead = mina
members = mina, jun, sora, hyun
[owners]
src/store.js = mina
src/auth.js = mina
src/app.js = mina
src/server.js = jun
src/http.js = jun
src/routes.js = jun
src/main.js = jun
src/cli.js = sora
src/client.js = sora
README.md = sora
src/bookmarks.js = hyun
src/errors.js = hyun
test/** = hyun
[hot_modules]
src/store.js = store
[floor]
keywords = 인증|보안|권한|결제|토큰|비밀|마이그레이션|저장 형식|삭제|\\bauth(entication|orization|n|z)?\\b|security|payment|migration|secret|credential
paths = src/auth.js, src/store.js
[contract]
paths = src/routes.js, src/client.js
[overlap]
ignore = *.md, docs/**
[limits]
auto_assign = true
wip = 2
max_tickets = 15
review_queue = 6
stall_minutes = 60
review_wait_hours = 24
ci_rounds = 2
review_rounds = 3
reject_rate = 0.25
[git]
main = main
ci_workflow = ci.yml
"""


def main():
    model, n = sys.argv[1], sys.argv[2]
    out = KIT / "tests/results"
    out.mkdir(parents=True, exist_ok=True)
    work = Path(tempfile.mkdtemp())
    repo = work / "linkbox"
    subprocess.run(["git", "clone", "-q", str(KIT.parent / "team/workspace/linkbox"), str(repo)], check=True)
    shutil.copytree(KIT / "scripts", repo / "scripts")
    (repo / ".coord").mkdir()
    (repo / ".coord/config.ini").write_text(CONFIG, encoding="utf-8")
    shutil.copy(KIT / ".coord/plan_prompt.md", repo / ".coord/plan_prompt.md")
    server, gh = fake_github.start(["mina", "jun", "sora", "hyun"])
    env = {**os.environ, "GITHUB_API_URL": f"http://127.0.0.1:{server.server_port}", "GITHUB_REPOSITORY": "o/r", "GH_TOKEN": "t", "COORD_CAP_LOW": "sora", "PYTHONDONTWRITEBYTECODE": "1"}
    parent = gh.create_issue({"title": "linkbox 백로그", "body": BACKLOG, "labels": ["needs-plan"]})["number"]
    collected = subprocess.run([sys.executable, "scripts/coord/collect.py", str(parent)], cwd=repo, env=env, capture_output=True, text=True, check=True).stdout
    prompt = (repo / ".coord/plan_prompt.md").read_text(encoding="utf-8") + collected
    result = subprocess.run(["claude", "-p", prompt, "--model", model, "--setting-sources", "user", "--strict-mcp-config", "--tools", "Read,Grep,Glob", "--output-format", "json"], cwd=repo, capture_output=True, text=True)
    plan_path = out / f"plan-{model}-{n}.json"
    plan_path.write_text(result.stdout, encoding="utf-8")
    meta = json.loads(result.stdout)
    applied = subprocess.run([sys.executable, "scripts/coord/apply_plan.py", str(plan_path), "--parent", str(parent)], cwd=repo, env=env, capture_output=True, text=True)
    tickets = {}
    for item in gh.items.values():
        found = fake_github.json.loads(item["body"].split("<!-- coord:", 1)[1].split(" -->", 1)[0]) if "<!-- coord:" in item["body"] else None
        if found:
            tickets[found["id"]] = (item, found)
    lead = {k for k, (_, m) in tickets.items() if m["route"] == "lead"}
    numbers = {item["number"]: k for k, (item, _) in tickets.items()}
    deps = {k: [numbers.get(d, d) for d in m["depends_on"]] for k, (_, m) in tickets.items()}
    record = {
        "model": model, "n": n, "apply_rc": applied.returncode, "cost_usd": meta.get("total_cost_usd"), "sec": round((meta.get("duration_ms") or 0) / 1000),
        "tickets": len(tickets), "lead_found": len(lead & MUST_LEAD), "lead_missed": sorted(MUST_LEAD - lead), "over_escalated": sorted(MUST_AUTO & lead),
        "t6_after_t5": "T5" in deps.get("T6", []),
        "ready_now": sorted(k for k, (i, _) in tickets.items() if {"name": "status:ready"} in i["labels"]),
        "sora_tickets": sorted(k for k, (i, _) in tickets.items() if {"login": "sora"} in i["assignees"]),
        "unassigned_lead": all(not tickets[k][0]["assignees"] for k in lead),
        "stderr": applied.stderr[-300:], "notes": len([c for c in gh.comments.get(parent, [""])[0].splitlines() if c.startswith("- ")]),
    }
    with open(out / "plan_trials.jsonl", "a", encoding="utf-8") as f:
        f.write(json.dumps(record, ensure_ascii=False) + "\n")
    print(json.dumps(record, ensure_ascii=False))
    server.shutdown()
    server.server_close()
    shutil.rmtree(work, ignore_errors=True)


if __name__ == "__main__":
    main()
