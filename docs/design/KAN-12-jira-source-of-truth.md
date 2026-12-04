# KAN-12-Jira를 티켓의 유일한 기준으로

## 목표
모든 티켓은 Jira(`JIRA_PROJECT_KEY`) 한 곳에만 둡니다. 코디네이터는 Jira 티켓을 읽고 쓰며, GitHub 이슈는 쓰지 않습니다.

## 정한 것
- Jira가 티켓의 기준입니다. 티켓의 내용, 상태, 담당자, 댓글은 Jira에 있습니다.
- GitHub 이슈는 쓰지 않습니다. GitHub 이슈 방식은 계속 지원하지 않고, 이전이 끝나면 지웁니다.
- PR은 브랜치 이름이나 PR 제목의 티켓 키(`KAN-12`)로 티켓에 연결합니다. `Closes #번호`와 숫자로 시작하는 브랜치 이름은 쓰지 않습니다.
- GitHub에는 PR만 남습니다. PR에 붙는 라벨(`사람 확인`, `guard-ok`, `no-ticket`, `review-again` 등)은 GitHub에 그대로 둡니다.
- CI는 Jira를 전용 서비스 계정으로 부릅니다. 토큰은 main 전용 GitHub environment의 시크릿에 둡니다.

### 티켓 상태
티켓은 Jira 상태를 하나만 가집니다. 상태는 이름이 아니라 ID로 식별하고, 대응표는 `.coord/config.ini`에 둡니다. 이름은 바뀔 수 있고 `In Progress`처럼 사이트 공용 상태는 프로젝트마다 ID가 다르기 때문입니다.

| 상태 | KAN ID | 들어가는 계기 | 옮기는 주체 |
|---|---|---|---|
| `To Do` | `10000` | 사람이 티켓 초안을 골라 올림 | 사람 |
| `In Progress` | `3` | 담당자가 맡고 티켓 키가 든 브랜치가 생김 | Jira 자동화(KAN-9) |
| `In Review` | `10001` | PR이 열림 | Jira 자동화(KAN-9) |
| `Done` | `10002` | PR이 병합됨 | Jira 자동화(KAN-9) |
| `Question` | 새로 만듦 | `QUESTION:` 댓글. 담당자를 답할 사람으로 바꿈 | 정할 것 2 |

KAN 상태 ID는 2026-12-04에 `listJiraStatuses`(프로젝트 KAN)로 읽은 값입니다.

GitHub 이슈의 `status:*` 라벨 8개는 상태로 옮기지 않습니다. 이 라벨들은 단계, 담당자 유무, 선행 관계를 한 칸에 섞어 담았습니다. Jira에서는 각각 상태, 담당자, `is blocked by` 링크에 둡니다. `blocked`는 끝나지 않은 선행 링크에서 계산하고, `lead-approval`과 `rejected`는 담당자가 비어 있는 `To Do`입니다.

### 사람 확인
- 병합 여부의 기준은 PR의 `사람 확인` 라벨입니다. triage와 병합 스크립트는 지금처럼 PR 라벨을 봅니다.
- triage는 PR 라벨을 붙이거나 뗄 때 그 PR에 연결된 Jira 티켓에 `human-review` 라벨을 같이 붙이거나 뗍니다. triage는 `labeled`, `unlabeled` 이벤트에도 돌므로(`triage.yml:9`) 이때 맞춥니다.
- 티켓에 PR이 여러 개면, 하나라도 `사람 확인`이면 `human-review`를 붙입니다.
- 티켓은 `In Review` 상태에 그대로 있습니다. "사람 확인이 4건이면 새 작업을 시작하지 않는다"는 JQL `labels = human-review`의 개수로 셉니다.
- 두 HTML 문서는 보드에 "사람 확인" 열을 두라고 합니다. 이 결정으로 열 대신 Jira 라벨을 씁니다. 두 문서의 열 목록을 고칩니다.

## 정할 것
아래가 정해지기 전에는 구현하지 않습니다.

