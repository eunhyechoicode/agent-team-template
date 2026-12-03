#!/usr/bin/env bash
# 가상 사용자 장비에 필요한 것을 넣습니다. 이미지에 미리 넣어 두면 바로 끝납니다. root로 실행됩니다.
set -eu
cloud-init status --wait >/dev/null 2>&1 || true
command -v git >/dev/null || { apt-get update -qq; apt-get install -y -qq git >/dev/null; }
if ! command -v node >/dev/null; then
  arch="$(uname -m | sed 's/x86_64/x64/; s/aarch64/arm64/')"
  curl -fsSL "https://nodejs.org/dist/v22.22.1/node-v22.22.1-linux-$arch.tar.xz" | tar -xJ -C /usr/local --strip-components=1
fi
