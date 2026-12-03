#!/usr/bin/env bash
# .coord/actions-policy.json을 저장소 Actions 정책으로 적용합니다. 같은 이름의 정책이 있으면 고치고, 없으면 만듭니다.
# 저장소 관리(Administration) 권한이 있는 토큰이 필요합니다. bootstrap.sh와 actions-policy 워크플로가 씁니다.
set -euo pipefail
cd "$(git rev-parse --show-toplevel)"
file=.coord/actions-policy.json
version="X-GitHub-Api-Version: 2026-03-10"
name="$(python3 -c 'import json, sys; print(json.load(open(sys.argv[1], encoding="utf-8"))["name"])' "$file")"
id="$(gh api -H "$version" "repos/{owner}/{repo}/actions/policies" --jq ".policies[] | select(.name == \"$name\") | .id")"
if [ -n "$id" ]; then
  gh api --silent -H "$version" -X PUT "repos/{owner}/{repo}/actions/policies/$id" --input "$file"
else
  gh api --silent -H "$version" -X POST "repos/{owner}/{repo}/actions/policies" --input "$file"
fi
echo "Actions 정책 ${name}을 적용했습니다."
