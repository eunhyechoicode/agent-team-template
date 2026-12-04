# KAN-12-Jira를 티켓의 유일한 기준으로

## 정한 것
- 모든 티켓은 Jira 한 곳에만 둡니다. Jira가 티켓의 기준입니다.
- GitHub 이슈는 쓰지 않습니다.
- 티켓은 Jira 상태를 하나만 가집니다.
- `사람 확인`은 GitHub PR 라벨입니다. Jira에서는 PR에 연결된 티켓에 `human-review` 라벨로 표현합니다. 티켓의 상태는 `In Review` 그대로입니다.
- 질문은 Jira에 `Question` 상태를 따로 만들어 둡니다. 질문한 사람은 담당자를 답할 사람으로 바꿉니다. 답이 나오면 원래 담당자가 담당자를 자기로 되돌리고 상태를 원래대로 옮깁니다.
- 담당자는 assignee, 상위 티켓은 parent, 선행 티켓은 `is blocked by` 링크로 둡니다. 위험 등급은 커스텀 필드로 만듭니다.
- CI는 Jira를 전용 서비스 계정으로 부릅니다.

## 티켓 흐름

```mermaid
flowchart TD
	start([사람이 티켓 초안을 골라 올림]) --> todo
	todo["To Do (10000)"] -->|담당자가 맡고 브랜치가 생김| prog
	prog["In Progress (3)"] -->|PR이 열림| review
	review["In Review (10001)"] -->|PR이 병합됨| done
	done["Done (10002)"]
	review -.->|PR에 사람 확인 라벨| hr[/"human-review 라벨"/]
	hr -.-> review
	todo -->|QUESTION:| q
	prog -->|QUESTION:| q
	review -->|QUESTION:| q
	q["Question (새로 만듦)"] -->|답이 나오면 원래 상태로| todo
	q -->|답이 나오면 원래 상태로| prog
	q -->|답이 나오면 원래 상태로| review
```

괄호 안의 숫자는 KAN 프로젝트의 상태 ID입니다(2026-12-04 조회).
