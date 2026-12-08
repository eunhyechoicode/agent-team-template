---
name: jira-ticket
description: Jira Epic이나 Task를 만들거나 description을 고치기로 했을 때, 조사를 시작하기 전에 읽습니다. 티켓 쓰기 전 조사와 팀 템플릿, 칸별 작성법(createJiraIssue, editJiraIssue)
---

Epic과 Task의 description은 아래 템플릿을 따릅니다. `scripts/coord/jira_ticket.py` 훅이 칸이 빠지거나 비어 있는 호출을 막습니다. Epic이 아닌 유형(Story, Bug 등)은 Task 템플릿을 씁니다.

- 제목(summary)은 영어로, 본문은 한국어로 씁니다.
- 사이트(`cloudId`)와 프로젝트(`projectKey`)는 저장소 변수 `JIRA_SITE_URL`, `JIRA_PROJECT_KEY`의 값만 씁니다. `gh variable get`으로 읽고, `cloudId`에는 사이트 호스트 이름(예: `your-team.atlassian.net`)을 넣습니다. 다르면 훅이 막습니다.
- 칸 제목은 아래 제목 줄 그대로 씁니다. HTML로 보낼 때는 `contentFormat: html`과 `<h2>목표</h2>`처럼 씁니다.
- description을 고칠 때는 모든 칸을 다시 보냅니다. 훅은 칸 제목을 보고 Epic인지 Task인지 판단합니다. `fields.issuetype`은 이슈 유형을 실제로 바꾸므로 템플릿을 알리려고 보내지 않습니다.
- 칸 안을 하위 제목(`###`)으로 나눠도 됩니다. 칸은 같거나 더 높은 단계의 제목에서 끝납니다.
- Epic과 Task 모두 아래 "변경 종류 라벨" 하나를 `labels`에 넣습니다.

## 변경 종류 라벨

`labels`에 `type:<값>` 라벨을 정확히 하나 넣습니다. 훅은 `createJiraIssue`는 항상, `editJiraIssue`는 `labels`를 보낼 때만 검사합니다. `editJiraIssue`의 `labels`는 목록 전체를 바꾸므로 기존 라벨도 함께 보냅니다. 값 목록은 `scripts/coord/coordlib.py`의 `ChangeType`이 정합니다. 여러 종류가 섞이면 이 목록에서 앞의 것을 고릅니다.

- `type:feat`: 사용자가 쓸 수 있는 기능이나 검사가 새로 생깁니다.
- `type:fix`: 기대와 다르게 동작하던 것을 고칩니다.
- `type:refactor`: 동작은 그대로 두고 코드 구조만 바꿉니다.
- `type:docs`: 문서만 바꿉니다.
- `type:test`: 테스트만 더하거나 고칩니다.
- `type:chore`: 빌드, 설정, 의존성처럼 제품 동작과 상관없는 일입니다.

PR의 `type:` 라벨은 커밋 제목의 접두어(`feat: 제목`)를 보고 `events.py`가 붙입니다. 그러니 커밋 접두어를 티켓 라벨과 맞춰 씁니다.

## 티켓 쓰기 전 조사

티켓을 만들기 전에 아래 세 가지를 마칩니다. Epic은 3번만 합니다.

1. 바꿀 파일을 읽거나 실행하는 곳(훅, 스크립트, 테스트, 문서)을 모두 찾습니다. 경로와 파일 이름 둘 다로 `git grep`하고 해당 줄을 읽습니다.
2. 핵심 동작을 임시 환경(scratchpad의 임시 저장소 등)에서 한 번 실제로 실행합니다. 사용자 설정이나 외부 서비스에 쓰는 동작처럼 격리할 수 없으면 실행하지 않고 그 이유를 적습니다.
3. "참고" 칸에 확인한 것과 확인하지 못한 것을 `파일:줄`이나 실행한 명령과 함께 적습니다. 확인하지 못한 가정에 따라 예상 파일이나 방법이 달라질 수 있으면, 티켓을 만들지 않고 먼저 확인하거나 사용자에게 묻습니다.

## Epic

```markdown
## 목표

## 인수 기준

## 하지 않을 일

## 참고
```

## Task

```markdown
## 목표

## 인수 기준

## 하지 않을 일

## 위험 등급

## 고칠 저장소

## 예상 파일

## 참고
```

## 칸마다 쓸 것

- 목표: 끝나면 무엇이 달라지는지 한두 문장.
- 인수 기준: 참·거짓으로 판정할 수 있는 항목의 목록.
- 하지 않을 일: 범위에서 뺀 일과 근거. 근거 없는 제외를 지어 넣지 않습니다. 없으면 "없음".
- 위험 등급: L0~L3 중 하나와 이유 한 줄. 정의는 `.coord/plan_prompt.md`의 "결합 수준"을 따릅니다(L0 한 모듈 안, L1 하위 호환 추가, L2 핵심 구조나 여러 모듈의 가정 변경, L3 인증·보안·저장 형식·마이그레이션·불변식·호환 깨짐). L2 이상은 구현 전에 `docs/design/` 설계 문서가 필요합니다.
- 고칠 저장소: GitHub `owner/repo`.
- 예상 파일: 고칠 파일의 저장소 기준 경로. 계약 파일(`.coord/config.ini`의 `[contract]`, `lab/contracts/`)과 `[hot_modules]` 묶음은 여기에 적어야 고칠 수 있습니다.
- 참고: 확인한 것과 확인하지 못한 것(위 "티켓 쓰기 전 조사"), 관련 티켓, 설계 문서, 링크.
