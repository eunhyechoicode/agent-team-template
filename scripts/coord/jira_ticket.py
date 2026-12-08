#!/usr/bin/env python3
"""Jira Epic과 Task의 description이 팀 템플릿의 칸을 모두 채웠는지, 변경 종류 라벨 `type:<값>`이 정확히 하나인지 보는 PreToolUse 훅입니다.
Atlassian MCP의 createJiraIssue, editJiraIssue, executeWrite 호출을 받아, 칸이 빠지거나 비어 있거나 라벨이 맞지 않으면 exit 2로 막습니다.
이슈를 만들 때는 사이트와 프로젝트가 저장소 변수 JIRA_SITE_URL, JIRA_PROJECT_KEY와 같은지도 봅니다. 변수를 읽지 못해도 막습니다.
템플릿과 칸별 작성법은 `.claude/skills/jira-ticket/SKILL.md`에 있습니다."""
import html
import json
import re
import subprocess
import sys
import urllib.parse
from enum import IntEnum, StrEnum

sys.dont_write_bytecode = True  # coordlib을 불러와도 __pycache__를 남기지 않습니다

from coordlib import ROOT, TYPE_LABEL, ChangeType, type_label, type_labels  # noqa: E402


class Operation(StrEnum):
    CREATE = "createJiraIssue"
    EDIT = "editJiraIssue"
    EXECUTE_WRITE = "executeWrite"


class Template(StrEnum):
    EPIC = "Epic"
    TASK = "Task"


class EpicName(StrEnum):
    """사이트가 Epic 유형을 부르는 이름입니다. 소문자로 적습니다."""
    ENGLISH = "epic"
    KOREAN = "에픽"


class Section(StrEnum):
    GOAL = "목표"
    ACCEPTANCE = "인수 기준"
    NON_GOALS = "하지 않을 일"
    RISK = "위험 등급"
    REPOSITORY = "고칠 저장소"
    FILES = "예상 파일"
    REFERENCE = "참고"


class Key(StrEnum):
    """훅 입력과 MCP 도구 인자의 키입니다."""
    TOOL_NAME = "tool_name"
    TOOL_INPUT = "tool_input"
    NAME = "name"
    INPUTS = "inputs"
    DESCRIPTION = "description"
    ISSUE_TYPE = "issueType"
    ISSUE_TYPE_NAME = "issueTypeName"
    ISSUE_TYPE_FIELD = "issuetype"
    FIELDS = "fields"
    ADDITIONAL_FIELDS = "additional_fields"
    CONTENT_FORMAT = "contentFormat"
    LABELS = "labels"


class ContentFormat(StrEnum):
    HTML = "html"


class Exit(IntEnum):
    BLOCK = 2


TEMPLATES = {
    Template.EPIC: [Section.GOAL, Section.ACCEPTANCE, Section.NON_GOALS, Section.REFERENCE],
    Template.TASK: [Section.GOAL, Section.ACCEPTANCE, Section.NON_GOALS, Section.RISK, Section.REPOSITORY, Section.FILES, Section.REFERENCE],
}
TASK_ONLY = [name for name in TEMPLATES[Template.TASK] if name not in TEMPLATES[Template.EPIC]]
PREFIX = "[Jira 티켓]"
SCRIPT = "scripts/coord/jira_ticket.py"
GUIDE = ".claude/skills/jira-ticket/SKILL.md"
MARKDOWN_HEADING = re.compile(r"^ {0,3}(?P<level>#{1,6})[ \t]+(?P<title>.*?)(?:[ \t]+#+)?[ \t]*$", re.M)
HTML_HEADING = re.compile(r"<h(?P<level>[1-6])\b[^>]*>(?P<title>.*?)</h(?P=level)\s*>", re.I | re.S)
TAG = re.compile(r"<[^>]*>")
COMMENT = re.compile(r"<!--.*?-->", re.S)
MEDIA = re.compile(r"<(?:img|video|audio|object|embed|iframe)\b|<a\b[^>]*\bhref\s*=", re.I)
WRITE_ISSUE = re.compile(r"(create|edit|update).*issue", re.I)
# 이슈를 새로 만들거나 다른 곳으로 옮기는 작업입니다. 링크, 댓글, 작업 기록은 이슈를 만들지 않으므로 뺍니다.
CREATE_ISSUE = re.compile(r"(create|clone|copy|move)\w*issue(?!\w*(link|comment|worklog))", re.I)
SITE_SUFFIX = ".atlassian.net"


