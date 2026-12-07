---
name: jira-ticket
description: Jira Epic이나 Task를 만들거나 description을 고칠 때(createJiraIssue, editJiraIssue) 지킬 팀 템플릿과 칸별 작성법
---

Epic과 Task의 description은 아래 템플릿을 따릅니다. `scripts/coord/jira_ticket.py` 훅이 칸이 빠지거나 비어 있는 호출을 막습니다. Epic이 아닌 유형(Story, Bug 등)은 Task 템플릿을 씁니다.

- 제목(summary)은 영어로, 본문은 한국어로 씁니다.
- 사이트와 프로젝트는 `AGENTS.md`의 `## Jira`에 적힌 것만 씁니다.
- 칸 제목은 아래 제목 줄 그대로 씁니다. HTML로 보낼 때는 `contentFormat: html`과 `<h2>목표</h2>`처럼 씁니다.
- description을 고칠 때는 모든 칸을 다시 보냅니다. 훅은 칸 제목을 보고 Epic인지 Task인지 판단합니다. `fields.issuetype`은 이슈 유형을 실제로 바꾸므로 템플릿을 알리려고 보내지 않습니다.
- 칸 안을 하위 제목(`###`)으로 나눠도 됩니다. 칸은 같거나 더 높은 단계의 제목에서 끝납니다.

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
- 참고: 관련 티켓, 설계 문서, 링크. 없으면 "없음".
