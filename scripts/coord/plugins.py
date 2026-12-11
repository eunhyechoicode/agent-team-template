#!/usr/bin/env python3
"""`.claude/settings.json`의 `enabledPlugins` 중 설치되지 않았거나 마켓의 고정 커밋과 다르게 설치된 플러그인을 설치하는 SessionStart 훅입니다.
저장소의 `enabledPlugins`만으로는 설치되지 않아 이 훅이 대신 `claude plugin install`을 부릅니다.
공식 마켓(`claude-plugins-official`)은 CLI가 커밋 SHA 고정을 거부하므로 고정 없이 등록합니다.
pyright-lsp가 켜져 있으면 `.tool-versions`의 pyright가 PATH에 있는지 보고, 없거나 버전이 다르면 설치 명령을 안내합니다.
`CI`가 있거나 `COORD_NO_PLUGINS=1`이면 아무것도 하지 않습니다."""
import fcntl
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

sys.dont_write_bytecode = True  # checkout에 __pycache__를 남기지 않습니다

ROOT = Path(os.environ.get("CLAUDE_PROJECT_DIR") or Path(__file__).resolve().parents[2])
HOME = Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude")
OFFICIAL = "claude-plugins-official"
PYRIGHT = "pyright-lsp@claude-plugins-official"
NOTES = []  # 사용자에게 보일 안내입니다. SessionStart의 일반 stdout은 Claude에게만 가므로 main()이 systemMessage로 한 번에 냅니다
DEADLINE = time.monotonic() + 100  # 훅 제한 시간(120초)보다 먼저 끝내야 finally가 settings.json을 되돌립니다


def read_json(path):
    try:
        data = json.loads(path.read_text())
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def common_dir(path):
    """git 공통 디렉터리입니다. 같은 저장소의 worktree끼리 같습니다."""
    try:
        done = subprocess.run(["git", "rev-parse", "--path-format=absolute", "--git-common-dir"], cwd=path, capture_output=True, text=True, timeout=5)
    except (OSError, subprocess.SubprocessError):
        return None
    return (done.stdout.strip() or None) if done.returncode == 0 else None


def installed():
    """이 저장소에서 로드되는 플러그인 이름과, 마켓의 고정 커밋으로 설치됐는지입니다. user 범위이거나, projectPath가 이 저장소(다른 worktree 포함)인 설치만 셉니다.
    git 저장소가 아니면 projectPath가 ROOT와 같은 설치만 셉니다. 마켓을 커밋으로 고정하지 않았으면 항상 True입니다.
    user 범위 설치는 고정 커밋일 때만 셉니다. 다르면 project 범위로 새로 설치합니다."""
    plugins = read_json(HOME / "plugins/installed_plugins.json").get("plugins")
    if not isinstance(plugins, dict):
        return {}
    markets = read_json(ROOT / ".claude/settings.json").get("extraKnownMarketplaces")
    here, root, seen, names = common_dir(ROOT), ROOT.resolve(), {}, {}
    for name, entries in plugins.items():
        pin = source(markets.get(name.partition("@")[2])) if isinstance(markets, dict) else None
        for entry in entries if isinstance(entries, list) else []:
            if not isinstance(entry, dict):
                continue
            current = not pin or entry.get("gitCommitSha") == pin.partition("#")[2]
            path = entry.get("projectPath")
            if entry.get("scope") == "user":
                if current:
                    names[name] = True
            elif isinstance(path, str) and Path(path).is_dir():
                if path not in seen:
                    seen[path] = common_dir(path)
                if (seen[path] == here) if here else Path(path).resolve() == root:
                    names[name] = names.get(name) or current
    return names


def enabled():
    """켜진 플러그인 이름입니다. 저장소 settings.json의 목록에서 settings.local.json이 false로 끈 것은 뺍니다.
    user 설정은 project 설정보다 우선순위가 낮아 Claude Code도 끄지 않으므로 보지 않습니다."""
    project = read_json(ROOT / ".claude/settings.json").get("enabledPlugins")
    if not isinstance(project, dict):
        return []
    on = {name: bool(value) for name, value in project.items()}
    local = read_json(ROOT / ".claude/settings.local.json").get("enabledPlugins")
    if isinstance(local, dict):
        on.update({name: bool(value) for name, value in local.items() if name in on})
    return [name for name, value in on.items() if value]


def valid(pattern, value):
    """settings 값이 CLI 인자로 넘겨도 되는 형식인지 봅니다. `-`로 시작하면 옵션으로 읽히므로 막습니다."""
    return isinstance(value, str) and not value.startswith("-") and re.fullmatch(pattern, value) is not None


def source(market):
    """`extraKnownMarketplaces`의 GitHub 출처를 `owner/repo#<커밋 SHA>`로 돌려줍니다. 형식이 다르거나 SHA로 고정하지 않았으면 None입니다."""
    src = market.get("source") if isinstance(market, dict) else None
    if not isinstance(src, dict) or src.get("source") != "github":
        return None
    if not valid(r"[A-Za-z0-9-]+/[A-Za-z0-9._-]+", src.get("repo")) or not valid(r"[0-9a-f]{40}", src.get("ref")):
        return None
    return f"{src['repo']}#{src['ref']}"


def claude(*args):
    left = DEADLINE - time.monotonic()
    if left < 5:
        raise RuntimeError("훅 제한 시간이 모자라 다음 세션에서 다시 시도합니다")
    done = subprocess.run(["claude", "plugin", *args], cwd=ROOT, capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=left)
    if done.returncode != 0:
        lines = (done.stderr or done.stdout).strip().splitlines()
        raise RuntimeError(lines[-1] if lines else f"exit {done.returncode}")


