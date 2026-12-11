# 코디네이터와 테스트 환경 키트

3명이 각자 구독으로 복잡한 제품을 AI와 개발할 때 쓰는 파일럿 키트입니다. 사용자의 코딩 에이전트가 MCP로 웹 서비스를 움직이는 제품에 맞췄습니다. 구현은 각자 PC에서, 확인은 우리 장비의 VM에서, 결정은 사람이 합니다. 팀원용 안내서는 [AI 협업 개발 노선도](docs/AI-협업-개발-노선도.html)에 있습니다.

| 층 | 파일 | 맡는 일 |
|---|---|---|
| 모델 없는 코디네이터 | `events.py`, `watch.py`, `new_ticket.py`, `apply_plan.py` | 티켓 생성, 상태 전이, 의존 해제, 변경 통지, 겹침 경고, PR 검사, 정지 감시, 아침 알림, 주간 지표(끝난 티켓, 되돌리기, 사람의 첫 리뷰까지 걸린 시간, 코멘트 없는 승인) |
| triage | `triage.py`, `verdict.py`, `triage.yml`, `.coord/ruleset-triage.json` | 필수 확인 규칙과 검증 에이전트의 판정으로 PR을 자동으로 병합할 것과 사람이 볼 것으로 분류. PR의 마지막 커밋에 `triage` 상태를 남김. 모델을 쓰지 않고 GitHub 이슈도 읽지 않음 |
| 규칙 없이 병합하기 | `merge.py`, `.coord/merge_prompt.md` | GitHub의 브랜치 보호 규칙이 없는 저장소에서, 병합하기 전에 PR의 상태, 사람이 꼭 보는 변경인지, 자동 테스트, 두 검증 에이전트의 판정을 확인하고 모두 통과할 때만 병합. 의심되면 멈추고 PR에 이유를 남김 |
| 코드 오너와 계약 | `.github/CODEOWNERS`, `lab/features.toml`, `promises.py`, `premerge.py` | 모든 파일의 코드 오너, 계약 먼저 바꾸기, 계약 모순 검사, 기능 목록의 누락 보고, 임시 병합 테스트, 당번 |
| 읽기 전용 플래너 | `.coord/plan_prompt.md`, `collect.py`, `plan_local.sh` | `assign_by = ai`일 때 부모 이슈를 티켓 JSON으로 분해. GitHub에 직접 쓰지 않음 |
| 각자 실행 | `pickup.py`, `notice.py`, `.claude/settings.json`, `.claude/skills/steward/SKILL.md` | 자기 티켓 작업 시작, 변경 통지 수신, `/ship`이 PR을 지켜볼 때 지킬 규칙. 개인 구독으로 실행 |
| 가상 사용자 테스트 환경 | `lab.yml`, `scripts/lab/`, `lab/` | 실제 에이전트가 MCP로 웹 서비스를 움직이고 VM 밖에서 화면, 데이터, 파이프라인으로 판정 |
| 회사 키로 도는 Claude | `team-review.yml`, `team-call.yml`, `team-night.yml`, `review.py`, `night.py` | PR 리뷰, 호출하면 조사, 전체 점검. GitHub-hosted 러너에서 main 전용 environment의 키로 실행 |
| 팀 서버와 렌더링 장비 | `ci.yml`, `after-merge.yml`, `team-night.yml`, `team-render.yml`, `scripts/verify/` | 무거운 빌드와 테스트, 렌더링 비교. 키 없이 실행 |
| 출시 | `release.yml`, `deploy-prod.yml` | 웹 서비스, 로컬 서버 배포판, Skill과 플러그인 |
| 개발 환경과 기록(예시) | `examples/dev-env/` | 팀 공통 플러그인과 MCP, 개발자 PC의 관리형 설정(managed settings), Collector 설정 |
| 강제 | `.coord/ruleset.json`, `.coord/ruleset-workflows.json`, CI | 사람 승인, 병합 상태 CI, 자동 리뷰 완료, 스레드 해결 없이는 병합 불가. 워크플로 파일은 관리자만 수정 |

## 전제 조건

