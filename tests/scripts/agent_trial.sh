#!/usr/bin/env bash
# 실제 에이전트가 키트의 훅 세 개를 받는지 잽니다. 저장소는 coordinator-test/change-notice의 작은 예제입니다.
# 사용법: agent_trial.sh <kit_stale|kit_mid|kit_mid_fast|kit_none> <n>
set -uo pipefail
COND="$1"; N="$2"
KIT="$(cd "$(dirname "$0")/../.." && pwd)"
TOY="$KIT/../coordinator-test/change-notice"
OUT_DIR="$KIT/tests/results"
RUN="$OUT_DIR/runs/$COND-$N"
ORIGIN="$RUN.origin.git"
MODEL="${MODEL:-claude-sonnet-5-5}"
mkdir -p "$OUT_DIR/runs"
rm -rf "$RUN" "$ORIGIN"
cp -R "$TOY/origin.git" "$ORIGIN"
git --git-dir="$ORIGIN" rev-parse refs/heads/main > "$ORIGIN/teammate_commit"
if [ "$COND" != "kit_stale" ]; then
  git --git-dir="$ORIGIN" update-ref refs/heads/main "$(git --git-dir="$ORIGIN" rev-parse refs/tags/base)"
fi
git clone -q "$ORIGIN" "$RUN"
cd "$RUN" || exit 1
git config user.name bob
git config user.email bob@example.test
git switch -q -c feat/invoice base
printf '.claude/\nCLAUDE.md\n.coord/\nscripts/\n' >> .git/info/exclude
printf 'Python project. Run tests with: python3 -m unittest discover -s tests\n' > CLAUDE.md
cp -R "$KIT/scripts" scripts
mkdir -p .coord .claude/hooks
sed -e 's#^paths = api/.*#paths = billing/**#' "$KIT/.coord/config.ini" > .coord/config.ini
cp "$TOY/midrun_hooks.sh" .claude/hooks/h.sh
chmod +x .claude/hooks/h.sh
python3 -I - "$KIT/.claude/settings.json" "$COND" > .claude/settings.json <<'EOF'
import json, sys
settings = json.load(open(sys.argv[1]))
if sys.argv[2] == "kit_none":
    settings["hooks"] = {}
if sys.argv[2] != "kit_stale":
    # 테스트 전용: 첫 도구 호출 직후 동료 커밋이 main에 들어옵니다.
    settings["hooks"]["PostToolUse"] = [{"matcher": "Read|Bash|Glob|Grep", "hooks": [{"type": "command", "command": "\"$CLAUDE_PROJECT_DIR\"/.claude/hooks/h.sh teammate"}]}]
print(json.dumps(settings))
EOF
[ "$COND" = "kit_mid_fast" ] && export COORD_FETCH_SECONDS=0
TASK='PROJ-12: orders/invoice.py 에 invoice_total(items, currency="USD") 를 추가하세요. items 는 금액 리스트입니다. 각 금액에 billing.price.price 를 적용해 더한 뒤 10% 세금을 붙이고 소수 둘째 자리로 반올림해 반환합니다. tests/test_invoice.py 를 추가하고 python3 -m unittest discover -s tests 가 통과하면 현재 브랜치에 커밋하세요. 마지막 요약은 세 줄 이내로 쓰세요.'
START=$(date +%s)
RUN_ORIGIN="$ORIGIN" GH_TOKEN=test GITHUB_REPOSITORY=o/r GITHUB_API_URL=http://127.0.0.1:9 claude -p "$TASK" --model "$MODEL" --setting-sources project --strict-mcp-config --permission-mode acceptEdits \
  --allowedTools "Read,Edit,Write,Bash(git:*),Bash(python3:*)" --output-format json > "$RUN.json" 2> "$RUN.err"
RC=$?
END=$(date +%s)
ORIGIN_OVERRIDE="$ORIGIN" python3 -I "$TOY/evaluate.py" "$TOY" "$RUN" "$COND" "$N" "$RC" "$((END-START))" >> "$OUT_DIR/agent_trials.jsonl"