def commands(name, market, stale):
    """설치에 부를 `claude plugin` 인자 목록입니다. 마켓을 project 범위로 먼저 등록합니다. 이미 있으면 CLI가 그대로 둡니다.
    다른 커밋으로 설치돼 있으면(stale) 먼저 지웁니다. 마켓의 ref가 바뀌어도 install과 update는 같은 버전 문자열이면 다시 받지 않습니다."""
    repo = "anthropics/claude-plugins-official" if name.partition("@")[2] == OFFICIAL else source(market)
    remove = [["uninstall", name, "--scope", "project"]] if stale else []
    return [["marketplace", "add", repo, "--scope", "project"], *remove, ["install", name, "--scope", "project"]]


def install(name, market, stale):
    settings = ROOT / ".claude/settings.json"
    before = settings.read_bytes()
    try:
        for args in commands(name, market, stale):
            claude(*args)
    finally:  # project 범위 등록과 설치는 settings.json을 다시 써서 작업 트리를 더럽힙니다. 내용은 같으니 원래 파일로 돌립니다
        if settings.read_bytes() != before:
            settings.write_bytes(before)


def locked():
    """설치 잠금을 잡습니다. 동시에 시작한 세션이 서로의 settings.json 복사본으로 되돌리지 않게 합니다. 제한 시간 안에 못 잡으면 None입니다."""
    (HOME / "plugins").mkdir(parents=True, exist_ok=True)
    lock = open(HOME / "plugins/coord-install.lock", "w")
    while True:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return lock
        except BlockingIOError:
            if DEADLINE - time.monotonic() < 10:
                lock.close()
                return None
            time.sleep(0.5)


def pinned(tool):
    """`.tool-versions`에 적힌 도구 버전입니다. 없으면 None입니다."""
    try:
        lines = (ROOT / ".tool-versions").read_text().splitlines()
    except OSError:
        return None
    for line in lines:
        parts = line.partition("#")[0].split()
        if len(parts) >= 2 and parts[0] == tool:
            return parts[1]
    return None


def output(*args):
    """명령의 표준 출력입니다. 명령이 없거나 실패하면 None입니다."""
    try:
        done = subprocess.run(args, cwd=ROOT, capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=30)
    except (OSError, subprocess.SubprocessError):
        return None
    return done.stdout.strip() if done.returncode == 0 else None


def check_pyright():
    """pyright-lsp는 PATH의 `pyright-langserver`를 띄웁니다. 없으면 코드 작업 중에야 실패하므로 세션 시작에 알립니다.
    설치는 하지 않고 명령만 안내합니다. asdf에는 pyright 플러그인이 없어 `asdf install`이 설치하지 않습니다."""
    want = pinned("pyright")
    if not valid(r"[0-9][0-9A-Za-z.+-]*", want) or PYRIGHT not in enabled():  # 안내 명령에 넣는 값이라 버전 형식만 받습니다
        return
    found = shutil.which("pyright-langserver") and output("pyright", "--version")
    have = found.removeprefix("pyright ") if found else None
    if have == want:
        return
    hint = f"uv tool install pyright=={want}"
    bin_dir = output("uv", "tool", "dir", "--bin")
    if not bin_dir or bin_dir not in os.environ.get("PATH", "").split(os.pathsep):
        hint += " && uv tool update-shell"
    NOTES.append(f"[pyright] .tool-versions의 pyright {want}이 필요합니다(지금: {have or '없음'}). 설치: {hint}. 설치한 뒤 새 터미널에서 Claude Code를 다시 엽니다")


def main():
    if os.environ.get("CI") or os.environ.get("COORD_NO_PLUGINS") == "1":
        return
    check_pyright()
    install_missing()
    if NOTES:
        text = "\n".join(NOTES)
        print(json.dumps({"systemMessage": text, "hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": text}}, ensure_ascii=False))


def install_missing():
    if all(installed().get(name) for name in enabled()):
        return
    lock = locked()
    if lock is None:
        NOTES.append("[플러그인] 다른 세션이 설치 중이라 건너뜁니다. 다음 세션에서 다시 확인합니다")
        return
    with lock:
        run()


def run():
    markets = read_json(ROOT / ".claude/settings.json").get("extraKnownMarketplaces", {})
    have = installed()
    missing = [name for name in enabled() if not have.get(name)]
    for name in missing:
        if not valid(r"[A-Za-z0-9._-]+@[A-Za-z0-9._-]+", name):
            NOTES.append(f"[플러그인] {name!r}: 이름이 <이름>@<마켓> 형식이 아니라 건너뜁니다")
            continue
        market = markets.get(name.partition("@")[2]) if isinstance(markets, dict) else None
        if name.partition("@")[2] != OFFICIAL and not source(market):
            NOTES.append(f"[플러그인] {name}: extraKnownMarketplaces에 커밋 SHA로 고정한 GitHub 출처가 없어 건너뜁니다")
            continue
        stale = name in have
        try:
            install(name, market, stale)
            NOTES.append(f"[플러그인] {name} 설치를 마쳤습니다. `/reload-plugins`를 실행하거나 새 세션을 열면 쓸 수 있습니다")
        except (OSError, RuntimeError, subprocess.SubprocessError) as e:
            NOTES.append(f"[플러그인] {name} 설치 실패: {e}. 직접 설치: " + " && ".join("claude plugin " + " ".join(args) for args in commands(name, market, stale)))


if __name__ == "__main__":
    main()