- **GitHub Pro 또는 Team 이상.** 비공개 저장소에서 브랜치 보호 규칙과 auto-merge를 쓰려면 필요합니다. 무료 계정에서는 규칙 생성이 403으로 거부되고 auto-merge가 켜지지 않는 것을 확인했습니다. 규칙이 없으면 사람 승인과 CI가 강제되지 않으므로 이 키트의 핵심이 빠집니다. 규칙을 쓸 수 없으면 병합을 `merge.py`로만 합니다(아래 "규칙 없이 병합하기"). 이때는 GitHub가 막아 주지 않고 팀이 스스로 지킵니다.
- **Actions 시간.** 이벤트 잡은 수 초면 끝나지만 잡마다 최소 1분이 과금될 수 있습니다. 티켓 하나에 약 10~15분, 하루 10티켓이면 월 2,200~3,300분으로 추정합니다(CI 제외). Pro와 Team의 포함액은 $18로 Linux 기준 약 3,000분이고 초과분은 분당 $0.006이라([문서](https://docs.github.com/en/billing/concepts/product-billing/github-actions)), 넘어도 큰 금액은 아닙니다.
- 개발자 PC에 `git` 2.38 이상, `python3` 3.9 이상, `gh`, 코딩 에이전트. 리뷰와 수정 반영을 `/ship`에 맡기려면 Claude Code 2.1.330 이상과 `gh` 2.63 이상이 필요합니다. 터미널의 Claude Code에는 `/login`으로 따로 로그인해 둡니다.
- **Actions의 PR 승인 권한은 꺼 둡니다.** 켜 두면 작성자가 코드 오너인 PR이 봇 승인만으로 병합 가능해졌습니다. `bootstrap.sh`가 끕니다.
- **병합은 사람이 합니다.** `GITHUB_TOKEN`으로 병합하면 병합은 되지만 `Closes #번호` 티켓이 닫히지 않고 코디네이터도 깨어나지 않았습니다. 앱 토큰을 쓰는 병합 큐는 테스트하지 않았습니다.
- **공개 저장소라면 이메일을 확인합니다.** GitHub가 만드는 병합 커밋에는 계정 기본 이메일이 들어갑니다. 봇이 squash 병합해도 PR 작성자의 이메일이 들어갔습니다. 계정 설정의 "Keep my email addresses private"를 켜면 noreply 주소를 씁니다.

## 설치

**템플릿으로 시작할 때.** GitHub에서 "Use this template"으로 팀 저장소를 **비공개(private)**로 만들고 아래 placeholder를 실제 값으로 바꿔 커밋합니다. 이 값들은 비밀이 아니라 팀 저장소에 커밋해 두면 로컬과 CI가 같은 값을 읽습니다. 그 다음 2단계부터 진행합니다.

| placeholder | 파일 | 넣을 값 |
|---|---|---|
| `YOUR_GITHUB_LOGIN` | `.coord/config.ini`, `.github/CODEOWNERS` | 팀원의 GitHub 로그인. `members`, `approvers`는 쉼표로 여러 명 |

토큰과 로그인은 어떤 파일에도 넣지 않습니다. Jira는 각자 Atlassian MCP에 자기 계정으로, GitHub는 `gh auth login`으로 로그인합니다. CI의 키는 GitHub 시크릿으로만 넣습니다(아래 "GitHub 시크릿과 변수"). Jira 사이트와 프로젝트는 파일이 아니라 저장소 변수 `JIRA_SITE_URL`, `JIRA_PROJECT_KEY`에만 넣습니다(`.env.variables.example`). placeholder가 남아 있거나 이 두 변수가 비어 있으면 `bootstrap.sh`가 멈춥니다.

**1. 파일을 저장소 루트에 복사합니다.** 같은 이름의 파일을 덮어쓰므로 `.claude/settings.json`, `.gitattributes`, `.github/pull_request_template.md`가 이미 있으면 내용을 합쳐 넣습니다.

```bash
cp -R coordinator-kit/template/. /path/to/repo/
```

```bash
cp coordinator-kit/examples/CODEOWNERS /path/to/repo/.github/CODEOWNERS
```

```bash
cp coordinator-kit/examples/ci.yml coordinator-kit/examples/after-merge.yml coordinator-kit/examples/deploy-prod.yml coordinator-kit/examples/release.yml /path/to/repo/.github/workflows/
```

**2. 내용을 채웁니다.**
- `.coord/config.ini`: 팀 로그인, 핫 모듈, 필수 확인 규칙, 계약 경로(`[contract]`, `[promises]`), 당번
- `.github/CODEOWNERS`: 모든 경로에 코드 오너를 적습니다. 영역마다 정, 부 두 사람이고 사람 계정만 넣습니다
- `.github/workflows/ci.yml`: 실제 테스트 명령. 잡 이름을 바꾸면 `.coord/ruleset.json`과 `.coord/ruleset-triage.json`의 `ci`도 바꿉니다. 필수 체크는 출처가 GitHub Actions(`integration_id` 15368)인 것만 인정합니다. CI를 다른 서비스로 돌리면 `ci`의 번호를 그 서비스의 App 번호로 바꿉니다
- `.github/workflows/after-merge.yml`, `deploy-prod.yml`, `release.yml`: 전체 테스트, 스테이징 배포, 운영 배포, 출시 명령
- `AGENTS.coord.md`: 내용을 `AGENTS.md`에 옮기고 지웁니다. Claude Code를 쓰면 `CLAUDE.md`에 `@AGENTS.md`를 넣습니다

**3. PR로 병합합니다.** 워크플로는 기본 브랜치에 있어야 실행됩니다.

**4. Jira 저장소 변수를 넣고 라벨, environment(키를 두는 곳), Actions 정책, 브랜치 보호 규칙, 워크플로 보호 규칙을 만듭니다.** 먼저 티켓을 만들 Jira 사이트와 프로젝트를 저장소 변수에 넣습니다. 비어 있으면 `bootstrap.sh`가 멈추고, Jira 티켓 훅이 이슈 생성을 막습니다. environment가 필요 없는 값이라 아래 "GitHub 시크릿과 변수"보다 먼저 넣습니다.

```bash
gh variable set JIRA_SITE_URL --body 'https://your-team.atlassian.net'
```

```bash
gh variable set JIRA_PROJECT_KEY --body 'PRJ'
```

그 다음 `bootstrap.sh`를 돌립니다. 저장소 관리자 권한이 필요합니다. Actions 정책은 `.coord/actions-policy.json`에 적힌 이벤트로만 워크플로가 돌게 합니다. 공개 저장소는 이 정책이 없으면 GitHub가 `pull_request_target`을 막아 리뷰와 분류 워크플로가 돌지 않습니다. 워크플로에 새 이벤트를 쓰면 이 파일에도 넣습니다. 처음 한 번은 `bootstrap.sh`가 만들고, 그 뒤에는 이 파일이 main에 병합될 때 `actions-policy` 워크플로가 `admin` environment의 `COORD_ADMIN_TOKEN`으로 적용합니다. 먼저 인자 없이 돌려 명령을 확인합니다.

```bash
scripts/coord/bootstrap.sh
```

```bash
scripts/coord/bootstrap.sh --apply
```

브랜치 보호 규칙을 쓸 수 없는 저장소(무료 요금제의 비공개 저장소)에서는 `--no-rules`를 붙입니다. 브랜치 보호 규칙과 auto-merge를 건너뛰고 라벨, 병합 설정, environment, Actions 정책만 만듭니다. 이때 병합은 `merge.py`로만 합니다(아래 "규칙 없이 병합하기").

```bash
scripts/coord/bootstrap.sh --apply --no-rules
```

**5. 1단계에서는 자동 플래너를 꺼 둡니다.** 켜 두면 API 키 없이 `needs-plan`에 반응해 실패합니다.

```bash
gh workflow disable coordinator-plan
```

**6. Slack 알림을 쓰려면 `COORD_SLACK_WEBHOOK`을 넣습니다.** 없으면 이슈 댓글로만 알립니다. 웹훅은 아래 "Slack 웹훅 만들기"대로 만들고, 넣는 법은 바로 아래에 있습니다.

## GitHub 시크릿과 변수

워크플로가 읽는 시크릿과 변수는 저장소 루트의 `.env.secrets.example`과 `.env.variables.example`에 모두 있습니다. 줄마다 꼭 필요한지, 비었을 때 어떻게 되는지, 어느 단계에서 쓰는지, 값을 어디서 얻는지 적었습니다. 값은 로컬 `.env`가 아니라 GitHub 설정에 들어갑니다. 설치 4번에서 `team-key` environment를 만든 뒤 진행합니다. Jira 변수 두 개는 설치 4번에서 이미 넣었습니다.

**1. 복사해서 지금 단계에 필요한 줄만 채웁니다.** 채운 파일은 git에 올라가지 않습니다. 값은 항상 `KEY='값'`처럼 작은따옴표로 감쌉니다. 따옴표가 없거나 큰따옴표면 `gh`가 `$VAR`를 내 셸 환경의 값으로 바꾸고, 따옴표가 없으면 ` #` 뒤를 주석으로 버립니다.

```bash
cp .env.secrets.example .env.secrets && cp .env.variables.example .env.variables
```

**2. 값이 있는 줄만 등록합니다.** 빈 줄은 건너뛰어 빈 시크릿이나 변수를 만들지 않습니다. 회사 키는 `team-key` environment에, 정책을 고치는 관리 토큰(`COORD_ADMIN_TOKEN`)은 `admin` environment에, 나머지는 저장소에 넣습니다. bash나 zsh에서 실행합니다. 한 명령의 이름을 하나도 채우지 않았으면 `no secrets found in file`(변수는 `no variables found in file`)로 끝납니다. 정상이니 그 명령은 건너뜁니다.

```bash
gh secret set --env team-key -f <(grep -E '^(COORD_API_KEY|OPENAI_API_KEY|LAB_CLAUDE_OAUTH_TOKEN)=' .env.secrets | grep -vE "^[A-Za-z_][A-Za-z0-9_]*=[[:space:]]*(\"\"|'')?[[:space:]]*$")
```

```bash
gh secret set --env admin -f <(grep -E '^COORD_ADMIN_TOKEN=' .env.secrets | grep -vE "^[A-Za-z_][A-Za-z0-9_]*=[[:space:]]*(\"\"|'')?[[:space:]]*$")
```

```bash
gh secret set -f <(grep -E '^COORD_SLACK_WEBHOOK=' .env.secrets | grep -vE "^[A-Za-z_][A-Za-z0-9_]*=[[:space:]]*(\"\"|'')?[[:space:]]*$")
```

```bash
gh variable set -f <(grep -E '^[A-Za-z_][A-Za-z0-9_]*=' .env.variables | grep -vE "^[A-Za-z_][A-Za-z0-9_]*=[[:space:]]*(\"\"|'')?[[:space:]]*$")
```

`COORD_APP_KEY`는 여러 줄인 PEM 파일이라 따로 넣습니다.

```bash
gh secret set COORD_APP_KEY < 앱-개인키.pem
```

복사, 채우기, 등록은 사람이 자기 터미널에서 합니다. 에이전트에게 맡기지 않습니다. `.claude/settings.json`의 Read, Edit, Bash deny 규칙이 Claude Code가 채운 `.env.secrets`, `.env.variables`를 읽고 쓰는 흔한 방법(`cat`, `grep`, `cp` 등)을 막습니다. `.example` 파일은 막지 않습니다. glob(`cat .env.sec*`), 스크립트 같은 간접적인 방법은 막지 못하므로 deny 규칙은 보안 경계로 믿지 않습니다. 실제 보호는 등록 뒤 파일을 지우는 것입니다.

**3. 등록이 끝나면 채운 파일을 지웁니다.** 값은 이제 GitHub에 있습니다.

```bash
rm .env.secrets .env.variables
```

다음 단계에서는 다시 복사해 새로 필요한 줄만 채우고 같은 명령을 돌립니다. 빈 줄은 건너뛰므로 이미 넣은 값은 그대로입니다.

### Slack 웹훅 만들기

`COORD_SLACK_WEBHOOK`은 Slack Incoming Webhook 주소입니다. 코디네이터가 일일 요약, 정지 의심, 리뷰 대기, 병합 중단 알림을 이 주소로 보냅니다. GitHub의 Slack 앱이나 Jira Cloud for Slack과는 별개입니다.

1. api.slack.com/apps에서 **Create New App → From a manifest**를 고르고 워크스페이스를 정한 뒤 아래를 붙여 넣습니다.
2. 앱이 만들어지면 **Incoming Webhooks → Add New Webhook**에서 알림 받을 채널을 고르고 허용합니다. 워크스페이스에 따라 관리자 승인이 필요합니다.
3. 나온 `https://hooks.slack.com/services/...` 주소를 `.env.secrets`의 `COORD_SLACK_WEBHOOK`에 작은따옴표로 넣고 위 순서대로 등록합니다. 이 주소만 있으면 누구나 그 채널에 글을 올릴 수 있으니 다른 곳에 남기지 않습니다.

```yaml
display_information:
  name: Coordinator
  description: 일일 요약과 사람이 볼 알림을 올립니다. AI가 아니라 정해진 규칙대로만 움직입니다.
  background_color: "#2c2d30"
features:
  bot_user:
    display_name: Coordinator
    always_online: false
oauth_config:
  scopes:
    bot:
      - incoming-webhook
settings:
  org_deploy_enabled: false
  socket_mode_enabled: false
  token_rotation_enabled: false
```

## 장비 세우기

서버가 없어도 키트는 동작합니다. 변수가 없으면 GitHub-hosted 러너를 쓰고, `COORD_API_KEY`가 없으면 리뷰와 전체 점검을 건너뜁니다.

| 장비 | 러너 라벨 | 맡는 일 | 키 |
|---|---|---|---|
| CI VM(서버 안의 VM) | `team-server` | PR 빌드와 테스트, mock 모델 테스트, 전체 테스트, nightly 테스트 | 없음 |
| 컨트롤러(서버 본체) | `team-lab` | 가상 사용자 VM 띄우기와 판정, 게이트웨이 | 진짜 API 키. nightly 테스트와 출시 때만 |
| 가상 사용자 VM | 없음 | 에이전트, Skill, 웹 서비스, 브라우저. 끝나면 지움 | 실행마다 새 토큰 |
| Mac, Windows GPU | `render-mac`, `render-windows` | 실제 GPU 렌더링 비교, 사용자 VM의 호스트 | 없음 |
| GitHub-hosted 러너 | GitHub 제공 | 코디네이터, 자동 리뷰, `@claude`, 배포 | main 전용 environment |

**1. 회사 API 키를 main 전용 environment에 넣습니다.** Console에 전용 워크스페이스를 만들고 월 지출 한도를 겁니다. 저장소 시크릿(repository secret)에 넣지 않습니다. 저장소 시크릿은 브랜치의 워크플로에서도 읽히지만, `bootstrap.sh`가 만드는 `team-key`, `staging`, `production`, `release`는 main에서 도는 잡만 읽습니다. `.env.secrets`의 `COORD_API_KEY`와 `OPENAI_API_KEY`를 채워 위 "GitHub 시크릿과 변수"대로 등록합니다.

배포 키와 서명 키는 `staging`, `production`, `release`에 둡니다.

**2. CI VM을 세웁니다.** 서버에 Linux VM을 만들어 Docker, Python 3.11 이상, git을 넣고 그 안에 러너를 등록합니다. PR 코드가 돌기 때문에 키와 시크릿, 개인 로그인을 두지 않고 사내망과 분리합니다. 캐시를 위해 지우지 않고, 주기적으로 이미지에서 다시 만듭니다.

```bash
./config.sh --url https://github.com/<조직>/<저장소> --token <등록 토큰> --labels team-server
```

`.env.variables`의 `COORD_SERVER_RUNNER`를 채워 등록합니다.

`ci.yml`의 `container:`를 켜면 작업마다 환경이 깨끗해집니다. 컨테이너 안에서도 VM의 Docker를 다룰 수 있으므로 보안 경계는 VM입니다.

**3. 컨트롤러를 세웁니다.** 먼저 워크플로 보호 규칙이 켜졌는지 확인합니다. 이 규칙이 없으면 브랜치의 워크플로가 컨트롤러로 일을 보낼 수 있습니다. 서버 본체에 러너를 등록하고 QEMU 또는 VM 도구, Python 3.11 이상을 둡니다. 컨트롤러에서는 PR 코드를 실행하지 않습니다.

```bash
./config.sh --url https://github.com/<조직>/<저장소> --token <등록 토큰> --labels team-lab
```

`.env.variables`의 `COORD_LAB_RUNNER`를 채워 등록합니다.

**4. 가상 사용자 VM을 적습니다.** `lab/machines.toml`에 씁니다. 컨트롤러는 main의 이 파일만 읽습니다. Linux는 `scripts/lab/qemu_vm.sh`가 깨끗한 이미지 위에 오버레이 디스크(변경분만 담는 파일)로 띄우고 지웁니다. 평소 테스트는 Linux로 충분합니다. 이미지에 Node.js, Python, git, 브라우저를 미리 넣어 두면 테스트가 빨라집니다.

Mac과 Windows VM은 단계 3에서 배포판 설치처럼 그 OS에서만 나는 문제를 볼 때 씁니다. Windows는 Hyper-V 체크포인트, Mac은 Tart를 씁니다. Mac 호스트에 Tart를 설치합니다. Homebrew 7에서는 설치가 실패해 배포 파일을 씁니다.

```bash
mkdir -p ~/.local/bin ~/.local/share/tart-app && curl -fsSL https://github.com/cirruslabs/tart/releases/latest/download/tart.tar.gz | tar -xz -C ~/.local/share/tart-app && ln -sf ~/.local/share/tart-app/tart.app/Contents/MacOS/tart ~/.local/bin/tart
```

컨트롤러에서 이미지를 한 번 만듭니다. 25GB를 받고 디스크 30GB를 씁니다.

```bash
ssh mac-host bash -s prepare "\"$(cat ~/.ssh/lab_vm.pub)\"" < scripts/lab/tart_vm.sh
```

VM 하나가 메모리 8GB와 CPU 4개를 쓰고, Mac 한 대에 2개까지 실행됩니다. 개발에 쓰는 Mac에서는 돌리지 않습니다. 테스트가 강제로 끊기면 VM이 남아 자리를 막습니다. 호스트에서 `tart list`로 보고 `tart delete`로 지웁니다.

**5. 렌더링 장비를 등록합니다.** Mac과 Windows GPU PC에 같은 방식으로 `render-mac`, `render-windows` 라벨의 러너를 둡니다. Windows에는 Git Bash와 Python이 필요합니다. 호스트의 VM 도구와 다른 OS 사용자로 돌리고 키를 두지 않습니다. 한 OS만 지원하는 동안은 그 장비만 적습니다.

`.env.variables`의 `COORD_RENDER_RUNNERS`를 채워 등록합니다.

`scripts/verify/render.sh.example`을 `render.sh`로 바꿔 렌더링 명령을 적습니다. 기준 이미지는 `tests/render/baseline/<장비 이름>/`에 둡니다. 처음에는 기준 이미지가 없어 비교가 실패하고, 결과 이미지가 실행 기록에 남습니다. 내려받아 사람이 확인한 뒤 PR로 올립니다.

```bash
gh run download <실행 번호> --name night-render-mac --dir render-result
```

```bash
python3 scripts/verify/compare_images.py tests/render/baseline/mac render-result/render-mac/out --update
```

**6. nightly 테스트를 적습니다.** 키가 필요 없는 무거운 테스트는 `scripts/verify/night.sh.example`을 `night.sh`로 바꿔 적습니다. 전체 점검은 2주 동안 `[night] mode = observe`로 기록만 합니다. 기록이 쓸 만하면 `mode = issue`로 바꿉니다.

**7. 서버가 멈추면** 서버에서 도는 테스트가 기다리고 24시간이 넘으면 실패합니다. `ci`가 필수 체크이므로 그동안 병합할 수 없습니다. 오래 걸리면 변수를 지웁니다. 다음 push부터 GitHub-hosted 러너에서 실행됩니다. 코디네이터와 자동 리뷰는 원래 GitHub-hosted 러너에서 돌아 영향이 없습니다.

```bash
gh variable delete COORD_SERVER_RUNNER
```

## 가상 사용자 테스트 환경

실제 에이전트(Codex, Claude Code, opencode)에게 사용자처럼 말을 걸고, 웹 서비스가 MCP 명령대로 움직였는지 장비 밖에서 판정합니다. 시범 제품으로 먼저 돌려 봅니다. Docker, Python 3.11 이상이 필요합니다.

```bash
cp -R coordinator-kit/examples/lab-demo/lab .
```

```bash
python3 scripts/lab/lab.py run title-and-pipeline --agent codex --machine docker --model scripted
```

| 모델 | 뜻 | 키 |
|---|---|---|
| `scripted` | mock 모델. 시나리오의 `[script]` 순서대로 실제 에이전트가 도구를 호출합니다 | 없음 |
| `gateway` | 실제 모델. VM 밖 `gateway.py`가 진짜 키로 바꿔 넘깁니다 | VM에는 실행 토큰만 |
| `subscription` | 구독 로그인. 전용 테스트 좌석으로 main 코드만 돌립니다 | Claude는 `LAB_CLAUDE_OAUTH_TOKEN`, Codex는 컨트롤러의 `auth.json` 경로(`LAB_CODEX_AUTH`) |

**실제 제품으로 바꿉니다.**
- `lab/lab.toml`: 웹 서비스 시작 명령(`start`), 확인 주소(`health`), 화면(`page`), MCP 경로(`mcp`), Skill 폴더(`skills`), MCP 계약(`contract`), 에이전트 버전과 모델
- `lab/machines.toml`: 장비와 일정(`[suite.pr]`, `[suite.night]`, `[suite.release]`), 기록 서버(`[trace]`)
- `lab/scenarios/*.toml`: 가상 사용자의 말(`say`), 미리 정해 둔 응답(`[script]`), 판정(`[expect]`), 에이전트별 설치 명령(`[setup]`)
- `LAB_BASE_URL`을 주면 웹 서비스를 띄우지 않고 그 주소(스테이징)를 대상으로 실행됩니다

새 에이전트는 `scripts/lab/guest.py`의 `agent_command`와 `agent_env`에 추가합니다. 실패하면 `lab-out/` 아래에 화면 캡처, MCP 호출 기록, 에이전트 출력, 서버 로그가 남고, nightly 테스트의 실패는 nightly 점검이 티켓으로 만듭니다.

게이트웨이는 토큰 상한(저장소 변수 `LAB_GATEWAY_MAX_TOKENS`, 기본 5천만, 캐시 포함)을 넘으면 다음 요청부터 막습니다. 요청마다 토큰, 세션 ID, 추적 ID를 `gateway.jsonl`에 남기고, 테스트 산출물에 함께 올립니다.

## 코드 오너와 계약

여럿이 동시에 고치면 공통 모듈에서 충돌하고, 기능끼리 모순되고, 아무도 맡지 않은 곳이 생깁니다. 코드에는 코드 오너를, 제품 동작에는 계약을 둬서 막습니다.

| 할 일 | 파일 | 지키는 장치 |
|---|---|---|
| 모든 파일에 코드 오너를 둡니다. 영역마다 정, 부 두 사람입니다 | `.github/CODEOWNERS` | 코드 오너가 없는 파일은 PR 검사가 잡습니다. `*`처럼 모든 파일에 거는 줄은 코드 오너로 보지 않습니다 |
| 여럿이 쓰는 것은 계약 파일로 둡니다 | `[contract]` 경로, `lab/contracts/` | 티켓의 예상 파일에 없으면 PR 검사가 잡습니다. 바뀌면 진행 중인 티켓에 알립니다 |
| 계약은 작은 티켓으로 먼저 바꿉니다 | 플래너, `new_ticket.py` | 같은 파일이나 묶음을 건드리는 티켓은 앞 티켓이 끝날 때까지 기다립니다 |
| 제품이 할 일을 기능 목록에 적습니다 | `lab/features.toml`, `lab/scenarios/` | 계약을 바꾸는 PR에 AI가 모순과 겹침을 댓글로 답니다. 시나리오가 없는 기능은 매일 밤 누락으로 보고합니다 |
| 열린 PR을 매일 밤 임시로 병합해 테스트합니다(임시 병합 테스트) | `scripts/verify/premerge.sh` | 따로는 통과하는데 병합하면 깨지는 조합을 그 PR들에 알립니다 |
| 당번이 nightly 리포트를 처리합니다 | `[night] duty` | 기록 이슈를 이번 주 당번에게 배정합니다 |

**1. CODEOWNERS를 채웁니다.** `examples/CODEOWNERS`를 실제 폴더로 고칩니다. 빠진 파일이 있는지 봅니다.

```bash
python3 scripts/coord/promises.py gaps
```

**2. 기능 목록을 씁니다.** `examples/lab-demo/lab/features.toml`을 참고해 `lab/features.toml`에 기능과 공통 관심사(설치와 업그레이드, MCP 인증, 오류 안내, 오프라인, GPU 없는 장비, Windows 차이)를 줄마다 적고 오너와 시나리오를 연결합니다. 모든 기능이 지킬 규칙과 결정은 `[[rule]]`에 씁니다.

**3. 새 기능은 계약부터 올립니다.** 계약 티켓에서 기능 목록 줄, 시나리오, MCP 도구를 먼저 병합합니다. 구현 전이면 시나리오에 `pending = true`, `lab/contracts/`의 도구에 `"pending": true`를 적습니다. 테스트 환경은 대기 중인 것을 건너뛰고, 구현 PR이 `pending`을 지웁니다. 구현 티켓의 예상 파일에도 그 계약 파일을 적습니다. 빠지면 PR 검사가 막습니다.

**4. 임시 병합 테스트 명령을 적습니다.** `scripts/verify/premerge.sh.example`을 `premerge.sh`로 바꿔 빠른 빌드와 테스트를 적습니다. 없으면 텍스트 충돌만 봅니다. 실패하면 어느 PR을 추가할 때 깨지는지 반씩 좁혀 다시 돌리므로 PR 테스트보다 빠른 것만 넣습니다.

**5. 동시 작업을 늘리는 단계에서 PR 검사의 차단을 켭니다.** 뼈대 만들기 단계에서는 경고만 받습니다.

```ini
[guard]
block = true
```

티켓 밖의 계약 파일을 꼭 고쳐야 하면 승인자가 확인하고 PR에 `guard-ok` 라벨을 붙입니다. 작성자 자신이 붙인 라벨로는 풀리지 않습니다.

**6. 충돌이 계속되는 영역만 전담으로 바꿉니다.** `[exclusive] paths`에 적으면 CODEOWNERS의 코드 오너가 연 PR만 그 경로를 고칩니다.

**7. 병합할 수 없는 파일은 잠급니다.** 3D 장면처럼 병합할 수 없는 형식은 `.gitattributes`의 `lockable` 줄 주석을 풀고, 고치기 전에 잠급니다.

```bash
git lfs lock scenes/main.blend
```

## triage: 이중 검증과 사람 확인

PR마다 사람이 승인하는 대신, 두 검증 에이전트의 판정과 필수 확인 규칙으로 사람이 볼 PR만 고릅니다. 티켓을 Jira에 두어도 이 부분은 그대로 씁니다.

**1. 파일을 기본 브랜치에 둡니다.** `scripts/coord/triage.py`, `scripts/coord/verdict.py`, `.github/workflows/triage.yml`입니다. `.coord/config.ini`의 `[triage]`, `[floor]`, `[contract]`에서 경로를 우리 저장소에 맞춥니다.

**2. 검증 에이전트가 판정을 남깁니다.** 판정은 그때의 마지막 커밋에만 유효합니다. 커밋이 추가되면 다시 받습니다.

```bash
python3 scripts/coord/verdict.py 12 --by claude --verdict pass
python3 scripts/coord/verdict.py 12 --by codex --verdict fix --reason "빈 장바구니에서 0으로 나눕니다. tests/cart.spec.ts로 재현"
python3 scripts/coord/verdict.py 12 --by claude --verdict human --reason "인수 기준 2번을 확인할 테스트가 없습니다"
```

리뷰를 직접 올리는 봇은 `[triage] bots`에 `이름:로그인`으로 적습니다. 마지막 커밋에 올린 리뷰 가운데 하나라도 인라인 코멘트가 있으면 고칠 것 있음, 하나도 없으면 통과로 판정합니다.

**3. 처음 2주는 라벨만 붙입니다.** `block = false`이면 `triage` 상태는 늘 통과이고, 사람 확인 라벨과 이유 댓글만 답니다. 아래 명령으로 triage가 사람의 판단과 맞았는지 봅니다.

```bash
python3 scripts/coord/triage.py --report --days 14
```

**4. 판단이 맞으면 차단을 켭니다.** `block = true`로 바꾸고 `.coord/ruleset-triage.json`으로 규칙을 겁니다. 필요한 승인 수는 0이고, `ci`와 `triage`를 필수 체크로 걸며 둘 다 출처를 GitHub Actions로 지정합니다. 출처가 없는 필수 체크는 작성자의 토큰으로 올린 통과 상태로도 통과됩니다.

| `triage` 상태 | 뜻 |
|---|---|
| success | 검증이 모두 통과했고 사람 확인 라벨이 없습니다. 또는 작성자가 아닌 팀원이 마지막 커밋을 승인했습니다 |
| pending | 검증 판정이나 사람의 승인을 기다립니다. 초안도 여기입니다 |
| failure | 검증이 고칠 것을 찾았습니다 |

| 사람 확인이 붙는 경우 | 근거 |
|---|---|
| `[floor]`, `[contract]`, `[promises]`의 경로, `[triage] paths`(에이전트 지침, CODEOWNERS, 워크플로, 이 설정), 의존성 목록과 락파일 | 경로 |
| 기존 테스트에서 줄이 빠짐, 건너뛰는 표시(`.skip`, `.only`, `@pytest.mark.skip` 등)가 늘어남, 기준 이미지를 바꿈 | PR의 파일 목록과 diff |
| 바뀐 줄이 `max_lines`(400)를 넘음. 문서는 줄 수에 넣지 않음 | 줄 수 |
| 검증이 `human`으로 판정함, 고칠 것이 나온 커밋이 `max_rounds`(2)를 넘음 | 판정 표식 |
| 사람이 라벨을 직접 붙임, 팀원이 변경을 요청함(Request changes) | 라벨과 리뷰, 누가 붙이고 되돌렸는지는 이벤트 기록 |
| 리뷰 봇의 댓글을 작성자나 다른 봇이 지움 | 댓글 삭제 기록 |

- 스크립트가 붙인 라벨은 이유가 없어지면 스크립트가 뗍니다. 사람이 붙인 라벨은 떼지 않습니다.
- 라벨을 떼는 것만으로는 통과하지 않습니다. 이유가 남아 있으면 다시 붙습니다.
- 사람의 요청은 요청한 사람이 라벨을 떼거나 작성자가 아닌 팀원이 떼어야 풀립니다. 작성자나 봇이 떼면 요청이 남고 라벨이 다시 붙습니다.
- 변경을 요청한 팀원이 있으면 다른 사람의 승인으로 통과하지 않습니다. 그 사람이 다시 승인하거나 작성자가 아닌 팀원이 그 리뷰를 dismiss해야 합니다. 작성자나 봇이 dismiss한 리뷰는 여전히 유효한 것으로 봅니다.
- 리뷰 봇이 고칠 것을 남긴 커밋에는 `triage/이름` 실패 상태가 남습니다. 인라인 코멘트를 지우거나 같은 커밋을 다시 리뷰시켜도 통과가 되지 않고, 새 커밋에서 다시 판정받습니다. 이 상태는 기록이라 필수 체크로 걸지 않습니다.
- 리뷰 봇의 댓글을 작성자나 다른 봇이 지우면 그 PR에 사람 확인이 붙고, 새 커밋을 올려도 남습니다. triage가 보기 전에 지워도 GitHub에 누가 누구의 댓글을 지웠는지가 남기 때문입니다. 봇이 스스로 지운 것과 작성자가 아닌 팀원이 지운 것은 제외합니다. 삭제 기록이 100건을 넘어 다 읽지 못하면 사람 확인을 붙이고, 조회가 실패하면 상태를 올리지 않고 멈춥니다.
- 리뷰 봇이 워크플로의 기본 토큰(`github-actions[bot]`)으로 돌면, 그 리뷰는 triage를 다시 돌리지 않고, 같은 토큰을 쓰는 다른 워크플로가 지운 댓글도 GitHub에 기록되지 않습니다. 리뷰 봇은 별도 계정으로 두고 워크플로 보호 규칙을 겁니다.
- **작성자가 그 경로의 코드 오너이면 GitHub의 코드 오너 승인 요구는 걸리지 않습니다**(RESULTS 17절). 그래서 필수 확인 규칙을 막는 것은 `triage` 체크이고, CODEOWNERS는 코드 오너가 아닌 사람이 연 PR을 한 번 더 막는 보조입니다.
- **워크플로 보호 규칙(`.coord/ruleset-workflows.json`)을 함께 겁니다.** 출처 지정은 사람 계정이 올린 상태를 막지만, PR이 추가한 워크플로가 올린 상태는 막지 못합니다. 워크플로 파일은 관리자만 push할 수 있게 둡니다.
- 검증 판정은 댓글 표식이라 담당자 계정으로 올라옵니다. 구현한 에이전트가 판정을 지어내는 것을 막지 못합니다. 독립된 신원이 필요하면 리뷰 봇(`bots`)을 씁니다.

## 규칙 없이 병합하기

GitHub의 브랜치 보호 규칙을 쓸 수 없는 저장소에서 씁니다. 무료 계정의 비공개 저장소가 그렇습니다. 병합을 `merge.py`가 맡습니다. 병합하기 전에 아래를 차례로 보고, 하나라도 걸리면 병합하지 않습니다.

```bash
python3 scripts/coord/merge.py 12
```

```bash
python3 scripts/coord/merge.py 12 --dry-run
```

`--dry-run`은 읽기만 합니다. 판정을 요청하지 않고, 기록을 남기지 않고, 병합하지 않습니다.

| 차례 | 보는 것 | 걸리면 |
|---|---|---|
| 1 | PR이 열려 있고, 초안이 아니고, 충돌이 없고, 기준 브랜치보다 뒤처지지 않았는가 | 멈춤 |
| 2 | 사람이 꼭 보는 변경인가. `triage.py`와 같은 규칙입니다(목록에 있는 경로, 줄어든 테스트, 큰 변경, 사람의 요청) | 판정을 요청하지 않고 멈춤. PR에 이유를 남김 |
| 3 | `[merge] checks`에 적은 자동 테스트가 통과했는가 | 멈춤 |
| 4 | 두 검증 에이전트의 판정. 이 커밋에 판정이 없는 쪽에는 `[merge] ask_이름`의 명령으로 그 자리에서 판정을 요청하고, 받은 판정을 PR에 남깁니다 | 하나라도 고칠 것이 있다거나 사람이 봐야 한다고 하면 멈춤 |
| 5 | 판정을 요청하는 사이에 새 커밋이 올라오지 않았는가 | 멈춤 |

- 작성자가 아닌 팀원이 GitHub 웹 화면에서 그 커밋을 승인했으면 2와 4는 건너뜁니다. 자동 테스트는 그래도 통과해야 합니다.
- `[merge] approval = always`로 두면 2에 걸리지 않은 PR도 작성자가 아닌 팀원의 승인이 있어야 병합합니다. 승인이 없으면 검증 에이전트에게 판정을 요청하지 않고 멈춥니다. 모든 PR을 사람이 확인하는 동안(처음 2주, 또는 PR마다 사람이 승인하는 구성)에 씁니다. 기본값 `flagged`는 2에 걸린 PR에만 승인을 요구합니다.
- `[merge] checks`에는 꼭 통과해야 하는 체크를 모두 적습니다. 예: `ci, pr-gate, team-review`. 스크립트는 그 상태를 누가 올렸는지는 확인하지 않습니다.
- 응답을 해석하지 못했거나, 명령이 실패했거나, 시간이 넘었거나, 변경을 보여 줄 수 없으면 판정을 받지 못한 것으로 보고 멈춥니다. 판정으로 남기지 않습니다.
- 멈추면 PR에 "병합을 멈췄습니다"와 이유를 한 번 남기고, `SLACK_WEBHOOK_URL`이 있으면 Slack에도 알립니다. 라벨은 붙이지 않습니다. 사람의 계정으로 붙인 라벨은 사람의 요청으로 읽히기 때문입니다.
- 설정(`.coord/config.ini`)과 판정 요청 프롬프트(`.coord/merge_prompt.md`)는 돌리는 폴더의 파일이 아니라 PR이 병합될 브랜치의 것을 GitHub에서 읽습니다. PR이 목록이나 판정 요청 명령을 자기에게 유리하게 고쳐도 쓰이지 않습니다.
- 판정을 요청하는 명령은 도구 없이, 읽기 전용으로, 저장소 밖의 빈 폴더에서 실행됩니다. 변경 내용은 표준 입력으로 들어가고, 응답의 마지막 줄이 `VERDICT: pass`, `VERDICT: fix`, `VERDICT: human` 중 하나여야 합니다. 설정에 적은 명령만 돌립니다.
- 팀원의 PC에서 그 사람의 구독 로그인으로 실행됩니다. 서버와 CI에서는 돌리지 않습니다.
- 담당자가 직접 돌리거나 자기 에이전트에게 시킵니다. 에이전트에게 맡길 때는 "이 PR을 병합 스크립트로 병합해"처럼 분명히 시킵니다. 테스트에서도 사람이 시킨 뒤에 에이전트가 돌렸습니다. 사람이 시키지 않았을 때 Claude Code의 auto 모드가 이 실행을 막는지는 확인하지 못했습니다.

**병합은 이 스크립트로만 합니다.** 규칙이 없는 저장소에서는 누가 병합 버튼을 누르거나 main에 바로 push해도 GitHub가 막지 않습니다. 에이전트의 병합 명령(`gh pr merge`)은 에이전트 설정의 금지 규칙으로 막아 둡니다. 이 금지 규칙은 우회될 수 있어 확실한 차단 장치로 믿지 않습니다.

한계입니다.

- 자동 테스트 27개와, 실제 GitHub의 비공개 테스트 저장소에서 PR 세 건으로 한 번 돌린 것이 확인한 전부입니다(RESULTS 21, 22절). `approval = always`와 `--no-rules`는 자동 테스트로만 봤습니다. 목록에 걸린 PR은 판정을 요청하지 않고 멈췄고, 설명과 다르게 동작하는 PR은 두 검증 에이전트가 모두 고칠 것을 찾아 멈췄고, 문제없는 PR은 병합됐습니다. 팀원의 승인으로 통과하는 경로는 계정이 하나라 자동 테스트로만 봤습니다.
- 기존 테스트 파일의 줄을 바꾸면 import 한 줄이어도 "기존 테스트에서 줄이 빠졌습니다"로 사람에게 갑니다. 테스트를 추가할 때는 새 파일이나 새 줄로 추가합니다.
- 병합한 커밋에는 돌린 사람의 계정 이름과 기본 이메일이 들어갑니다. 계정 설정의 "Keep my email addresses private"를 켜 둡니다.
- 검증 에이전트는 바뀐 내용만 봅니다. 저장소의 다른 코드와 실행 결과는 보지 못합니다. 둘이 함께 틀릴 수 있습니다.
- 판정은 댓글 표식이라 담당자 계정으로 올라옵니다. 구현한 쪽이 판정을 지어내는 것을 막지 못합니다.
- 스크립트 자체는 돌리는 폴더의 것입니다. 기준 브랜치에서 읽는 것은 설정과 판정 요청 프롬프트뿐입니다.

## 리뷰와 수정 반영: /ship

Claude Code 2.1.330 이상에서는 PR을 연 뒤의 리뷰와 수정을 `/ship` 명령에 맡길 수 있습니다. 키트의 스크립트가 아니라 Claude Code의 기능이고, 담당자의 좌석 한도에서 차감됩니다. 병합은 하지 않습니다. 병합은 그대로 `merge.py`로 합니다.

처음 한 번 준비합니다.

- 터미널에서 `claude update`로 Claude Code를 2.1.330 이상으로 올립니다.
- 터미널의 Claude Code에서 `/login`으로 구독 계정에 로그인합니다. 데스크톱 앱에 로그인돼 있어도 터미널은 따로 로그인해야 합니다.

PR마다 이렇게 합니다.

1. 구현한 세션이 PR 본문을 양식대로 채우고 Ready로 바꿉니다. `git status`에 커밋하지 않은 파일이 남아 있으면 안 됩니다.
2. 티켓 폴더에서 터미널을 열고 `claude --permission-mode auto`로 새 세션을 띄운 뒤 `/ship <PR 번호>`를 입력합니다. 그 폴더에서 처음 띄우면 폴더 신뢰 확인 창이 뜹니다. Codex 봇의 코멘트도 처리하게 하려면 `+봇이름`을 붙입니다.
3. Claude가 리뷰하고 결과를 PR 댓글 하나로 남긴 뒤 PR을 지켜봅니다. 재현되는 지적 사항, 실패한 체크, 충돌, 리뷰 코멘트를 처리해 커밋을 올립니다. PR 범위 밖의 일과 설계를 묻는 코멘트는 고치지 않고 담당자에게 남깁니다.
4. 체크가 통과하고 코멘트가 정리되면 병합할 준비가 됐다고 알려 줍니다. 담당자가 다른 터미널에서 `python3 scripts/coord/merge.py <PR 번호>`를 돌립니다.
5. 병합한 뒤에는 지켜보던 세션에 `/ship stop`을 입력하고 세션을 끝냅니다.

| 명령 | 하는 일 | 언제 |
|---|---|---|
| `/ship <PR 번호>` | 리뷰하고, 지적 사항과 실패한 체크와 충돌을 고쳐 커밋을 올리며 지켜봅니다 | 새 세션에서 PR을 연 직후. 검증 1입니다 |
| `/steward <PR 번호>` | 리뷰 없이 지켜보기만 합니다 | 지켜보기가 끝난 뒤 이어 갈 때 |
| `/code-review <PR 번호> --comment` | 리뷰만 하고 결과를 PR에 인라인 코멘트로 남깁니다 | 리뷰를 한 번 더 받고 싶을 때 |
| `/ship stop` | 지켜보기를 끝냅니다 | 병합한 뒤, 또는 그만 맡길 때 |

- `/ship`은 구현한 세션이 아니라 새 세션에서 돌립니다. 그 안의 리뷰가 세션의 대화를 이어받기 때문입니다. 구현한 세션에서 돌린 리뷰는 검증으로 인정하지 않습니다.
- `/ship`은 PR이 열려 있어도 커밋하지 않은 파일을 새 파일까지 모두 커밋해 올립니다. 확인 창은 없고 몇 초 동안 Esc로 취소할 수 있을 뿐입니다. 그래서 돌리기 전에 `git status`를 봅니다. 키트의 스크립트는 `__pycache__`를 남기지 않습니다. 팀의 빌드 산출물과 캐시는 `.gitignore`에 넣어 둡니다.
- 저장소의 `.claude/settings.json`에 셸 명령(Bash)에 걸린 PreToolUse나 PermissionRequest 훅이 있으면 `/ship`은 PR을 지켜보지 않고 리뷰만 합니다. 이때는 고친 내용을 작업 폴더에만 두고 커밋, push, 댓글을 하지 않습니다. 키트의 변경 통지 훅은 그래서 `Edit|Write`에만 겁니다. 저장소에 훅을 추가할 때도 이 조건을 지킵니다.
- 지켜보는 동안 Claude는 정해진 `gh`, `git` 명령만 쓸 수 있습니다. 병합, 승인, rebase, 강제 push는 막히고, `gh issue view`도 쓸 수 없어 티켓을 읽지 못합니다. `template/.claude/skills/steward/SKILL.md`는 이 조건에 맞춰 적혀 있습니다. 범위는 PR 본문과 diff로 판단하고, `[변경 통지]`를 받으면 rebase 대신 `origin/main`을 병합합니다. 저장소에 맞게 고칩니다. 조직용 PR Steward도 같은 파일을 읽습니다.
- 지켜보는 터미널에서는 병합을 시키지 않습니다. 사람이 메시지를 입력하면 그 응답 동안에는 차단이 풀립니다. `template/.claude/settings.json`의 `gh pr merge`와 `gh pr review` 금지 규칙은 그대로 둡니다.
- 지켜보기가 남기는 리뷰 요약 댓글과 스레드 답글은 담당자의 GitHub 계정으로 올라갑니다.
- `git push`를 금지 규칙으로 막거나 텔레메트리를 끄면(`DISABLE_TELEMETRY`) 이 명령을 쓸 수 없습니다. 조직이 막으려면 관리형 설정의 `skillOverrides`에서 `ship-local`과 `steward`를 `off`로 둡니다.
- 비공개 테스트 저장소에서 PR 하나로 한 번 돌려 본 것이 확인한 전부입니다(RESULTS 25절, Claude Code 2.1.332). 리뷰는 심어 둔 결함 둘을 모두 찾았고, 지켜보기는 리뷰 코멘트를 처리하고 병합할 준비가 됐다고 알린 뒤 병합하지 않았습니다. 지켜보기가 실패한 체크와 충돌을 직접 고치는 것, Codex 봇의 코멘트 처리, 병합 차단 자체는 확인하지 못했습니다. 문서는 [/ship 문서](https://code.claude.com/docs/en/ship-command)에 있고, 자세한 내용과 조직용 Claude Ship(Code Review, PR Steward, Claude Approvals)은 안내서의 "이중 검증과 사람 확인"에 있습니다.

## 개발 환경과 기록

모두 같은 작은 묶음을 저장소에 고정하고, 기록은 팀 서버의 Langfuse 한 곳에 모읍니다. 예시는 `examples/dev-env/`에 있고, 판정과 근거는 안내서의 "개발 환경", "기록과 개선" 절에 있습니다.

| 파일 | 두는 곳 | 하는 일 |
|---|---|---|
| `settings.json` | 저장소의 `.claude/settings.json`에 합쳐 넣습니다 | 공식 LSP 플러그인과 `skill-creator`를 켭니다. 언어는 프로젝트에 맞게 고칩니다 |
| `mcp.json` | 저장소의 `.mcp.json` | AI가 Jira와 Confluence를 읽어야 할 때만 Atlassian 공식 원격 MCP를 둡니다. 인증은 각자 `/mcp`에서 합니다 |
| `managed-settings.json` | 개발자 PC(macOS `/Library/Application Support/ClaudeCode/`, Linux `/etc/claude-code/`) | 허용한 플러그인 마켓플레이스와 MCP만 쓰게 합니다. `your-org`를 바꾸고, 개인 선택 도구는 `serverCommand`로 정확한 실행 명령을 추가합니다. `autoMode.environment`에 회사 GitHub 조직을 적어 auto 모드가 다른 팀 저장소 push를 막지 않게 합니다. VM과 CI에는 두지 않습니다. 테스트 환경이 쓰는 `--mcp-config`를 막기 때문입니다 |
| `otel-collector.yaml` | 팀 서버 | 추적을 받아 Langfuse로 넘깁니다 |

Langfuse는 공식 Docker Compose로 팀 서버에 올립니다(4코어, 16GB, 100GB 이상). 관리 화면은 사내망에서만 열고, 연동 플러그인에는 사내 주소를 적습니다. 주소가 비면 Langfuse 클라우드로 보냅니다.

테스트 환경의 `lab/machines.toml`에 `[trace]`로 Collector 주소를 적으면 실제 모델 테스트마다 추적이 하나씩 생깁니다. 맨 위 스팬(root span)은 판정입니다(이름은 시나리오, 태그는 에이전트, 모델, `pass`나 `fail`). 그 아래에 장비 안 Claude Code의 모델 요청과 도구 호출이 붙습니다. 합성 데이터라 요청과 도구 내용까지 남깁니다. 게이트웨이 기록에도 같은 추적 ID와 세션 ID가 남습니다. Codex와 opencode는 판정 스팬만 남습니다.

주간 분류와 요약은 당번이 손으로 합니다. 키트에 자동화는 없습니다.

이미 쓰는 하네스(전역 규칙, 저장소별 규칙, 권한 훅, worktree)는 층을 그대로 두고 아래만 바꿉니다. 이유는 안내서의 "개발 환경" 절에 있습니다.
- 회사 공통 규칙의 영어 원본은 `managed-settings.json`과 같은 폴더에 `CLAUDE.md`로 둡니다. 한국어 사본은 사람용 문서로만 둡니다.
- 읽기 전용 명령을 자동 승인하던 PreToolUse 훅은 뺍니다. Claude Code의 내장 판정과 auto 모드가 대신합니다.
- 휴대폰 승인은 공개 ntfy.sh 대신 Remote Control로 합니다. Team은 Owner가 관리 화면에서 켭니다.
- 한 티켓 안의 하위 에이전트 worktree는 `template/.claude/settings.json`의 `worktree.baseRef: "head"`로 티켓 브랜치에서 갈라지고, `template/.worktreeinclude`가 `.env`를 복사합니다. 변경 알림 훅은 데스크톱 앱의 worktree 세션에서도 Claude가 일하는 worktree를 봅니다.

## 저장소가 여러 개일 때

새로 만드는 것은 하나로 시작합니다. 이미 나뉜 저장소는 그대로 두고, 티켓, 시나리오, 장비 설정을 본부 저장소 한 곳에 모읍니다.

1. 모든 저장소의 `.coord/config.ini`에 `[project] home = 조직/본부`, `repos = 조직/web, 조직/skills`를 적습니다.
2. 코드 저장소마다 키트를 복사하고 `bootstrap.sh --apply`를 돌립니다. `examples/lab-code-repo.yml`을 `.github/workflows/lab.yml`로 둡니다.
3. GitHub App을 하나 만들어 저장소들에 설치하고 `COORD_APP_ID` 변수, `COORD_APP_KEY` 시크릿을 넣습니다. 저장소 사이의 쓰기에 씁니다.
4. 러너는 조직에 등록하고 러너 그룹으로 이 저장소들만 쓰게 합니다.
5. `lab/lab.toml`에 `[components.이름] repo = "조직/저장소"`를 적으면 `assemble.py`가 받아 옵니다.

티켓은 `new_ticket.py "제목" --to dev-a --repo 조직/web`으로 만들고, PR 본문에 `Closes 조직/본부#12`를 적습니다. 함께 테스트할 PR은 `함께: 조직/server#45`로 적습니다.

두 저장소를 한 세션에서 고칠 때는 주로 고치는 저장소에서 `CLAUDE_CODE_ADDITIONAL_DIRECTORIES_CLAUDE_MD=1 claude --add-dir ../api`로 엽니다. 이 변수가 없으면 추가한 저장소의 규칙 파일을 읽지 않습니다. 여러 저장소가 같이 쓰는 스킬과 훅은 저장소마다 복사하지 않고 팀 플러그인 저장소 하나에 둡니다.

## 단계에 맞춰 도입하기

복잡한 새 프로젝트에서는 한 번에 다 도입하지 않습니다. 순서와 조건은 [안내서](docs/AI-협업-개발-노선도.html)에 있습니다.

| 단계 | 도입하는 것 | 설정 |
|---|---|---|
| 0. 기존 코드의 지식 옮기기 | 브랜치 보호 규칙, 라벨, 이벤트 잡, 훅, `docs/absorb/ledger.md` | `assign_by = human`. 자동 플래너 끔 |
| 1. 뼈대 만들기 | CI VM, 자동 리뷰, 첫 시나리오, MCP 계약, CI 층, 계약 경로, `docs/design/`, CODEOWNERS, 기능 목록 | `assign_by = human`, `team-key`의 `COORD_API_KEY`, `COORD_SERVER_RUNNER`, `lab/`, `[contract]`, `[hot_modules]`, `.github/CODEOWNERS`, `lab/features.toml`, `[guard] block = false` |
| 2. 동시 작업 늘리기 | AI 배정, PR 검사의 차단, 임시 병합 테스트, 당번, 컨트롤러와 Linux VM의 실제 모델 nightly 테스트, 렌더링 장비, nightly 점검(기록 모드), `@claude` | `assign_by = ai`, `auto_levels = L0, L1`, `approvers`에 전원, `[guard] block = true`, `premerge.sh`, `[night] duty`, `COORD_LAB_RUNNER`, `COORD_RENDER_RUNNERS` |
| 3. 일상 운영 | Mac, Windows VM, 출시 테스트, nightly 점검 티켓, 자동 플래너, 병합 큐, 필요한 곳만 전담 | `mode = issue`, `release.yml`, `gh workflow enable coordinator-plan`, `[exclusive]` |

**작업 배분은 사람 또는 AI 중 하나입니다.** `assign_by = human`이면 사람이 `new_ticket.py`로 티켓을 만들고 담당자를 정하며, 플래너는 돌지 않습니다. `assign_by = ai`이면 플래너가 나누고 L0, L1을 자동 배정하며, 그 밖의 등급과 위험한 경로는 승인자가 `/approve`로 정합니다.

- `pr-gate`와 `team-review`가 필수 체크이므로 `coordinator-events`와 `team-review`는 끄지 않습니다.
- 빌드 캐시 연결처럼 폴더마다 필요한 준비는 `scripts/coord/worktree_setup.sh.example`을 `worktree_setup.sh`로 바꿔 적습니다. `pickup.py`가 새 폴더를 만든 뒤 한 번 실행합니다.

## 쓰는 법

| 누가 | 언제 | 할 일 |
|---|---|---|
| 팀리더 | 일을 나눌 때 (`assign_by = human`) | `python3 scripts/coord/new_ticket.py "제목" --to 로그인 --level L1 --accept 기준 --paths 파일,파일 --depends 12`. 열린 티켓과 같은 파일이나 묶음이면 선행이 자동으로 붙습니다 |
| 팀리더 | 새 기능을 나눌 때 | 계약 티켓(기능 목록 줄, `pending` 시나리오, MCP 도구)을 먼저 만들고, 구현 티켓은 `--depends`로 잇습니다 |
| 팀리더 | 요구가 생기면 (`assign_by = ai`) | 부모 이슈를 쓰고 `scripts/coord/plan_local.sh <번호>`. 계획을 보고 `y` |
| 승인자 | 자동 배정 밖의 티켓 (`assign_by = ai`) | 티켓에 `/approve` 또는 `/approve @로그인`. 승인자는 `[team] approvers`이고 없으면 팀리더만 됩니다 |
| 승인자 | 거절·인계된 티켓 | 티켓에 `/assign @로그인` |
| 개발자 | 저장소를 처음 열 때 | Claude Code의 폴더 신뢰 질문에 수락합니다. 첫 세션의 SessionStart 훅(`scripts/coord/plugins.py`)이 `.claude/settings.json`의 `enabledPlugins`에 있는 플러그인(지금은 pstack, elephant-goldfish, pyright-lsp, skill-creator)을 project 범위로 설치합니다. 마켓을 커밋으로 고정한 플러그인은 설치된 커밋이 다르면 다시 설치하므로, ref를 올린 PR이 병합되면 다음 세션에서 모두 같은 커밋으로 맞춰집니다. pyright-lsp는 `.tool-versions`의 버전으로 pyright 실행 파일을 따로 설치해야 동작합니다. asdf에는 pyright 플러그인이 없어 `asdf install`이 설치하지 않습니다. 같은 훅이 pyright가 없거나 버전이 다르면 설치 명령(`uv tool install pyright==<버전>`, uv의 실행 파일 폴더가 PATH에 없으면 `uv tool update-shell`도)을 안내합니다. uv도 `.tool-versions`에 고정돼 있어 `asdf install`로 먼저 맞춥니다. `/reload-plugins`를 실행하거나 새 세션을 열면 쓸 수 있습니다 |
| 개발자 | 플러그인이 설치되지 않았을 때 | 훅이 실패 메시지에 출력한 명령을 실행합니다. pstack은 `claude plugin marketplace add cursor/plugins#aa9d1dfec8a1e0a24e6cd71fb4f85d8ce66e75cb --scope project && claude plugin install pstack@cursor-plugins --scope project`. elephant-goldfish는 `claude plugin marketplace add vshvedov/elephant-goldfish-plugin#ae00f1d1fcdf41f7e6923c3ecb3b01346469eea8 --scope project && claude plugin install elephant-goldfish@eg-workflow --scope project`. 공식 플러그인은 `claude plugin marketplace add anthropics/claude-plugins-official --scope project && claude plugin install pyright-lsp@claude-plugins-official --scope project`처럼 마켓을 고정 없이 등록합니다. 끄려면 `.claude/settings.local.json`의 `enabledPlugins`에 `false`로 적습니다 |
| 개발자 | poteto-mode가 필요할 때 | 세션에서 `/pstack:poteto-mode`로 켭니다. 자동으로 켜지지 않습니다 |
| 팀리더 | 플러그인을 추가할 때 | `.claude/settings.json`에 두 줄을 넣습니다. `extraKnownMarketplaces`에 `"<마켓>": {"source": {"source": "github", "repo": "<owner/repo>", "ref": "<커밋 SHA>"}}`, `enabledPlugins`에 `"<이름>@<마켓>": true`. 이미 있는 마켓이면 `enabledPlugins` 한 줄입니다. 공식 마켓(`claude-plugins-official`)은 커밋 SHA로 고정할 수 없으므로 `extraKnownMarketplaces`에 넣지 않고 `enabledPlugins` 한 줄만 넣습니다. 모든 팀원 컴퓨터에 외부 코드를 설치하므로 리드가 승인합니다 |
| 개발자 | 작업 시작 | `python3 scripts/coord/pickup.py <번호>` 후 안내대로 `cd`, `claude` |
| 개발자 | 맡을 수 없으면 | 티켓에 `/reject 사유 한 줄` |
| 개발자·에이전트 | 결정이 필요하면 | 티켓에 `QUESTION: 내용`. 답을 받으면 `/resume` |
| 개발자·에이전트 | 한도 소진·인계 | push한 뒤 티켓에 `HANDOFF: 브랜치, 남은 일, 확인한 것` |
| 새 담당자 | 인계받은 티켓 | 팀리더의 `/assign` 뒤 같은 `pickup.py <번호>`. 앞사람의 브랜치와 PR을 이어받고 새 PR을 만들지 않습니다 |
| 개발자 | 구현 완료 | PR을 Ready for review로 바꾸고 `gh pr merge --auto --squash`. 자동 리뷰가 PR 댓글로 옵니다 |
| 개발자 | 자동 리뷰 지적 | 버그, 보안, 데이터 손상은 이번 PR에서 고칩니다. 나머지는 이유를 답하고 스레드를 해결합니다. 다시 받으려면 `review-again` 라벨 |
| 누구나 | 조사나 재현이 필요할 때 | 이슈나 PR의 일반 댓글에 `@claude 이 실패 재현해 줘`. 쓰기 권한이 있는 사람만 됩니다. 인라인 코멘트에서는 호출하지 못합니다 |
| 개발자 | 다른 OS에서 렌더링을 봐야 할 때 | PR에 `render-test` 라벨. 비교 이미지는 Actions 실행 기록에 남습니다 |
| 승인자 | nightly 점검 티켓 | 사실이면 `/approve @로그인`, 아니면 이유를 적고 닫습니다 |
| 당번 | 이번 주 nightly 리포트 | 배정된 "nightly 점검 기록" 이슈와 nightly 점검 티켓을 봅니다. 누락은 그 기능의 오너에게 `/approve`로 넘깁니다 |
| 승인자 | PR 검사가 티켓 밖 계약 파일로 막았을 때 | 꼭 필요한 변경인지 보고, 맞으면 PR에 `guard-ok` 라벨을 붙입니다 |
| 개발자 | PR에 "계약 검사" 댓글 | 모순과 겹침을 계약의 코드 오너와 하나로 정한 뒤 병합합니다 |
| 개발자 | PR에 "임시 병합 테스트" 댓글 | 상대 PR의 작성자와 어느 쪽 계약이 맞는지 정하고, 나중에 병합되는 쪽이 rebase합니다 |
| 누구나 | Slack 알림이 오는지 바로 볼 때 | `gh workflow run coordinator-watch.yml -f mode=digest`. 사람이 볼 것이 없으면 0건 한 줄이 옵니다 |
| 누구나 | 가상 사용자 테스트를 골라 돌릴 때 | `gh workflow run lab -f scenario=이름 -f agent=codex -f machine=linux -f ref=브랜치` |
| 사람 | 운영 배포 | `gh workflow run deploy-prod --ref main` |
| 사람 | 출시 | 태그를 올리고 결과를 본 뒤 `gh workflow run release -f publish=true --ref v1.2.3` |
| 개발자 | "main이 움직였습니다" 알림 | `gh pr update-branch <PR 번호>` |
| 팀리더 | `integration-check` 라벨 | 통합 검증 후 부모 이슈를 닫음 |
| 누구나 | `type:feat` 같은 `type:` 라벨 | 변경 종류입니다(feat, fix, refactor, docs, test, chore). Jira 티켓에는 만들 때 하나를 넣고, 빠지면 `jira_ticket.py` 훅이 막습니다. PR에는 PR을 열거나(draft 포함) 커밋을 올릴 때 커밋 제목의 접두어를 보고 `events.py`가 하나를 붙입니다. 종류가 섞이면 이 순서에서 앞의 것입니다. 접두어가 이 값이 아닌 커밋이 있으면 `pr-gate`가 막습니다. 값은 `scripts/coord/coordlib.py`의 `ChangeType`이 정합니다 |
| 개발자 | 병합 후 | `git worktree remove ../저장소-<번호>` |

**자동으로 일어나는 일.** 선행 티켓이 끝나면 다음 티켓이 작업 시작 가능으로 바뀝니다. 계약 경로가 병합되면 진행 중인 모든 티켓에 `CHANGE:` 댓글이 달립니다. 계약을 바꾸는 PR에는 AI 계약 검사 댓글이 PR마다 한 번 달립니다. 매일 밤 열린 PR을 임시로 병합해 테스트하고, 기능 목록의 누락과 코드 오너가 없는 파일을 이번 주 당번에게 배정한 기록 이슈에 남깁니다. 세션을 열면 내 티켓과 변경 통지가 에이전트에게 전달됩니다. 진행 중 티켓이 60분 멈추거나 사람 리뷰가 24시간 밀리면 알립니다. 평일 아침에 사람이 볼 것을 Slack으로 한 번 모아 보내고, 볼 것이 없으면 0건이라고 보냅니다. 그래서 Slack에 아무것도 없으면 예약 실행이 돌지 않았거나 Slack 전송이 실패한 것입니다. `coordinator-watch` 실행 기록에 요약이 찍혀 있으면 실행은 돈 것이니 웹후크 설정과 `Slack 전송 실패` 줄을 확인합니다.

**한도가 부족한 사람**은 `.env.variables`의 `COORD_CAP_LOW`에 적어 등록합니다. 그 사람에게는 L0만 자동 배정합니다.

## 자동 플래너

단계 3에서 AI 배정의 거절률이 25% 이하이면 켭니다. 자동 리뷰와 같은 `COORD_API_KEY`를 씁니다. 그러면 부모 이슈에 `needs-plan` 라벨을 붙이는 것만으로 플래너가 실행됩니다.

```bash
gh workflow enable coordinator-plan
```

## 중단과 되돌리기

| 신호 | 조치 |
|---|---|
| 주간 지표에서 거절률 25% 초과 | `.coord/config.ini`의 `assign_by = human`. 사람이 티켓을 만들고 배정합니다 |
| 리뷰 대기 티켓이 `review_queue` 이상 | 자동 배정은 팀리더 승인으로 바뀌고 `pickup.py`도 작업을 시작하지 않습니다(급하면 `--force`). 리뷰부터 처리합니다 |
| 병합 후 main 실패가 기준선보다 나쁜 상태로 3일 | 신규 병합 제한, 동시 작업 절반 |
| 코디네이터 자체가 문제 | `gh workflow disable`로 끕니다. 상태는 라벨이므로 사람이 그대로 이어 갑니다 |

## 테스트한 것과 안 한 것

결과는 [tests/RESULTS.md](tests/RESULTS.md)에 있습니다. 코디네이터는 실제 GitHub에서 흐름, 직접 push 차단, 승인 없는 병합 차단, 자기 승인 차단, strict, `pr-gate` 필수 체크 통과를 확인했습니다. 워크플로는 실제 Actions에서 돌렸고(11절), 테스트 환경은 실제 에이전트 3개와 실제 VM으로 돌렸습니다(12절). 코드 오너와 계약은 자동 테스트만 돌렸습니다(13절). 게이트웨이 보강과 테스트 추적은 Linux 컨테이너의 실제 Claude Code로 돌렸습니다(14절). 협업 연구를 반영한 리뷰 대기 상한, 주간 지표, 줄어든 테스트 표시는 자동 테스트만 돌렸습니다(16절). triage는 자동 테스트와 실제 GitHub의 테스트 저장소에서 돌렸고, 다른 사람의 승인으로 통과하는 것과 실제 병합은 계정이 하나라 확인하지 못했습니다(17절). 봇의 인라인 코멘트를 지우거나(triage가 보기 전에 지운 경우 포함) 같은 커밋을 다시 리뷰시켜도 통과하지 않는 것과 봇이 뗀 라벨이 다시 붙는 것은 실제 GitHub의 테스트 저장소에서 확인했고, 작성자가 팀원의 라벨을 떼거나 팀원의 리뷰를 dismiss하는 경우는 자동 테스트만 돌렸습니다(19, 20절). 실제 회사 키와 실제 self-hosted 장비로는 돌리지 않았습니다. **아래 항목을 파일럿 첫날 먼저 확인합니다.**
- 테스트 PR에서 `team-review`가 끝까지 돌아 인라인 코멘트가 달리는지, `@claude`가 답하는지, 게이트웨이와 실제 키로 nightly 테스트가 도는지
- 평일 아침 알림과 nightly 점검이 예약 시간에 도는지. 테스트에서는 켠 뒤 약 2시간 20분, 평일 슬롯 6개 동안 예약 실행이 한 번도 돌지 않았습니다
- 스레드를 해결하지 않으면 병합이 막히는지, `team-review`와 `pr-gate`가 실패하면 막히는지
- 브랜치에서 워크플로 파일을 고쳐 push하면 막히는지. 이 규칙이 켜지기 전에는 컨트롤러 러너를 등록하지 않습니다
- 실제 서버의 CI VM과 컨트롤러, 별도 Mac 호스트, Windows(Hyper-V) VM, GPU별 허용 오차
- 다른 사람이 승인했을 때 병합되는지, 코드 오너가 작성자와 다를 때 머신 계정의 승인이 막히는지
- 작성자가 팀원의 사람 확인 라벨을 떼거나 변경 요청 리뷰를 dismiss해도 `triage`가 통과하지 않는지, 출처를 지정한 `ci`가 통과로 인정되는지
- 리뷰 봇을 쓰면 봇이 지적이 없을 때 무엇을 남기는지. 리뷰를 남기지 않으면 `bots`로는 통과로 판정되지 않습니다
- `gh pr update-branch`가 기존 승인을 유지하는지(로컬에서 main을 병합해 push한 경우는 유지됐습니다)
- 팀리더가 아닌 사람의 `/approve`가 거부되는지, 다른 담당자에게 배정되는지
- `merge.py`로 병합할 때 팀원의 승인으로 통과하는지, 두 검증 에이전트가 문제를 얼마나 놓치는지. 실제 GitHub에서는 PR 세 건으로 한 번만 돌렸습니다
- PR 검사가 실제로 막는지, 작성자가 아닌 승인자의 `guard-ok`로 풀리는지, GitHub가 CODEOWNERS를 키트와 같게 읽는지
- 계약 검사가 실제 키로 모순과 겹침을 찾는지, 임시 병합 테스트가 무거운 빌드에서 몇 분 걸리는지
- Langfuse 설치, VM에서 Collector까지의 터널, 관리형 설정의 허용 목록 동작, Codex와 opencode의 추적은 보지 않았습니다

## 크기와 테스트 실행

스크립트는 코디네이터와 검증이 약 2,200줄, 테스트 환경이 약 1,300줄입니다. 테스트는 아래 명령으로 돌립니다. 외부로 나가는 통신은 없습니다. 테스트 환경을 검증하는 테스트는 Python 3.11 이상에서 실행됩니다.

```bash
python3 coordinator-kit/tests/test_kit.py
```