class Variable(StrEnum):
    """Jira 설정을 두는 GitHub 저장소 변수입니다."""
    SITE = "JIRA_SITE_URL"
    PROJECT = "JIRA_PROJECT_KEY"


class Target(StrEnum):
    """createJiraIssue에서 사이트와 프로젝트를 가리키는 인자입니다."""
    CLOUD_ID = "cloudId"
    PROJECT_KEY = "projectKey"
    PROJECT = "project"
    KEY = "key"


class Malformed(Exception):
    """호출 인자의 모양이 달라 검사할 수 없습니다."""


class Blocked(Exception):
    """검사에 필요한 값을 얻지 못했습니다. 메시지를 그대로 보여 줍니다."""


def mapping(holder, key, where):
    """holder[key]를 객체로 돌려줍니다. 없으면 빈 객체입니다."""
    value = holder.get(key)
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise Malformed(f"{where}의 {key}가 객체가 아니라 {type(value).__name__}입니다. JSON 문자열로 감싸지 말고 객체로 보내세요.")
    return value


def call(payload):
    """훅 입력을 (작업 이름, 인자)로 바꿉니다. executeWrite는 감싼 작업을 꺼냅니다."""
    if not isinstance(payload, dict) or not isinstance(payload.get(Key.TOOL_NAME), str):
        raise Malformed(f"훅 입력에 {Key.TOOL_NAME}이 없습니다.")
    operation, args = payload[Key.TOOL_NAME].rsplit("__", 1)[-1], mapping(payload, Key.TOOL_INPUT, "훅 입력")
    if operation == Operation.EXECUTE_WRITE:
        name = args.get(Key.NAME)
        if not isinstance(name, str) or not name:
            raise Malformed(f"{Operation.EXECUTE_WRITE}에 작업 이름({Key.NAME})이 없습니다. discover가 돌려준 작업 이름을 넣으세요.")
        inputs = mapping(args, Key.INPUTS, Operation.EXECUTE_WRITE)
        # executeWrite는 inputs 밖의 cloudId로 사이트를 정합니다. inputs 안의 값이 덮어쓰지 못하게 마지막에 둡니다.
        return name, {**inputs, Target.CLOUD_ID: args.get(Target.CLOUD_ID)}
    return operation, args


def level(head):
    value = head["level"]
    return int(value) if value.isdigit() else len(value)


def title(head, is_html):
    return html.unescape(TAG.sub("", head["title"])).strip() if is_html else head["title"].strip()


def has_content(text, is_html):
    """HTML은 태그를 뺀 글자나 이미지·링크가 있으면, 마크다운은 주석을 뺀 글자가 있으면 내용이 있다고 봅니다."""
    if is_html:
        return bool(MEDIA.search(text) or html.unescape(TAG.sub("", text)).strip())
    return bool(COMMENT.sub("", text).strip())


def sections(text, is_html):
    """제목마다 내용이 있는지 돌려줍니다. 칸은 같거나 더 높은 단계의 제목에서 끝나므로 하위 제목 아래의 내용도 칸의 내용입니다.
    같은 제목이 여러 번 나오면 하나라도 내용이 있으면 됩니다."""
    heads = list((HTML_HEADING if is_html else MARKDOWN_HEADING).finditer(text))
    ends = [head.start() for head in heads[1:]] + [len(text)]
    found = {}
    for index, head in enumerate(heads):
        filled = False
        for inner, end in zip(heads[index:], ends[index:]):
            if inner is not head and level(inner) <= level(head):
                break
            filled = filled or has_content(text[inner.end():end], is_html)
        name = title(head, is_html)
        found[name] = found.get(name, False) or filled
    return found


def carries_description(value):
    """인자 어디에든 description 키가 있는지 봅니다."""
    if isinstance(value, dict):
        return any(str(key).casefold() == Key.DESCRIPTION for key in value) or any(carries_description(item) for item in value.values())
    if isinstance(value, list):
        return any(carries_description(item) for item in value)
    return False


def values(holders, *keys):
    """여러 객체에서 키 이름이 keys 중 하나인 값을 모읍니다. Jira는 필드 이름의 대소문자를 가리지 않으므로 여기서도 가리지 않습니다."""
    wanted = {key.casefold() for key in keys}
    return [value for holder in holders for key, value in holder.items() if str(key).casefold() in wanted]


