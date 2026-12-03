#!/usr/bin/env bash
# 게이트웨이를 뒤에서 띄우고 실행 토큰을 만듭니다. 진짜 키는 이 단계의 환경에만 둡니다. 키가 없으면 mock 모델로 대신합니다.
set -eu
if [ -z "${ANTHROPIC_API_KEY:-}${OPENAI_API_KEY:-}" ]; then
  echo "model=scripted" >> "$GITHUB_OUTPUT"
  exit 0
fi
LAB_GATEWAY_TOKEN="$(python3 -c 'import secrets; print(secrets.token_hex(24))')"
export LAB_GATEWAY_TOKEN
echo "::add-mask::$LAB_GATEWAY_TOKEN"
export LAB_GATEWAY_LOG="${RUNNER_TEMP:-/tmp}/gateway.jsonl"
nohup python3 scripts/lab/gateway.py "${LAB_GATEWAY_PORT:-8790}" "${LAB_GATEWAY_BIND:-127.0.0.1}" > "${RUNNER_TEMP:-/tmp}/gateway.log" 2>&1 &
echo "LAB_GATEWAY_TOKEN=$LAB_GATEWAY_TOKEN" >> "$GITHUB_ENV"
echo "model=gateway" >> "$GITHUB_OUTPUT"
