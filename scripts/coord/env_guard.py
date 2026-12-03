#!/usr/bin/env python3
"""Bash 명령이 값을 채운 .env.secrets, .env.variables를 건드리지 못하게 막는 PreToolUse 훅입니다. .example 파일은 막지 않습니다.
notice.py와 달리 실패하면 막습니다. 보안 경계는 아닙니다. 경로를 바꿔 쓰거나 glob으로 감싼 명령은 잡지 못합니다."""
import json
import re
import sys

FILLED = re.compile(r"\.env\.(secrets|variables)(?!\.example)")


def deny(reason):
    print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny", "permissionDecisionReason": reason}}, ensure_ascii=False))


def main():
    command = json.loads(sys.stdin.read())["tool_input"].get("command") or ""
    if not isinstance(command, str):
        raise TypeError("command가 문자열이 아닙니다")
    if FILLED.search(command):
        deny("값을 채운 .env.secrets, .env.variables는 에이전트가 읽거나 쓰지 않습니다. 등록은 사람이 자기 터미널에서 합니다. .example 파일은 다룰 수 있습니다.")


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:  # 판단할 수 없으면 막습니다.
        deny(f"env_guard.py가 명령을 확인하지 못해 막았습니다: {exc}")
