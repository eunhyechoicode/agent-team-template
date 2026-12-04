# KAN-12-Jira를 티켓의 유일한 기준으로

## 목표
모든 티켓은 Jira(`JIRA_PROJECT_KEY`) 한 곳에만 둡니다. 코디네이터는 Jira 티켓을 읽고 쓰며, GitHub 이슈는 쓰지 않습니다.

## 정한 것
- Jira가 티켓의 기준입니다. 티켓의 내용, 상태, 담당자, 댓글은 Jira에 있습니다.
- GitHub 이슈는 쓰지 않습니다. GitHub 이슈 방식은 계속 지원하지 않고, 이전이 끝나면 지웁니다.
- PR은 브랜치 이름이나 PR 제목의 티켓 키(`KAN-12`)로 티켓에 연결합니다. `Closes #번호`와 숫자로 시작하는 브랜치 이름은 쓰지 않습니다.
- GitHub에는 PR만 남습니다. PR에 붙는 라벨과 댓글(`사람 확인`, `review-nudged`, `no-ticket`, `guard-ok` 등)은 이 문서의 범위가 아닙니다.

## 정할 것
아래가 정해지기 전에는 구현하지 않습니다.

1. **티켓 정보를 둘 Jira 필드.** 지금은 GitHub 이슈 본문의 `<!-- coord:{json} -->`(`coordlib.py:20`, `meta()` `:112`)와 라벨에 있습니다. 읽는 값은 `paths`(예상 파일), `depends_on`, `parent`, `owner`, `repo`, 위험 등급(`L0`~`L3` 라벨), 경로(`route:*` 라벨)입니다.
2. **상태를 바꾸는 주체.** 코디네이터는 상태 8개(`status:lead-approval`, `blocked`, `ready`, `in-progress`, `in-review`, `rejected`, `question`, `handoff`)를 씁니다. KAN 보드의 상태는 To Do, In Progress, In Review, Done 4개입니다. KAN-9는 브랜치, PR, 병합으로 상태를 바꾸는 Jira 자동화를 다룹니다. 코디네이터가 직접 바꿀지, Jira 자동화에 맡길지 정합니다.
3. **CI가 Jira를 부를 계정과 토큰.** README는 사람마다 자기 계정으로 Atlassian MCP에 로그인하고 토큰을 파일에 두지 않는다고 정합니다. CI용 계정, 토큰을 둘 environment, 권한 범위를 정합니다.
4. **사람 명령의 통로.** `/approve`, `/assign`, `/reject`, `/resume`, `QUESTION:`, `HANDOFF:`는 지금 GitHub 이슈 댓글로 `issue_comment` 이벤트를 받아 바로 처리합니다(`events.py:44`, `coordinator-events.yml:7`). Jira 댓글은 GitHub Actions를 직접 깨우지 못합니다. Jira 자동화가 GitHub로 신호를 보낼지, 예약 실행이 Jira를 주기적으로 읽을지 정합니다. 2026-12-04 기준 이 저장소에서 예약 실행(`schedule`)이 한 번도 돌지 않았으므로, 주기적으로 읽는 방식은 이 문제가 풀린 뒤에 고를 수 있습니다.
5. **티켓이 아닌 이슈.** nightly 점검 기록 이슈(`night.py:64`), nightly 점검 티켓(`night.py:72`), 계획을 세울 상위 이슈(`needs-plan`, `.github/ISSUE_TEMPLATE/parent.md`), 이슈 댓글의 `@claude`(`team-call.yml:6`)를 각각 Jira로 옮길지, 다른 곳으로 옮길지, 없앨지 정합니다.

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