1. **티켓 정보를 둘 Jira 필드.** 담당자는 assignee, 상위 티켓은 parent, 선행 티켓은 `is blocked by` 링크로 둡니다. 위험 등급은 커스텀 필드(L0~L3 선택형)로 만듭니다. 남은 것은 아래입니다.
	- 고칠 저장소를 커스텀 필드로 둘지, Jira 기본 필드인 Components로 둘지
	- 예상 파일(`paths`)을 어디서 읽을지. 지금 코드는 PR 검사(`events.py:121`), 겹침 경고(`events.py:162`), `CHANGE:` 알림 대상(`events.py:191`), 계획 충돌 검사(`collect.py`, `apply_plan.py`, `new_ticket.py`)에 씁니다. 문서의 "티켓에 적는 다섯 가지"에는 예상 파일이 없습니다.
2. **Question 상태의 규칙.**
	- 돌아갈 상태와 원래 담당자를 `QUESTION:` 댓글에 적는 형식
	- Question 상태인 티켓은 KAN-9 자동화가 옮기지 않는다는 조건
	- Question으로 옮기고 담당자를 바꾸는 일을 사람이 할지, CI 서비스 계정이 할지
	- 사람 확인은 라벨로 정했으므로, 질문도 같은 방식(상태 유지 + 라벨)으로 맞출지
3. **인계와 거절.** `HANDOFF:`와 `/reject`를 담당자가 비어 있는 `To Do`로 둘지 정합니다.
4. **PR이 병합 없이 닫힐 때.** 지금 코드는 티켓을 착수 가능으로 되돌립니다(`events.py:224`). 문서에는 규칙이 없습니다.
5. **티켓을 만드는 주체.** 문서는 "에이전트가 초안을 내고 사람이 고른다", "에이전트는 Jira를 읽고 댓글만 쓴다"고 정합니다. 사람이 시키면 에이전트가 Jira에 티켓을 바로 만들어도 되는지 정합니다.
6. **티켓이 아닌 이슈.** nightly 점검 기록 이슈(`night.py:64`), nightly 점검 티켓(`night.py:72`), 계획을 세울 상위 이슈(`needs-plan`, `.github/ISSUE_TEMPLATE/parent.md`), `integration-check`, `needs-human`, 이슈 댓글의 `@claude`(`team-call.yml:6`)를 각각 Jira로 옮길지, 다른 곳으로 옮길지, 없앨지 정합니다.

## 바뀌는 계약
GitHub 이슈에 기대는 동작은 20개입니다. 코드 위치는 `main` 5ed561c 기준입니다.

| 동작 | 진입점 | 이슈에서 읽고 쓰는 것 | 실행 계기 |
|---|---|---|---|
| 계획 입력 모으기 | `collect.py:12` | 상위 이슈, 열린 티켓의 상태와 메타 | `needs-plan` 라벨, `plan_local.sh` |
| 계획 적용, 티켓 생성 | `apply_plan.py:171` | 이슈 생성, 하위 이슈, 선행 관계, 라벨, 담당자 | 계획 워크플로 |
| 계획 실패, 거절 | `apply_plan.py:200` | 상위 이슈 라벨과 댓글 | 계획 워크플로 |
| 사람이 티켓 만들기 | `new_ticket.py:28` | 이슈 생성, 메타, 라벨, 담당자 | 로컬 |
| 댓글 명령 | `events.py:44` | 담당자, `status:*`, `was-rejected`, 답 댓글 | `issue_comment` |
| 티켓 닫힘, 선행 해제 | `events.py:18` | `depends_on`, `parent`, `blocked`→`ready`, `integration-check` | `issues: closed` |
| PR 이벤트로 상태 바꾸기 | `events.py:215` | `status:*`, `stalled`, 댓글 | `pull_request_target` |
| 병합 후 `CHANGE:` 알림, 티켓 닫기 | `events.py:178` | 진행 중 티켓에 댓글, 티켓 닫기 | `pull_request_target: closed` |
| PR 검사의 예상 파일 | `events.py:236` | `paths` | `pr-gate` |
| 작업 시작 | `pickup.py:46` | 메타, 담당자, 진행 중 수, 상태, 댓글 | 로컬 |
| 세션 시작 시 내 티켓 | `notice.py:72` | 담당자, 상태 | SessionStart 훅 |
| 자동 리뷰 깊이 | `review.py:25` | 위험 등급 라벨 | `team-review` |
| 정지 감시 | `watch.py:26` | `status:in-progress`, `stalled`, 댓글 | 예약 감시 |
| 일일 요약 | `watch.py:59` | `needs-human`, `status:*` 대기 라벨 | 예약 일일 요약 |
| 주간 지표 | `watch.py:96` | `route:auto`, `was-rejected`, 닫힌 티켓 | 예약 주간 지표 |
| nightly 기록 이슈 | `night.py:64` | 이슈 생성, 담당자, 댓글 | `team-night` |
| nightly 점검 티켓 | `night.py:72` | 이슈 생성, 라벨, 메타 | `team-night`(`[night] mode = issue`) |
| nightly 입력 모으기 | `night_collect.sh:9` | `night-check`, `needs-human` 목록 | `team-night` |
| `@claude` 호출 | `team-call.yml:6` | 댓글 | `issue_comment` |
| 라벨 만들기 | `bootstrap.sh:25` | 라벨 목록 | 로컬 |

