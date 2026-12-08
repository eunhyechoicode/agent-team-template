"""코디네이터 스크립트의 공용 함수. 표준 라이브러리만 쓰고 Python 3.9 이상에서 실행됩니다."""
import configparser
import fnmatch
import json
import os
import re
import subprocess
import sys
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path
from typing import Any

for stream in (sys.stdout, sys.stderr):  # Windows의 기본 인코딩은 한글을 쓰지 못할 수 있습니다.
    if hasattr(stream, "reconfigure"):
        stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[attr-defined]

ROOT = Path(__file__).resolve().parents[2]
META = re.compile(r"<!-- coord:(\{.*?\}) -->", re.S)
SIGNATURE = re.compile(r"^[-+](?![-+])\s*((export|public|private|protected|static|async|pub)\s+)*(def|function|func|fn|class|interface|type|struct|enum)\b")
# Closes #12 또는 여러 저장소일 때 Closes 조직/본부#12
TICKET_LINK = re.compile(r"\b(?:close[sd]?|fix(?:e[sd])?|resolve[sd]?)\s+(?:[\w.-]+/[\w.-]+)?#(\d+)", re.I)
ACTIVE = ("in-progress", "in-review", "question")
TEAM_REVIEW = "<!-- team-review -->"
# 모든 파일에 거는 줄입니다. 이런 줄의 코드 오너는 코드 오너로 보지 않습니다. /*는 맨 위의 파일만이라 여기에 넣지 않습니다.
CATCH_ALL = {"*", "**", "/**", "**/*", "/**/*"}
CODEOWNERS_PLACES = (".github/CODEOWNERS", "CODEOWNERS", "docs/CODEOWNERS")


def load_config(path=None):
    cfg = configparser.ConfigParser(delimiters=("=",), interpolation=None)
    cfg.optionxform = str  # type: ignore[assignment]
    cfg.read(path or ROOT / ".coord/config.ini", encoding="utf-8")
    return cfg


def csv(value):
    return [x.strip() for x in (value or "").split(",") if x.strip()]


def matches(path, patterns):
    return any(fnmatch.fnmatch(path, p) for p in patterns)


def owner_regex(pattern):
    """CODEOWNERS 패턴을 정규식으로 바꿉니다. GitHub처럼 docs/*는 바로 아래 파일만, docs/와 /docs는 그 아래 전부입니다."""
    body = pattern.strip("/")
    anchored = pattern.startswith("/") or "/" in pattern.rstrip("/")
    out, i = "", 0
    while i < len(body):
        if body.startswith("**/", i):
            out, i = out + "(?:.*/)?", i + 3
        elif body.startswith("/**", i) and i + 3 == len(body):
            out, i = out + "/.*", i + 3
        elif body.startswith("**", i):
            out, i = out + ".*", i + 2
        elif body[i] in "*?":
            out, i = out + ("[^/]*" if body[i] == "*" else "[^/]"), i + 1
        else:
            out, i = out + re.escape(body[i]), i + 1
    if pattern.endswith("/"):
        tail = "/.*"
    else:
        tail = "" if "*" in body.rsplit("/", 1)[-1] else "(?:/.*)?"
    return re.compile(f"^{'' if anchored else '(?:.*/)?'}{out}{tail}$")


def owner_rules(text):
    """CODEOWNERS를 (패턴, 코드 오너, 정규식) 목록으로 읽습니다. 코드 오너는 @를 뺀 로그인이나 팀 이름입니다."""
    rules = []
    for line in (text or "").splitlines():
        if line.strip() and not line.strip().startswith("#"):
            pattern, *owners = line.split()
            rules.append((pattern, [o.lstrip("@") for o in owners], owner_regex(pattern)))
    return rules


def load_owner_rules(root=None, ref=None):
    """CODEOWNERS가 없으면 None입니다. ref를 주면 그 커밋의 파일을 읽습니다."""
    for place in CODEOWNERS_PLACES:
        if ref:
            found = subprocess.run(["git", "show", f"{ref}:{place}"], cwd=root or ROOT, capture_output=True, text=True)
            text = found.stdout if found.returncode == 0 else None
        else:
            path = Path(root or ROOT) / place
            text = path.read_text(encoding="utf-8") if path.exists() else None
        if text is not None:
            return owner_rules(text)
    return None


def owners_of(path, rules):
    """마지막으로 맞는 줄이 이깁니다. 맞는 줄이 없거나 모든 파일에 거는 줄이면 코드 오너가 없습니다."""
    for pattern, owners, regex in reversed(rules or []):
        if regex.match(path):
            return [] if pattern in CATCH_ALL else owners
    return []


