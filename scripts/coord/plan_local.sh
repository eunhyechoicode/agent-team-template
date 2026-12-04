#!/usr/bin/env bash
# 1단계: 팀리더가 자기 로그인으로 플래너를 돌리고, 결과를 보고 적용합니다. 사용법: plan_local.sh <부모 이슈 번호>
set -euo pipefail
parent="$1"
cd "$(git rev-parse --show-toplevel)"
export GH_TOKEN="${GH_TOKEN:-$(gh auth token)}"
work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT
python3 scripts/coord/collect.py "$parent" > "$work/input.json"
COORD_NO_PLUGINS=1 claude -p "$(cat .coord/plan_prompt.md "$work/input.json")" --model "${COORD_MODEL:-claude-opus-5-5}" \
  --setting-sources user --strict-mcp-config --tools "Read,Grep,Glob" --output-format json < /dev/null > "$work/plan.json"
python3 scripts/coord/apply_plan.py "$work/plan.json" --parent "$parent" --dry-run
read -r -p "이 계획을 적용할까요? [y/N] " answer
if [ "$answer" = "y" ]; then
  python3 scripts/coord/apply_plan.py "$work/plan.json" --parent "$parent"
fi
