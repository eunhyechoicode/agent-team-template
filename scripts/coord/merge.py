#!/usr/bin/env python3
"""PR을 병합하기 전에 확인하고, 의심되면 멈춰 사람에게 넘깁니다. GitHub의 브랜치 보호 규칙이 없는 저장소에서 씁니다.
보는 순서: PR의 상태, 사람이 꼭 보는 변경인지(triage.py와 같은 규칙), 자동 테스트, 두 검증 에이전트의 판정.
이 커밋에 판정이 없는 검증 에이전트에게는 [merge] ask_이름의 명령으로 그 자리에서 판정을 요청하고, 받은 판정을 PR에 남깁니다.
모두 통과할 때만 병합합니다. 모델은 변경 내용만 보고 판정하고, 병합하는 것은 이 스크립트입니다. 라벨은 붙이지 않습니다.
설정과 판정 요청 프롬프트는 이 폴더의 파일이 아니라 PR이 병합될 브랜치의 것을 GitHub에서 읽습니다. PR이 자기에게 유리하게 고친 목록이나 명령을 쓰지 않으려는 것입니다.
팀원의 PC에서 그 사람의 로그인으로 실행됩니다. 병합은 이 스크립트로만 하기로 팀이 정해야 의미가 있습니다.
사용법: merge.py 12 | merge.py 12 --dry-run"""
import argparse
import base64
import configparser
import json
import re
import shlex
import subprocess
import sys
import tempfile
import urllib.error
import urllib.parse

sys.dont_write_bytecode = True  # checkout에 __pycache__를 남기지 않습니다

from coordlib import GitHub, csv, notify
from triage import decide, gate
from verdict import WORDS

MARK = re.compile(r"<!-- merge:(\{.*?\}) -->", re.S)
# 응답의 마지막 줄입니다. 굵은 글씨나 코드 서식으로 감싼 것까지만 인정합니다.
ANSWER = re.compile(r"^[`*\s]*VERDICT:\s*(pass|fix|human)[`*\s]*$")
METHODS = ("squash", "merge", "rebase")
APPROVALS = ("flagged", "always")


class AskError(Exception):
    """판정을 요청했지만 응답을 받지 못했습니다. 판정으로 남기지 않고 멈춥니다."""


def option(cfg, name, fallback):
    return cfg.get("merge", name, fallback=fallback).strip()


def base_text(gh, ref, path):
    """PR이 들어갈 브랜치에 있는 파일의 글입니다."""
    data = gh.call("GET", f"contents/{urllib.parse.quote(path)}?ref={urllib.parse.quote(ref, safe='')}")
    return base64.b64decode(data["content"]).decode("utf-8")


def base_config(gh, ref):
    cfg = configparser.ConfigParser(delimiters=("=",), interpolation=None)
    cfg.optionxform = str  # type: ignore[assignment]
    cfg.read_string(base_text(gh, ref, ".coord/config.ini"))
    return cfg


def not_ready(gh, cfg, pr):
    """아직 병합할 수 없는 이유입니다. 없으면 빈 문자열입니다."""
    if pr.get("state") != "open":
        return "열려 있지 않습니다"
    if pr.get("draft"):
        return "초안입니다. Ready로 바꾼 뒤에 돌립니다"
    if pr.get("mergeable") is False:
        return "main과 충돌합니다. 충돌을 푼 뒤에 돌립니다"
    if pr.get("mergeable") is None:
        return "GitHub가 병합할 수 있는지 아직 계산하지 못했습니다. 잠시 뒤에 다시 돌립니다"
    if option(cfg, "strict", "true").lower() != "false":
        base = urllib.parse.quote(pr["base"]["ref"], safe="")
        behind = gh.call("GET", f"compare/{base}...{pr['head']['sha']}").get("behind_by", 0)
        if behind:
            return f"{pr['base']['ref']}보다 {behind}커밋 뒤처져 있습니다. 최신 {pr['base']['ref']}을 받아 테스트를 다시 돌린 뒤에 병합합니다"
    return ""


def tests(gh, sha, names):
    """꼭 통과해야 하는 자동 테스트 가운데 (실패한 것, 아직 결과가 없는 것)입니다. 통과로 인정하는 것은 success뿐입니다."""
    runs = {}
    for run in gh.call("GET", f"commits/{sha}/check-runs?per_page=100").get("check_runs", []):
        runs.setdefault(run.get("name"), []).append(run)
    statuses = {}
    for status in gh.pages(f"commits/{sha}/statuses"):  # 새 것부터 옵니다.
        statuses.setdefault(status.get("context"), status.get("state"))
    failed, waiting = [], []
    for name in names:
        latest = max(runs.get(name, []), key=lambda r: (r.get("started_at") or "", r.get("id") or 0), default=None)
        results = [latest.get("conclusion") if latest.get("status") == "completed" else None] if latest else []
        if name in statuses:
            results.append("success" if statuses[name] == "success" else None if statuses[name] == "pending" else "failure")
        if results and all(r == "success" for r in results):
            continue
        (waiting if not results or None in results else failed).append(name)
    return failed, waiting