def label_problem(groups):
    """라벨 목록마다 `type:` 라벨이 enum의 값 하나뿐인지 봅니다. 통과하면 None입니다."""
    allowed = {type_label(kind) for kind in ChangeType}
    for group in groups:
        names = group if isinstance(group, list) else [group]
        found = [name for name in names if isinstance(name, str) and name.startswith(TYPE_LABEL)]
        if len(found) != 1 or found[0] not in allowed:
            got = ", ".join(found) or "없음"
            return f"{PREFIX} 변경 종류 라벨 `{TYPE_LABEL}<값>`이 정확히 하나 있어야 해서 막았습니다. 받은 라벨: {got}\n고를 수 있는 값: {type_labels()}. 고르는 법: {GUIDE}"
    return None


def repository_variables():
    """저장소 변수에서 Jira 사이트와 프로젝트 키를 읽습니다. 읽지 못하거나 비어 있으면 Blocked를 냅니다."""
    try:
        found = subprocess.run(["gh", "variable", "list", "--json", "name,value"], cwd=ROOT, capture_output=True, text=True, timeout=8)
    except (OSError, subprocess.TimeoutExpired) as error:
        raise Blocked(f"{PREFIX} 저장소 변수를 읽지 못해 막았습니다({type(error).__name__}: {error}). gh가 설치돼 있고 `gh auth login`으로 로그인했는지 확인하세요.")
    if found.returncode != 0:
        reason = found.stderr.strip() or f"gh 종료 코드 {found.returncode}"
        raise Blocked(f"{PREFIX} 저장소 변수를 읽지 못해 막았습니다({reason}). `gh auth status`로 로그인을 확인하고, 이 저장소에 쓰기 권한이 없으면 담당자에게 요청하세요.")
    try:
        variables = {item.get("name"): str(item.get("value", "")).strip() for item in json.loads(found.stdout or "[]")}
    except (ValueError, AttributeError) as error:
        raise Blocked(f"{PREFIX} gh가 저장소 변수를 알 수 없는 모양으로 돌려줘 막았습니다({error}). `gh --version`으로 gh를 최신으로 맞추세요.")
    empty = [name for name in Variable if not variables.get(name)]
    if empty:
        raise Blocked(f"{PREFIX} 저장소 변수 {', '.join(empty)}가 비어 있어 막았습니다. 팀리더가 `gh variable set`으로 등록해야 합니다(.env.variables.example).")
    return variables[Variable.SITE], variables[Variable.PROJECT]


def host_of(site):
    """사이트 주소, 호스트 이름, 사이트 이름(acme)을 호스트 이름으로 바꿉니다."""
    text = site.strip().lower()
    host = urllib.parse.urlsplit(text if "://" in text else f"https://{text}").hostname or ""
    return host if "." in host else f"{host}{SITE_SUFFIX}"


def target_problem(args):
    """이슈를 만들 사이트와 프로젝트가 저장소 변수와 같은지 봅니다. 통과하면 None입니다."""
    site, project = repository_variables()
    host = host_of(site)
    cloud = str(args.get(Target.CLOUD_ID) or "").strip()
    if not cloud or host_of(cloud) != host:
        return f"{PREFIX} 사이트({cloud or '없음'})가 저장소 변수 {Variable.SITE}({host})와 달라 막았습니다. {Target.CLOUD_ID}에는 UUID가 아니라 호스트 이름 {host}를 넣으세요."
    # additional_fields의 project도 프로젝트를 정할 수 있으므로 함께 봅니다.
    keys = [args.get(Target.PROJECT_KEY)] + values([mapping(args, Key.ADDITIONAL_FIELDS, Operation.CREATE)], Target.PROJECT_KEY, Target.PROJECT)
    if any(isinstance(key, dict) and not key.get(Target.KEY) for key in keys):
        return f"{PREFIX} 프로젝트를 key 없이(id 등으로) 보내 확인하지 못해 막았습니다. {Target.PROJECT_KEY}에 {project}를 넣으세요."
    keys = [key.get(Target.KEY) if isinstance(key, dict) else key for key in keys]
    wrong = [str(key or "없음") for key in keys if str(key or "").strip().upper() != project.upper()]
    if wrong:
        return f"{PREFIX} 저장소 변수 {Variable.PROJECT}({project})가 아닌 프로젝트({', '.join(wrong)})에 이슈를 만들려 해 막았습니다. {Target.PROJECT_KEY}에 {project}를 넣으세요."
    return None


