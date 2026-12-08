#!/usr/bin/env bash
# 라벨, 병합 설정, main 브랜치 보호 규칙을 만듭니다. 저장소 관리자 권한이 필요합니다.
# 기본은 명령만 출력합니다. 실제로 적용하려면 --apply를 붙입니다.
# --no-rules는 브랜치 보호 규칙과 auto-merge를 건너뜁니다. 규칙을 쓸 수 없는 저장소(무료 요금제의 비공개 저장소)에서 쓰고, 병합은 merge.py로만 합니다.
set -euo pipefail
cd "$(git rev-parse --show-toplevel)"
apply=0
rules=1
for arg in "$@"; do
  case "$arg" in
    --apply) apply=1 ;;
    --no-rules) rules=0 ;;
    *) echo "모르는 옵션입니다: $arg (--apply, --no-rules)" >&2; exit 2 ;;
  esac
done
# 템플릿의 placeholder가 남아 있으면 멈춥니다. 팀 저장소에서 실제 값으로 바꿔 커밋한 뒤 다시 돌립니다.
if left="$(git grep -nE 'YOUR_GITHUB_LOGIN' -- .coord/config.ini .github/CODEOWNERS)"; then
  echo "아직 채우지 않은 placeholder가 있습니다. README의 \"템플릿으로 시작할 때\"를 보고 바꿔 커밋해 주세요:" >&2
  echo "$left" >&2
  exit 1
fi
# Jira 사이트와 프로젝트는 저장소 변수에만 둡니다. 비어 있으면 Jira 훅과 pr-gate가 티켓을 확인할 수 없으므로 멈춥니다.
if ! variables="$(gh variable list --json name,value --jq '.[] | select((.value | gsub("\\s"; "")) != "") | .name')"; then
  echo "저장소 변수를 읽지 못했습니다. gh auth status로 로그인과 권한을 확인해 주세요." >&2
  exit 1
fi
for name in JIRA_SITE_URL JIRA_PROJECT_KEY; do
  if ! grep -qx "$name" <<<"$variables"; then
    echo "저장소 변수 ${name}이 비어 있습니다. .env.variables.example을 보고 gh variable set으로 등록해 주세요." >&2
    exit 1
  fi
done
run() {
  if [ "$apply" = 1 ]; then "$@"; else printf '%q ' "$@"; printf '\n'; fi
}
for spec in \
  needs-plan:5319e7 planned:c5def5 needs-human:b60205 integration-check:0e8a16 \
  status:lead-approval:d93f0b status:blocked:bfd4f2 status:ready:0e8a16 status:in-progress:1d76db \
  status:in-review:5319e7 status:rejected:b60205 status:question:fbca04 status:handoff:fbca04 \
  route:auto:c2e0c6 route:lead:f9d0c4 route:human:c5def5 L0:ededed L1:d4c5f9 L2:bfdadc L3:e99695 \
  stalled:fbca04 review-nudged:fbca04 was-rejected:ededed no-ticket:ededed \
  review-again:1d76db render-test:1d76db night-log:ededed night-check:d93f0b guard-ok:0e8a16; do
  run gh label create "${spec%:*}" --color "${spec##*:}" --force
done
if [ "$rules" = 1 ]; then
  run gh api --silent -X PATCH "repos/{owner}/{repo}" -F allow_auto_merge=true -F delete_branch_on_merge=true -F allow_squash_merge=true
else
  run gh api --silent -X PATCH "repos/{owner}/{repo}" -F delete_branch_on_merge=true -F allow_squash_merge=true
fi
# 켜 두면 작성자가 코드 오너인 PR을 Actions 봇의 승인만으로 병합할 수 있었습니다. 조직 정책으로 잠겨 있으면 실패할 수 있습니다.
run gh api --silent -X PUT "repos/{owner}/{repo}/actions/permissions/workflow" -f default_workflow_permissions=read -F can_approve_pull_request_reviews=false || echo "Actions의 PR 승인 권한을 끄지 못했습니다. 설정 화면에서 꺼져 있는지 확인해 주세요." >&2
# 회사 키, 관리 토큰(admin), 배포 키는 기본 브랜치에서 도는 잡만 읽게 합니다. 브랜치의 워크플로는 잡이 거부됩니다.
main="$(gh api "repos/{owner}/{repo}" --jq .default_branch)"
for name in team-key admin staging production release; do
  run gh api --silent -X PUT "repos/{owner}/{repo}/environments/$name" --input .coord/environment.json
  run gh api --silent -X POST "repos/{owner}/{repo}/environments/$name/deployment-branch-policies" -f name="$main" -f type=branch
done
# 공개 저장소는 Actions 정책이 없으면 GitHub가 pull_request_target 워크플로를 막습니다(2026-12-02부터).
# 처음 한 번은 여기서 만들고, 그 뒤에는 정책 파일이 main에 병합될 때 actions-policy 워크플로가 적용합니다.
run scripts/coord/apply_policy.sh || echo "Actions 정책을 만들지 못했습니다. 공개 저장소라면 Settings → Actions → Policies에서 .coord/actions-policy.json의 이벤트를 허용해 주세요." >&2
if [ "$rules" = 0 ]; then
  echo "브랜치 보호 규칙 없이 설치했습니다. GitHub가 병합을 막지 않으므로 병합은 scripts/coord/merge.py로만 합니다."
  exit 0
fi
if ! run gh api --silent -X POST "repos/{owner}/{repo}/rulesets" --input .coord/ruleset.json; then
  echo "브랜치 보호 규칙을 만들지 못했습니다. 비공개 저장소는 GitHub Pro 또는 Team 이상이 필요합니다." >&2
  echo "규칙 없이 쓰려면 --no-rules를 붙여 다시 돌리고, 병합은 scripts/coord/merge.py로만 합니다. 이때는 사람 승인과 테스트 통과를 GitHub가 강제하지 않습니다." >&2
  exit 1
fi
# 워크플로 파일은 관리자만 고칩니다. 브랜치의 워크플로가 테스트 환경 컨트롤러로 잡을 보내지 못하게 합니다.
run gh api --silent -X POST "repos/{owner}/{repo}/rulesets" --input .coord/ruleset-workflows.json || echo "워크플로 보호 규칙을 만들지 못했습니다. 컨트롤러 러너를 켜기 전에 확인해 주세요." >&2
if [ "$apply" = 1 ] && [ "$(gh api "repos/{owner}/{repo}" --jq .allow_auto_merge)" != "true" ]; then
  echo "auto-merge가 켜지지 않았습니다. 저장소 설정을 확인해 주세요." >&2
fi