def git(*args, check=True):
    result = subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True, env={**os.environ, "GIT_TERMINAL_PROMPT": "0"})
    if check and result.returncode:
        raise RuntimeError(f"git {' '.join(args)}: {result.stderr.strip()}")
    return result.stdout.strip()


def git_ok(*args):
    return subprocess.run(["git", *args], cwd=ROOT, capture_output=True).returncode == 0


def meta(issue):
    found = META.search(issue.get("body") or "")
    return json.loads(found.group(1)) if found else None


def labels(item):
    return {x["name"] for x in item.get("labels", [])}


def status(issue):
    return next((x[7:] for x in labels(issue) if x.startswith("status:")), None)


def assignee(issue):
    return next((x["login"] for x in issue.get("assignees") or []), None)


def linked_ticket(pr):
    found = TICKET_LINK.search(pr.get("body") or "") or re.match(r"(\d+)-", pr["head"]["ref"])
    return int(found.group(1)) if found else None


def jira_key(pr):
    """브랜치 이름이나 PR 제목의 Jira 티켓 키(예: PRJ-12)입니다. 프로젝트 키는 저장소 변수 JIRA_PROJECT_KEY에서 읽고, 비어 있으면 찾지 않습니다."""
    project = os.environ.get("JIRA_PROJECT_KEY", "").strip()
    if not project:
        return None
    key = re.compile(rf"(?<![A-Za-z0-9]){re.escape(project)}-[1-9]\d*(?!\d)")
    found = key.search(pr["head"]["ref"]) or key.search(pr.get("title") or "")
    return found.group(0) if found else None


class ChangeType(str, Enum):
    """변경 종류입니다. 티켓과 PR의 `type:<값>` 라벨, 커밋 제목의 Conventional Commits 접두어가 이 값만 씁니다.
    순서가 우선순위입니다. 한 PR에 종류가 섞이면 앞의 것을 고릅니다."""
    FEAT = "feat"
    FIX = "fix"
    REFACTOR = "refactor"
    DOCS = "docs"
    TEST = "test"
    CHORE = "chore"


TYPE_LABEL = "type:"
COMMIT_PREFIX = re.compile(r"^(?P<type>[^\s(!:]+)(?:\([^)]*\))?!?: \S")


def type_label(kind):
    return TYPE_LABEL + ChangeType(kind).value


def type_labels():
    """고를 수 있는 라벨 목록입니다. 막는 메시지에 넣습니다."""
    return ", ".join(type_label(kind) for kind in ChangeType)


def commit_type(title):
    """커밋 제목의 접두어(`feat(scope)!: 제목`)를 변경 종류로 바꿉니다. 접두어가 없거나 enum 밖이면 None입니다."""
    found = COMMIT_PREFIX.match(title)
    return next((kind for kind in ChangeType if found and kind.value == found["type"]), None)


def pick_change_type(kinds):
    """섞인 종류에서 enum 순서로 앞의 것을 고릅니다. 없으면 None입니다."""
    return min(kinds, key=list(ChangeType).index, default=None)


def jira_title_problem(pr):
    """PR 제목이 `<키>: <제목>` 형식이 아니면 고칠 방법을 돌려줍니다. 프로젝트 키가 비어 있으면 보지 않습니다."""
    project = os.environ.get("JIRA_PROJECT_KEY", "").strip()
    if not project:
        return None
    title = (pr.get("title") or "").strip()
    form = f"PR 제목은 `{project}-41: 제목` 형식으로 씁니다."
    key = jira_key(pr)
    if not key:
        return f"{form} 41 자리에 이 PR의 실제 Jira 티켓 번호를 넣습니다."
    if re.match(rf"{re.escape(key)}: \S", title):
        return None
    pattern = rf"(?<![A-Za-z0-9]){re.escape(project)}-[1-9]\d*(?!\d)"
    others = sorted({x for x in re.findall(pattern, title) if x != key})
    if others:
        return f"{form} 브랜치의 티켓 키 `{key}`와 제목의 티켓 키 `{', '.join(others)}`가 다릅니다. 한 티켓으로 맞춥니다."
    rest = re.sub(rf"[\[(]?(?<![A-Za-z0-9]){re.escape(key)}(?!\d)[\])]?:?", "", title).strip(" :") or "Title"
    return f"{form} 예: `{key}: {rest}`"


def signatures(patch):
    lines = [x[:120] for x in (patch or "").splitlines() if SIGNATURE.match(x)]
    return lines[:10]


def timestamp(text):
    return datetime.strptime(text, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)


def ticket_board(gh, cfg):
    """티켓이 있는 저장소입니다. 저장소를 나누면 [project] home 한 곳에 모읍니다."""
    home = cfg.get("project", "home", fallback="").strip()
    return GitHub(home) if home and home != gh.repo else gh


