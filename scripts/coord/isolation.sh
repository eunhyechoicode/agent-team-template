#!/usr/bin/env bash
# 모델이 실행하는 명령이 회사 API 키를 읽지 못하게 합니다(CLAUDE_CODE_SUBPROCESS_ENV_SCRUB).
# Linux에서는 bubblewrap이 없으면 Claude Code가 시작되지 않고, GitHub-hosted 러너에는 기본으로 없습니다. claude-code-action의 설치 단계와 같습니다.
set -eu
[ "$(uname -s)" = Linux ] || exit 0
command -v bwrap >/dev/null || { sudo apt-get update -qq; sudo apt-get install -y --no-install-recommends bubblewrap socat; }
# Ubuntu 24.04부터 AppArmor가 일반 사용자의 네임스페이스를 막습니다. 이 설정이 없는 커널에서는 건너뜁니다.
if [ -f /proc/sys/kernel/apparmor_restrict_unprivileged_userns ]; then
  sudo sysctl -q -w kernel.apparmor_restrict_unprivileged_userns=0
fi
