#!/usr/bin/env python3
"""검증 에이전트의 판정을 PR 댓글로 남깁니다. triage(triage.py)가 이 표식을 읽습니다.
판정은 그때의 마지막 커밋에만 유효합니다. 커밋이 추가되면 다시 검증하고 다시 남깁니다.
사용법: verdict.py 12 --by claude --verdict pass|fix|human [--reason "이유"]"""
import argparse
import json
import sys

sys.dont_write_bytecode = True  # checkout에 __pycache__를 남기지 않습니다

from coordlib import GitHub, csv, load_config

WORDS = {"pass": "통과", "fix": "고칠 것 있음", "human": "사람 확인 필요"}


def main():
    parser = argparse.ArgumentParser(description="검증 판정을 PR에 남깁니다.")
    parser.add_argument("number", type=int, help="PR 번호")
    parser.add_argument("--by", required=True, help="검증 에이전트 이름. [triage] verifiers에 있어야 합니다")
    parser.add_argument("--verdict", required=True, choices=sorted(WORDS))
    parser.add_argument("--reason", default="", help="고칠 것 있음과 사람 확인 필요에는 꼭 적습니다")
    args = parser.parse_args()
    gh, cfg = GitHub(), load_config()
    known = csv(cfg.get("triage", "verifiers", fallback="claude, codex"))
    if args.by not in known:
        parser.error(f"--by는 {', '.join(known)} 중 하나여야 합니다")
    if args.verdict != "pass" and not args.reason.strip():
        parser.error("--reason에 이유를 적습니다. 재현한 방법이나 사람이 봐야 하는 이유입니다")
    sha = gh.call("GET", f"pulls/{args.number}")["head"]["sha"]
    mark = "<!-- verify:" + json.dumps({"by": args.by, "verdict": args.verdict, "sha": sha, "reason": args.reason.strip()}, ensure_ascii=False) + " -->"
    reason = f"\n{args.reason.strip()}" if args.reason.strip() else ""
    gh.comment(args.number, f"**검증 {args.by}: {WORDS[args.verdict]}** (`{sha[:7]}`){reason}\n{mark}")
    print(f"#{args.number} 검증 {args.by}: {WORDS[args.verdict]} ({sha[:7]})")


if __name__ == "__main__":
    main()