def project_repos(gh, cfg):
    """프로젝트의 저장소 전부입니다. 저장소가 하나면 자기 자신뿐입니다."""
    return [gh] + [GitHub(repo) for repo in csv(cfg.get("project", "repos", fallback="")) if repo != gh.repo]


def run_url():
    """지금 실행 중인 Actions 실행의 기록 주소입니다. Actions 밖에서는 빈 문자열입니다."""
    run = os.environ.get("GITHUB_RUN_ID")
    return f"{os.environ.get('GITHUB_SERVER_URL', 'https://github.com')}/{os.environ.get('GITHUB_REPOSITORY')}/actions/runs/{run}" if run else ""


def notify(text):
    print(text)
    url = os.environ.get("SLACK_WEBHOOK_URL")
    if not url:
        return
    request = urllib.request.Request(url, json.dumps({"text": text}).encode(), {"Content-Type": "application/json"})
    try:
        urllib.request.urlopen(request, timeout=10)
    except OSError as exc:
        print(f"Slack 전송 실패: {exc}")


class GitHub:
    def __init__(self, repo=None):
        self.url = os.environ.get("GITHUB_API_URL", "https://api.github.com")
        self.repo = repo or os.environ.get("GITHUB_REPOSITORY") or re.search(r"[:/]([^/:]+/[^/]+?)(?:\.git)?$", git("remote", "get-url", "origin")).group(1)
        self.token = os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN") or subprocess.run(["gh", "auth", "token"], capture_output=True, text=True).stdout.strip()

    def request(self, method, url, body=None, timeout=30) -> Any:
        data = None if body is None else json.dumps(body).encode()
        headers = {"Accept": "application/vnd.github+json", "Authorization": f"Bearer {self.token}", "X-GitHub-Api-Version": "2022-11-28", "Content-Type": "application/json"}
        with urllib.request.urlopen(urllib.request.Request(url, data, headers, method=method), timeout=timeout) as response:
            raw = response.read()
        return json.loads(raw) if raw else None

    def call(self, method, path, body=None) -> Any:
        return self.request(method, f"{self.url}/repos/{self.repo}/{path}", body)

    def graphql(self, query, variables) -> Any:
        """REST에 없는 기록을 GraphQL로 조회합니다. 오류가 섞인 응답으로는 판단하지 않고 멈춥니다."""
        url = os.environ.get("GITHUB_GRAPHQL_URL") or f"{self.url}/graphql"
        answer = self.request("POST", url, {"query": query, "variables": variables}) or {}
        if answer.get("errors") or not answer.get("data"):
            raise RuntimeError(f"GraphQL 질의가 실패했습니다: {answer.get('errors')}")
        return answer["data"]

    def me(self, timeout=30):
        return self.request("GET", f"{self.url}/user", timeout=timeout)["login"]

    def issues(self, label=None, query=""):
        extra = f"&labels={urllib.parse.quote(label)}" if label else ""
        return [x for x in self.call("GET", f"issues?state=open&per_page=100{extra}{query}") if "pull_request" not in x]

    def pages(self, path, limit=30):
        rows = []
        for page in range(1, limit + 1):
            batch = self.call("GET", f"{path}{'&' if '?' in path else '?'}per_page=100&page={page}")
            rows += batch
            if len(batch) < 100:
                break
        return rows

    def pulls(self):
        return self.call("GET", "pulls?state=open&per_page=100")

    def files(self, number):
        """GitHub는 PR 파일을 3,000개까지 줍니다. 첫 100개만 보면 그 뒤의 파일이 검사를 빠져나갑니다."""
        return self.pages(f"pulls/{number}/files")

    def comment(self, number, text):
        self.call("POST", f"issues/{number}/comments", {"body": text})

    def add_label(self, number, name):
        self.call("POST", f"issues/{number}/labels", {"labels": [name]})

    def remove_label(self, number, name):
        self.call("DELETE", f"issues/{number}/labels/{urllib.parse.quote(name)}")

    def set_status(self, issue, new):
        names = {x for x in labels(issue) if not x.startswith("status:")} | {f"status:{new}"}
        self.call("PATCH", f"issues/{issue['number']}", {"labels": sorted(names)})
        issue["labels"] = [{"name": x} for x in names]

    def set_assignee(self, issue, login):
        self.call("PATCH", f"issues/{issue['number']}", {"assignees": [login] if login else []})
        issue["assignees"] = [{"login": login}] if login else []

    def status_after_dependencies(self, issue):
        waiting = set((meta(issue) or {}).get("depends_on", [])) & {x["number"] for x in self.issues()}
        return "blocked" if waiting else "ready"