def review(operation, args):
    """막을 이유를 돌려줍니다. 통과하면 None입니다. description이 여러 곳에 있으면 모두 검사합니다.
    라벨은 만들 때는 항상, 고칠 때는 labels를 보낼 때만 검사합니다."""
    if operation == Operation.CREATE:
        holders = [args, mapping(args, Key.ADDITIONAL_FIELDS, operation)]
        kinds = values(holders, Key.ISSUE_TYPE, Key.ISSUE_TYPE_NAME, Key.ISSUE_TYPE_FIELD) or [Template.TASK]
        texts = values(holders, Key.DESCRIPTION) or [""]
        tags = values(holders, Key.LABELS) or [[]]
    elif operation == Operation.EDIT:
        holders = [mapping(args, Key.FIELDS, operation), mapping(args, Key.ADDITIONAL_FIELDS, operation)]
        kinds = values(holders, Key.ISSUE_TYPE_FIELD)
        texts = values(holders, Key.DESCRIPTION)
        tags = values(holders, Key.LABELS)
    elif CREATE_ISSUE.search(operation):
        return f"{PREFIX} {Operation.EXECUTE_WRITE}의 {operation} 작업은 사이트와 프로젝트를 검사할 수 없어 막았습니다. 이슈는 {Operation.CREATE}로 만드세요."
    elif WRITE_ISSUE.search(operation) and carries_description(args):
        return f"{PREFIX} {Operation.EXECUTE_WRITE}의 {operation} 작업은 {Key.DESCRIPTION}을 쓰지만 템플릿을 검사할 수 없어 막았습니다. 이슈는 {Operation.CREATE}나 {Operation.EDIT}로 만들고 고치세요."
    else:
        return None
    kind = kinds[0] if kinds else None
    if isinstance(kind, dict):
        kind = kind.get(Key.NAME)
    is_html = args.get(Key.CONTENT_FORMAT) == ContentFormat.HTML
    problems = [next((p for p in (check("" if text is None else text, kind, is_html) for text in texts) if p), None), label_problem(tags)]
    if operation == Operation.CREATE:
        try:
            problems.insert(0, target_problem(args))
        except Blocked as error:
            # 변수를 읽지 못해도 템플릿과 라벨 문제는 한 번에 함께 알립니다.
            problems.insert(0, str(error))
    return "\n\n".join(p for p in problems if p) or None


def check(text, kind, is_html):
    """description 하나가 템플릿의 칸을 채웠는지 봅니다."""
    if not isinstance(text, str):
        return f"{PREFIX} {Key.DESCRIPTION}이 문자열이 아니라 칸을 검사할 수 없어 막았습니다. ADF 대신 마크다운으로 보내세요."
    found = sections(text, is_html)
    if kind:
        template = Template.EPIC if str(kind).strip().casefold() in set(EpicName) else Template.TASK
    else:
        template = Template.TASK if any(name in found for name in TASK_ONLY) else Template.EPIC
    missing = [name for name in TEMPLATES[template] if name not in found]
    empty = [name for name in TEMPLATES[template] if found.get(name) is False]
    if not missing and not empty:
        return None
    lines = [f"{PREFIX} {template} 템플릿의 칸이 모자라 막았습니다."]
    if not kind:
        task_only = ", ".join(TASK_ONLY)
        if template == Template.TASK:
            lines.append(f"이슈 유형을 받지 못했고 {Template.TASK} 전용 칸({task_only})이 있어 {Template.TASK}로 판단했습니다. {Template.EPIC}이라면 그 칸을 빼세요.")
        else:
            lines.append(f"이슈 유형을 받지 못했고 {Template.TASK} 전용 칸({task_only})이 없어 {Template.EPIC}으로 판단했습니다. {Template.TASK}라면 그 칸을 넣으세요.")
    if missing:
        lines.append("빠진 칸: " + ", ".join(missing))
    if empty:
        lines.append("비어 있는 칸: " + ", ".join(empty))
    lines.append(f"칸마다 제목 줄(예: ## {Section.GOAL})과 내용을 넣으세요. 템플릿: {GUIDE}")
    return "\n".join(lines)


def main():
    try:
        problem = review(*call(json.load(sys.stdin)))
    except Blocked as error:
        problem = str(error)
    except Malformed as error:
        problem = f"{PREFIX} 호출 인자의 모양이 달라 템플릿을 검사하지 못해 막았습니다. {error}"
    except ValueError as error:
        problem = f"{PREFIX} 훅 입력이 JSON이 아니라 막았습니다({error})."
    except Exception as error:
        problem = f"{PREFIX} 훅 안에서 오류가 나 막았습니다({type(error).__name__}: {error}). {SCRIPT}의 결함이니 담당자에게 알리세요."
    if problem:
        print(problem, file=sys.stderr)
        sys.exit(Exit.BLOCK)


if __name__ == "__main__":
    main()