def question(pr, files, limit, prompt):
    """검증 에이전트에게 보낼 프롬프트입니다. 보여 줄 수 없으면 (None, 이유)입니다."""
    hidden = [f["filename"] for f in files if not f.get("patch") and not (f.get("status") == "renamed" and not f.get("additions") and not f.get("deletions"))]
    if hidden:
        return None, "내용을 보여 줄 수 없는 파일이 있어 판정을 요청하지 못했습니다(큰 파일이나 이미지 같은 파일): " + ", ".join(f"`{x}`" for x in hidden[:6])
    parts = [prompt.strip(), "", "# 변경", f"제목: {pr.get('title') or ''}", "설명:", (pr.get("body") or "(없음)").strip(), ""]
    for f in files:
        parts += [f"## {f['filename']} ({f.get('status')}, +{f.get('additions', 0)} -{f.get('deletions', 0)})", f.get("patch") or "(이름만 바뀜)", ""]
    text = "\n".join(parts)
    if len(text) > limit:
        return None, f"변경 내용이 너무 커서({len(text)}자, 상한 {limit}자) 판정을 요청하지 못했습니다. 변경을 나누거나 사람이 봅니다"
    return text, ""


def ask(command, text, timeout):
    """명령에 프롬프트를 넣고 응답을 읽습니다. (판정, 이유)를 돌려주고, 응답을 받지 못하면 AskError입니다."""
    try:
        with tempfile.TemporaryDirectory() as empty:  # 저장소 밖의 빈 폴더에서 판정을 요청합니다.
            done = subprocess.run(shlex.split(command), input=text, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout, cwd=empty)
    except subprocess.TimeoutExpired:
        raise AskError(f"판정을 요청하지 못했습니다. {timeout}초 안에 응답하지 않았습니다")
    except OSError as exc:
        raise AskError(f"판정을 요청하지 못했습니다. 명령을 실행하지 못했습니다: {exc}")
    if done.returncode != 0:
        tail = (done.stderr or done.stdout or "").strip().splitlines()[-1:] or [""]
        raise AskError(f"판정을 요청하지 못했습니다. 명령이 실패했습니다(코드 {done.returncode}): {tail[0][:200]}")
    lines = [line.strip() for line in done.stdout.splitlines() if line.strip()]
    found = ANSWER.match(lines[-1]) if lines else None
    if not found:
        raise AskError("응답을 해석하지 못했습니다. 마지막 줄이 VERDICT: pass, fix, human 중 하나가 아닙니다")
    return found.group(1), "\n".join(lines[:-1])[:600]


def record(gh, number, name, verdict, sha, reason):
    """받은 판정을 verdict.py와 같은 표식으로 PR에 남깁니다."""
    reason = reason or ("" if verdict == "pass" else "이유를 적지 않았습니다")
    mark = "<!-- verify:" + json.dumps({"by": name, "verdict": verdict, "sha": sha, "reason": reason}, ensure_ascii=False) + " -->"
    gh.comment(number, f"**검증 {name}: {WORDS[verdict]}** (`{sha[:7]}`, 병합 전에 판정 요청)" + (f"\n{reason}" if reason else "") + f"\n{mark}")


def stop(gh, pr, reasons, dry):
    """멈춘 이유를 PR에 남기고 사람에게 알립니다. 같은 커밋에서 같은 이유면 다시 적지 않습니다."""
    number, sha = pr["number"], pr["head"]["sha"]
    print(f"#{number} 멈춥니다:\n" + "\n".join(f"- {r}" for r in reasons))
    if dry:
        return 1
    now = {"sha": sha, "reasons": reasons}
    marks = [m for c in gh.pages(f"issues/{number}/comments") for m in MARK.findall(c.get("body") or "")]
    try:
        before = json.loads(marks[-1]) if marks else None
    except ValueError:
        before = None
    if now != before:
        how = "멈춘 이유가 해결되면 `merge.py`를 다시 돌립니다. 사람이 확인하고 통과시키려면 작성자가 아닌 팀원이 GitHub 웹 화면에서 이 커밋을 승인합니다."
        gh.comment(number, f"**병합을 멈췄습니다** (`{sha[:7]}`)\n" + "\n".join(f"- {r}" for r in reasons) + f"\n\n{how}\n<!-- merge:" + json.dumps(now, ensure_ascii=False) + " -->")
        notify(f"#{number} 병합을 멈췄습니다. 사람이 확인해 주세요: {reasons[0]}")
    return 1


def why(result, text):
    """triage의 결과를 멈춘 이유로 옮깁니다."""
    return result["reasons"] or [text]


