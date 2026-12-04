#!/usr/bin/env python3
"""`.claude/settings.json`의 `enabledPlugins` 중 설치되지 않은 플러그인을 설치하는 SessionStart 훅입니다.
저장소의 `enabledPlugins`만으로는 설치되지 않아 이 훅이 대신 `claude plugin install`을 부릅니다.
`CI`가 있거나 `COORD_NO_PLUGINS=1`이면 아무것도 하지 않습니다."""
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

sys.dont_write_bytecode = True  # checkout에 __pycache__를 남기지 않습니다

ROOT = Path(os.environ.get("CLAUDE_PROJECT_DIR") or Path(__file__).resolve().parents[2])
HOME = Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude")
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
    """이 저장소에서 로드되는 플러그인 이름입니다. user 범위이거나, projectPath가 이 저장소(다른 worktree 포함)인 설치만 셉니다."""
    plugins = read_json(HOME / "plugins/installed_plugins.json").get("plugins")
    if not isinstance(plugins, dict):
        return set()
    here, seen, names = common_dir(ROOT), {}, set()
    for name, entries in plugins.items():
        for entry in entries if isinstance(entries, list) else []:
            if not isinstance(entry, dict):
                continue
            path = entry.get("projectPath")
            if entry.get("scope") == "user":
                names.add(name)
            elif isinstance(path, str) and Path(path).is_dir():
                if path not in seen:
                    seen[path] = common_dir(path)
                if here and seen[path] == here:
                    names.add(name)
    return names


def enabled():
    """켜진 플러그인 이름입니다. 저장소 settings.json의 목록에서 user 설정이나 settings.local.json이 false로 끈 것은 뺍니다."""
    project = read_json(ROOT / ".claude/settings.json").get("enabledPlugins")
    if not isinstance(project, dict):
        return []
    on = {name: bool(value) for name, value in project.items()}
    for path in (HOME / "settings.json", ROOT / ".claude/settings.local.json"):  # 뒤에 읽는 쪽이 우선입니다
        local = read_json(path).get("enabledPlugins")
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


def install(name, market):
    settings = ROOT / ".claude/settings.json"
    before = settings.read_bytes()
    try:
        claude("marketplace", "add", source(market), "--scope", "local")
        claude("install", name, "--scope", "project")
    finally:  # project 범위 설치는 settings.json을 다시 써서 작업 트리를 더럽힙니다. 내용은 같으니 원래 파일로 돌립니다
        if settings.read_bytes() != before:
            settings.write_bytes(before)


def main():
    if os.environ.get("CI") or os.environ.get("COORD_NO_PLUGINS") == "1":
        return
    markets = read_json(ROOT / ".claude/settings.json").get("extraKnownMarketplaces", {})
    have = installed()
    missing = [name for name in enabled() if name not in have]
    for name in missing:
        if not valid(r"[A-Za-z0-9._-]+@[A-Za-z0-9._-]+", name):
            print(f"[플러그인] {name!r}: 이름이 <이름>@<마켓> 형식이 아니라 건너뜁니다")
            continue
        market = markets.get(name.partition("@")[2]) if isinstance(markets, dict) else None
        if not source(market):
            print(f"[플러그인] {name}: extraKnownMarketplaces에 커밋 SHA로 고정한 GitHub 출처가 없어 건너뜁니다")
            continue
        try:
            install(name, market)
            print(f"[플러그인] {name} 설치를 마쳤습니다. `/reload-plugins`를 실행하거나 새 세션을 열면 쓸 수 있습니다")
        except (OSError, RuntimeError, subprocess.SubprocessError) as e:
            print(f"[플러그인] {name} 설치 실패: {e}. 직접 설치: claude plugin marketplace add {source(market)} --scope local && claude plugin install {name} --scope project")


if __name__ == "__main__":
    main()
