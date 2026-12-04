#!/usr/bin/env python3
"""`.claude/settings.json`의 `enabledPlugins` 중 설치되지 않은 플러그인을 설치하는 SessionStart 훅입니다.
저장소의 `enabledPlugins`만으로는 설치되지 않아 이 훅이 대신 `claude plugin install`을 부릅니다.
`CI`가 있거나 `COORD_NO_PLUGINS=1`이면 아무것도 하지 않습니다."""
import json
import os
import re
import subprocess
import sys
from pathlib import Path

sys.dont_write_bytecode = True  # checkout에 __pycache__를 남기지 않습니다

ROOT = Path(os.environ.get("CLAUDE_PROJECT_DIR") or Path(__file__).resolve().parents[2])


def read_json(path):
    try:
        data = json.loads(path.read_text())
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def installed():
    """설치 기록에 있는 플러그인 이름입니다. CLI는 설치를 경로별로 기록하지만 project 범위 플러그인은 같은 저장소의 worktree에서도 로드되므로 이름으로 봅니다."""
    home = Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude")
    plugins = read_json(home / "plugins/installed_plugins.json").get("plugins")
    return {name for name, entries in plugins.items() if entries} if isinstance(plugins, dict) else set()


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
    done = subprocess.run(["claude", "plugin", *args], cwd=ROOT, capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=55)  # 두 번 불러도 훅 제한 시간(120초) 안에 끝납니다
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
    settings = read_json(ROOT / ".claude/settings.json")
    markets = settings.get("extraKnownMarketplaces", {})
    enabled = settings.get("enabledPlugins")
    wanted = [name for name, on in enabled.items() if on] if isinstance(enabled, dict) else []
    missing = [name for name in wanted if name not in installed()]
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
            print(f"[플러그인] {name} 설치 실패: {e}. 직접 설치: claude plugin install {name} --scope project")


if __name__ == "__main__":
    main()
