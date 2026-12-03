#!/usr/bin/env bash
# nightly 점검 세션이 읽을 원본 자료를 모읍니다. 모델을 쓰지 않습니다. 사용법: night_collect.sh <폴더>
set -u
out="$1"
mkdir -p "$out"
since="$(python3 -c 'from datetime import datetime, timedelta, timezone; print((datetime.now(timezone.utc) - timedelta(days=1)).strftime("%Y-%m-%dT%H:%M:%SZ"))')"
gh pr list --state merged --search "merged:>=$since" --limit 50 --json number,title,url,author,mergedAt,files > "$out/merged-prs.json" || echo "[]" > "$out/merged-prs.json"
gh run list --branch main --status failure --created ">=$since" --limit 20 --json databaseId,name,url,createdAt,headSha > "$out/failed-runs.json" || echo "[]" > "$out/failed-runs.json"
gh issue list --label night-check --state open --limit 100 --json number,title,url > "$out/open-night-check.json" || echo "[]" > "$out/open-night-check.json"
gh issue list --label needs-human --state open --limit 100 --json number,title,url > "$out/open-needs-human.json" || echo "[]" > "$out/open-needs-human.json"
for id in $(python3 -c 'import json, sys; print(" ".join(str(x["databaseId"]) for x in json.load(open(sys.argv[1]))))' "$out/failed-runs.json"); do
  gh run view "$id" --log-failed > "$out/failed-run-$id.log" 2>/dev/null || true
done
