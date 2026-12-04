#!/usr/bin/env python3
"""`.claude/settings.json`의 `enabledPlugins` 중 설치되지 않은 플러그인을 설치하는 SessionStart 훅입니다.
저장소의 `enabledPlugins`만으로는 설치되지 않아 이 훅이 대신 `claude plugin install`을 부릅니다.
`CI`가 있거나 `COORD_NO_PLUGINS=1`이면 아무것도 하지 않습니다."""
import json
import os
import subprocess
import sys
from pathlib import Path

sys.dont_write_bytecode = True  # checkout에 __pycache__를 남기지 않습니다

ROOT = Path(os.environ.get("CLAUDE_PROJECT_DIR") or Path(__file__).resolve().parents[2])


def read_json(path):
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return {}


def installed():
    """설치 기록에 있는 플러그인 이름입니다. CLI는 설치를 경로별로 기록하지만 project 범위 플러그인은 같은 저장소의 worktree에서도 로드되므로 이름으로 봅니다."""
    home = Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude")
    plugins = read_json(home / "plugins/installed_plugins.json").get("plugins")
    return {name for name, entries in plugins.items() if entries} if isinstance(plugins, dict) else set()


def source(market):
    """`extraKnownMarketplaces`의 GitHub 출처를 `owner/repo#ref`로 돌려줍니다."""
    src = market.get("source", {})
    if src.get("source") != "github" or not src.get("repo"):
        return None
    return src["repo"] + (f"#{src['ref']}" if src.get("ref") else "")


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
    wanted = [name for name, on in settings.get("enabledPlugins", {}).items() if on]
    missing = [name for name in wanted if name not in installed()]
    for name in missing:
        market = markets.get(name.partition("@")[2], {})
        if not source(market):
            print(f"[플러그인] {name}: settings.json의 extraKnownMarketplaces에 GitHub 출처가 없어 설치하지 못했습니다")
            continue
        try:
            install(name, market)
            print(f"[플러그인] {name} 설치를 마쳤습니다. `/reload-plugins`를 실행하거나 새 세션을 열면 쓸 수 있습니다")
        except (OSError, RuntimeError, subprocess.SubprocessError) as e:
            print(f"[플러그인] {name} 설치 실패: {e}. 직접 설치: claude plugin install {name} --scope project")


if __name__ == "__main__":
    main()