def main():
    parser = argparse.ArgumentParser(description="PR을 확인한 뒤 병합합니다. 의심되면 멈춥니다.")
    parser.add_argument("number", type=int, help="PR 번호")
    parser.add_argument("--dry-run", action="store_true", help="읽기만 합니다. 판정을 요청하지 않고, 기록을 남기지 않고, 병합하지 않습니다")
    args = parser.parse_args()
    gh, number = GitHub(), args.number
    pr = gh.call("GET", f"pulls/{number}")
    sha, base = pr["head"]["sha"], pr["base"]["ref"]
    try:
        cfg, prompt = base_config(gh, base), base_text(gh, base, ".coord/merge_prompt.md")
    except (urllib.error.HTTPError, KeyError, ValueError, configparser.Error) as exc:
        print(f"#{number} {base}의 `.coord/config.ini`와 `.coord/merge_prompt.md`를 읽지 못했습니다: {exc}")
        return 1
    method, required, approval = option(cfg, "method", "squash"), csv(option(cfg, "checks", "ci")), option(cfg, "approval", "flagged")
    if method not in METHODS:
        parser.error(f"[merge] method는 {', '.join(METHODS)} 중 하나여야 합니다")
    if approval not in APPROVALS:
        parser.error(f"[merge] approval은 {', '.join(APPROVALS)} 중 하나여야 합니다")
    if not required:
        parser.error("[merge] checks에 꼭 통과해야 하는 자동 테스트의 이름을 적습니다")

    problem = not_ready(gh, cfg, pr)
    if problem:
        print(f"#{number} {problem}")
        return 1
    result = decide(gh, cfg, pr)
    state, text = gate(result, True)
    if state != "success" and result["state"] in ("human", "fix"):
        return stop(gh, pr, why(result, text), args.dry_run)  # 사람이 꼭 보는 변경과 이미 고칠 것이 나온 커밋에는 판정을 요청하지 않습니다.
    if approval == "always" and not (result["approved"] and not result["objected"]):
        # 모든 변경을 사람이 승인하기로 한 저장소입니다. 승인 전에는 판정을 요청하지 않습니다.
        return stop(gh, pr, ["작성자가 아닌 팀원의 승인이 필요합니다. 이 저장소는 모든 변경을 사람이 승인한 뒤에 병합합니다(`[merge] approval = always`)"], args.dry_run)
    failed, waiting = tests(gh, sha, required)
    if failed or waiting:
        print(f"#{number} 자동 테스트가 통과하지 않았습니다." + (f" 실패: {', '.join(failed)}." if failed else "") + (f" 아직 결과 없음: {', '.join(waiting)}." if waiting else ""))
        return 1

    if state != "success":  # 이 커밋에 판정이 없는 검증 에이전트가 있습니다.
        if args.dry_run:
            print(f"#{number} 검증 {', '.join(result['missing'])}에게 판정을 요청해야 합니다")
            return 1
        asked, reason = question(pr, gh.files(number), int(option(cfg, "max_diff", "60000")), prompt)
        if asked is None:
            return stop(gh, pr, [reason], False)
        trouble, timeout = [], int(option(cfg, "timeout", "600"))
        for name in result["missing"]:
            command = option(cfg, f"ask_{name}", "")  # 설정에 적은 명령만 돌립니다. 숨은 기본값은 없습니다.
            if not command:
                trouble.append(f"검증 {name}에게 판정을 요청하는 명령이 없습니다. `[merge] ask_{name}`에 적습니다")
                continue
            print(f"#{number} 검증 {name}에게 판정을 요청합니다")
            try:
                verdict, reason = ask(command, asked, timeout)
            except AskError as exc:
                trouble.append(f"검증 {name}: {exc}")
                continue
            record(gh, number, name, verdict, sha, reason)
        pr = gh.call("GET", f"pulls/{number}")
        if pr["head"]["sha"] != sha:
            print(f"#{number} 확인하는 사이에 새 커밋이 올라왔습니다. 다시 돌립니다")
            return 1
        result = decide(gh, cfg, pr)
        state, text = gate(result, True)
        if trouble or state != "success":
            return stop(gh, pr, (why(result, text) if state != "success" else []) + trouble, False)

    if args.dry_run:
        print(f"#{number} 병합할 수 있습니다: {text}")
        return 0
    try:
        gh.call("PUT", f"pulls/{number}/merge", {"sha": sha, "merge_method": method})
    except urllib.error.HTTPError as exc:
        try:
            message = json.loads(exc.read() or b"{}").get("message") or str(exc)
        except ValueError:
            message = str(exc)
        print(f"#{number} GitHub가 병합을 거절했습니다: {message}")
        return 1
    notify(f"#{number} 합쳤습니다({method}, `{sha[:7]}`): {text}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