사람과 에이전트에게 GitHub 이슈를 쓰라고 안내하는 곳도 바뀝니다. 대상은 `AGENTS.md`(`gh issue view`, 교신 댓글, `pickup.py <번호>`), `README.md`의 티켓 절, `.github/ISSUE_TEMPLATE/parent.md`, `.coord/config.ini`의 `/approve` 안내입니다.

## 불변식
- 코디네이터가 만든 티켓은 Jira에만 있습니다. 이전이 끝나면 코드에 GitHub 이슈 API 호출(`issues?`, `POST issues`)이 PR 외 용도로 남지 않습니다.
- PR은 티켓 키로 정확히 하나의 Jira 티켓에 연결됩니다.
- Jira 토큰은 코드, 로그, 커밋, PR 댓글에 나오지 않습니다.

테스트 이름은 "정할 것"이 정해진 뒤 적습니다.

## 무엇으로 맞다고 판단하나
- 가짜 Jira 서버로 위 표의 동작을 하나씩 확인합니다. 지금 가짜 GitHub 테스트(`tests/scripts/fake_github.py`, `FlowTest`, `TeamServerTest`, `AssignAndReposTest`)가 덮는 범위를 그대로 옮깁니다.
- `KAN-` 키가 있는 실제 PR에서 `pr-gate`가 통과합니다.
- 테스트가 없는 동작은 이전 전에 테스트를 먼저 만듭니다. 대상은 `night_collect.sh`, 계획 실패 워크플로 단계, 세션 시작 시 내 티켓 목록입니다.

## 나누는 법
GitHub 이슈 지원을 지우는 것은 호환되지 않는 변경이므로 PR 세 개로 나눕니다(`AGENTS.md` Git 절).

1. 추가. Jira 클라이언트와 가짜 Jira 서버, 티켓 키로 PR 연결.
2. 이전. 표의 동작을 Jira로 옮기고, 안내 문서를 고칩니다.
3. 제거. GitHub 이슈 코드, 라벨 만들기, 이슈 템플릿, `issues`와 `issue_comment` 트리거를 지웁니다. `docs/AI-협업-개발-한눈에.html`에서 "키트의 티켓 자동화는 GitHub 이슈를 티켓으로 씁니다"라는 한계 문장을 지우고, `docs/AI-협업-개발-노선도.html`의 키트 절(티켓을 GitHub 이슈로 두는 구성, `Closes #번호`, 부모 이슈)을 Jira 기준으로 고칩니다.

1번의 티켓 키 연결은 "정할 것"과 무관하므로 먼저 할 수 있습니다. 나머지는 "정할 것" 1~5가 정해진 뒤 시작합니다.

## 되돌리는 법
3번(제거)을 병합하기 전까지는 GitHub 이슈 코드가 남아 있으므로 PR을 되돌리면 됩니다. 3번 이후에는 되돌리는 PR로 이슈 코드를 복원합니다. Jira에 만든 티켓은 GitHub로 옮기지 않습니다.

## 기존 코드에서 가져온 것
없음.
