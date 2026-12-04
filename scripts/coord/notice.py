#!/usr/bin/env python3
"""세션에 ASSIGN과 CHANGE를 전달하는 훅입니다. 모델 없이 Git과 이슈만 읽습니다. 사용법: notice.py session|pretool|stop"""
import json
import os
import subprocess
import sys
import time
from pathlib import Path

sys.dont_write_bytecode = True  # checkout에 __pycache__를 남기지 않습니다

import coordlib
from coordlib import GitHub, csv, git, load_config, matches, signatures, status, ticket_board


def state_path(name):
    return coordlib.ROOT / git("rev-parse", "--git-path", name)


def hook_input():
    """Claude Code가 훅에 넘기는 JSON입니다. 손으로 돌리면 비어 있습니다."""
    if sys.stdin.isatty():
        return {}
    try:
        return json.loads(sys.stdin.read() or "{}")
    except ValueError:
        return {}


def follow_worktree(where):
    """데스크톱 앱의 worktree 세션과 worktree 안의 하위 에이전트에서는 훅이 원래 checkout에서 실행됩니다.
    Claude가 일하는 곳(훅 입력의 cwd)이 같은 저장소의 다른 worktree면 그쪽 브랜치를 봅니다."""
    def locate(path):
        found = subprocess.run(["git", "-C", str(path), "rev-parse", "--path-format=absolute", "--git-common-dir", "--show-toplevel"], capture_output=True, text=True)
        return found.stdout.splitlines() if found.returncode == 0 else None
    here, there = locate(coordlib.ROOT), locate(where) if where else None
    if here and there and here[0] == there[0]:
        coordlib.ROOT = Path(there[1])


def fetch(main, seconds):
    stamp = state_path("coord_fetch_stamp")
    if seconds and stamp.exists() and time.time() - stamp.stat().st_mtime < seconds:
        return
    git("fetch", "-q", "origin", main, check=False)
    stamp.touch()


def change_notice(cfg):
    """(main 끝 커밋, 내 변경 유무, 통지문)을 돌려줍니다. 계약이나 내가 고친 파일이 바뀌었을 때만 통지합니다."""
    main = cfg["git"]["main"]
    remote = f"origin/{main}"
    base = git("merge-base", "HEAD", remote, check=False)
    if not base or git("rev-parse", "--abbrev-ref", "HEAD") == main:
        return None
    commits = git("log", "--format=- %h %s", f"{base}..{remote}").splitlines()
    if not commits:
        return None
    changed = git("diff", "--name-only", base, remote).splitlines()
    mine = set(git("diff", "--name-only", base, "HEAD").splitlines()) | set(git("diff", "--name-only").splitlines()) | set(git("ls-files", "--others", "--exclude-standard").splitlines())
    hits = [p for p in changed if matches(p, csv(cfg["contract"]["paths"])) or p in mine]
    if not hits:
        return None
    sigs = signatures(git("diff", base, remote, "--", *hits))
    lines = [f"[변경 통지] origin/{main}이 내 기준보다 {len(commits)}커밋 앞섰고 계약 또는 내 파일이 바뀌었습니다.", *commits[:5], f"바뀐 파일: {', '.join(hits[:8])}"]
    if sigs:
        lines += ["바뀐 시그니처:", *sigs]
    lines.append(f"팀 규칙: 계속하기 전에 origin/{main}으로 rebase하고, 바뀐 계약에 맞춰 코드를 고치세요.")
    return git("rev-parse", remote), bool(mine), "\n".join(lines)


def my_tickets():
    gh = GitHub()
    me = gh.me(timeout=5)
    rows = ticket_board(gh, load_config()).call("GET", f"issues?state=open&assignee={me}&per_page=30")
    tickets = [f"#{x['number']} [{status(x)}] {x['title']}" for x in rows if status(x) and "pull_request" not in x]
    return f"[내 티켓] {me}\n" + "\n".join(tickets) if tickets else ""


def poteto_mode():
    """pstack이 설치돼 있으면 poteto-mode를 따르라는 안내를 돌려줍니다. poteto-mode는 Skill 도구로 켜지지 않아 Read로 읽게 합니다."""
    plugins = Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude") / "plugins"
    try:
        installed = json.loads((plugins / "installed_plugins.json").read_text())["plugins"].get("pstack@cursor-plugins", [])
        roots = [Path(x["installPath"]) for x in installed if x.get("installPath")]
    except (OSError, ValueError, KeyError, AttributeError, TypeError):
        roots = []
    skills = [r / "skills/poteto-mode/SKILL.md" for r in roots if (r / "skills/poteto-mode/SKILL.md").is_file()]
    if not skills:  # 설치 기록이 없으면 캐시에서 가장 최근에 받은 것을 씁니다
        skills = sorted(plugins.glob("cache/cursor-plugins/pstack/*/skills/poteto-mode/SKILL.md"), key=lambda p: (p.stat().st_mtime, str(p)), reverse=True)
    if not skills:
        return ""
    skill = skills[0]
    adapter = skill.parents[2] / "docs/harness/claude-code.md"
    return (f"[poteto-mode] 이 저장소는 pstack의 poteto-mode로 일합니다. poteto-mode는 Skill 도구로 켜지지 않으므로 작업 전에 두 파일을 Read로 읽고 따릅니다: {skill}, {adapter}. "
            "AGENTS.md와 다르면 AGENTS.md가 우선합니다.")


def main(mode):
    hook = hook_input()
    if mode == "session":
        try:
            if poteto := poteto_mode():
                print(poteto)
        except OSError:
            pass
    follow_worktree(hook.get("cwd"))
    cfg = load_config()
    fetch(cfg["git"]["main"], int(os.environ.get("COORD_FETCH_SECONDS", "60")) if mode == "pretool" else 0)
    notice = change_notice(cfg)
    if mode == "session":
        try:
            print(my_tickets())
        except OSError:
            pass
        if notice:
            print(notice[2])
    elif mode == "pretool" and notice:
        seen = state_path("coord_notice_seen")
        if not seen.exists() or seen.read_text() != notice[0]:
            seen.write_text(notice[0])
            print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "additionalContext": notice[2]}}, ensure_ascii=False))
    elif mode == "stop" and notice and notice[1]:
        # 한 번 막은 뒤에는 다시 막지 않습니다. main이 계속 움직여도 세션이 끝날 수 있어야 합니다.
        if not hook.get("stop_hook_active"):
            print(json.dumps({"decision": "block", "reason": notice[2] + "\n테스트를 다시 돌리고 커밋한 뒤 끝내세요."}, ensure_ascii=False))


if __name__ == "__main__":
    try:
        main(sys.argv[1])
    except Exception as exc:  # 훅 오류가 개발자 세션을 막으면 안 됩니다. 강제는 CI가 합니다.
        print(f"notice.py 오류: {exc}", file=sys.stderr)
