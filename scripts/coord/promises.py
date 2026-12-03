#!/usr/bin/env python3
"""제품의 계약(기능 목록, 규칙, 시나리오, MCP 도구, Skill 문구)을 다룹니다. 모델을 쓰지 않습니다.
사용법: promises.py decide <PR 번호> / promises.py post <결과 JSON> <PR 번호> / promises.py gaps
decide와 post는 계약을 바꾸는 PR의 AI 모순 검사를 돌릴지 정하고 결과를 PR 댓글로 답니다. gaps는 기능 목록의 누락과 코드 오너가 없는 파일을 출력합니다."""
import json
import os
import subprocess
import sys
from pathlib import Path

sys.dont_write_bytecode = True  # checkout에 __pycache__를 남기지 않습니다

from coordlib import ROOT, GitHub, csv, labels, load_config, load_owner_rules, matches, owners_of, run_url
from review import clean, failure_reason, parse_findings, read_result, said

MARK = "<!-- promise-check -->"
FAILED = "<!-- promise-check-failed -->"


def promise_paths(cfg):
    return csv(cfg.get("promises", "paths", fallback="")) + csv(cfg["contract"]["paths"])


def decide(gh, cfg, number):
    """계약 파일을 바꾸는 PR만 봅니다. PR마다 한 번이고, 다시 받으려면 review-again 라벨을 붙입니다."""
    pr = gh.call("GET", f"pulls/{number}")
    if pr["draft"] or os.environ.get("HAS_KEY") != "true":
        return False
    if not any(matches(f["filename"], promise_paths(cfg)) for f in gh.files(number)):
        return False
    return "review-again" in labels(pr) or not said(gh, number, MARK)


def line(row):
    files = ", ".join(f"`{clean(x)}`" for x in row.get("files") or [])
    return f"- **[{clean(row.get('kind'))}] {clean(row.get('summary'))}** {clean(row.get('detail'))}" + (f" ({files})" if files else "")


def post(gh, path, number):
    result = read_result(path)
    if result is None:
        if not said(gh, number, FAILED):
            reason = failure_reason(path)
            head = f"계약 검사를 끝내지 못했습니다: {reason}" if reason else "계약 검사를 끝내지 못했습니다."
            gh.comment(number, f"{FAILED}\n{head} 이 PR을 막지는 않습니다. 다시 돌리려면 `review-again` 라벨을 붙입니다. {run_url()}".rstrip())
    else:
        rows = parse_findings(result)
        if rows is None:
            body = f"{MARK}\n**계약 검사** 형식을 읽지 못해 원문을 답니다. 의견이고 판정이 아닙니다.\n\n{clean(result)}"
        elif rows:
            body = f"{MARK}\n**계약 검사** 기존 계약과 맞지 않을 수 있는 곳 {len(rows)}건. 계약의 코드 오너가 하나로 정한 뒤 병합합니다. 의견이고 판정이 아닙니다.\n" + "\n".join(line(r) for r in rows)
        else:
            body = f"{MARK}\n**계약 검사** 기존 계약과 맞지 않는 곳을 찾지 못했습니다. 의견이고 판정이 아닙니다."
        gh.comment(number, body)
    if "review-again" in labels(gh.call("GET", f"pulls/{number}")):
        gh.remove_label(number, "review-again")


def load_map(root, cfg):
    """기능 목록입니다. 없으면 None입니다. 형식이 틀리면 ValueError입니다."""
    import tomllib  # Python 3.11 이상. nightly 점검은 GitHub-hosted 러너의 Python으로 실행됩니다.

    path = Path(root) / cfg.get("promises", "map", fallback="lab/features.toml")
    return tomllib.loads(path.read_text(encoding="utf-8")) if path.exists() else None


def gaps(root, cfg):
    """기능 목록의 누락과 코드 오너가 없는 파일입니다. 행마다 title, detail, evidence, owner가 있습니다. 제목이 같으면 같은 누락입니다."""
    where = cfg.get("promises", "map", fallback="lab/features.toml")
    members = csv(cfg["team"]["members"])
    rows = []
    try:
        data = load_map(root, cfg)
    except ImportError:
        data = None
        print("Python 3.11 이상이 아니라 기능 목록을 건너뜁니다.")
    except ValueError as exc:
        data = None
        rows.append({"title": "기능 목록을 읽지 못했습니다", "detail": str(exc)[:300], "evidence": where})
    if data is not None:
        folder = Path(root) / "lab/scenarios"
        names = {p.stem for p in folder.glob("*.toml")}
        used = set()
        for feature in data.get("feature", []):
            name, owner = feature.get("name", "이름 없음"), feature.get("owner", "")
            linked = list(feature.get("scenarios", []))
            used.update(linked)
            missing = [s for s in linked if s not in names]
            if owner not in members:
                rows.append({"title": f"누락: {name}의 오너가 없습니다", "detail": f"owner가 팀에 없습니다: {owner or '비어 있음'}", "evidence": where})
            if missing:
                rows.append({"title": f"깨진 연결: {name}", "detail": f"없는 시나리오: {', '.join(missing)}", "evidence": where, "owner": owner})
            if not linked and not feature.get("checks"):
                rows.append({"title": f"누락: {name}", "detail": "확인하는 시나리오나 테스트가 없습니다. 시나리오를 추가하거나 checks에 테스트 이름을 적습니다.", "evidence": where, "owner": owner})
        stray = sorted(names - used)
        if stray:
            rows.append({"title": "기능 목록에 없는 시나리오", "detail": f"어느 기능에도 속하지 않습니다: {', '.join(stray[:20])}", "evidence": where})
    rules = load_owner_rules(root)
    listed = subprocess.run(["git", "ls-files"], cwd=root, capture_output=True, text=True)
    if rules is not None and listed.returncode == 0:
        orphans = [p for p in listed.stdout.splitlines() if not owners_of(p, rules)]
        if orphans:
            rows.append({"title": "코드 오너가 없는 파일", "detail": f"{len(orphans)}개입니다. {', '.join(orphans[:20])}", "evidence": "CODEOWNERS"})
    return rows


def main():
    gh, cfg = (GitHub() if sys.argv[1] != "gaps" else None), load_config()
    if sys.argv[1] == "decide":
        print(f"needed={'true' if decide(gh, cfg, int(sys.argv[2])) else 'false'}")
        print(f"paths={' '.join(promise_paths(cfg))}")
    elif sys.argv[1] == "post":
        post(gh, sys.argv[2], int(sys.argv[3]))
    elif sys.argv[1] == "gaps":
        print(json.dumps(gaps(ROOT, cfg), ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
