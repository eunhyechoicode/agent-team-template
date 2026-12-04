#!/usr/bin/env python3
"""Jira Epic과 Task의 description이 팀 템플릿의 칸을 모두 채웠는지 보는 PreToolUse 훅입니다.
Atlassian MCP의 createJiraIssue, editJiraIssue, executeWrite 호출을 받아, 칸이 빠지거나 비어 있으면 exit 2로 막습니다.
템플릿과 칸별 작성법은 `.claude/skills/jira-ticket/SKILL.md`에 있습니다."""
import html
import json
import re
import sys

sys.dont_write_bytecode = True

TEMPLATES = {
    "Epic": ["목표", "인수 기준", "하지 않을 일", "참고"],
    "Task": ["목표", "인수 기준", "하지 않을 일", "위험 등급", "고칠 저장소", "예상 파일", "참고"],
}
TASK_ONLY = [name for name in TEMPLATES["Task"] if name not in TEMPLATES["Epic"]]
GUIDE = ".claude/skills/jira-ticket/SKILL.md"
MARKDOWN_HEADING = re.compile(r"^ {0,3}#{1,6}[ \t]+(?P<title>.*?)(?:[ \t]+#+)?[ \t]*$", re.M)
HTML_HEADING = re.compile(r"<h(?P<level>[1-6])\b[^>]*>(?P<title>.*?)</h(?P=level)\s*>", re.I | re.S)
TAG = re.compile(r"<[^>]*>")
WRITE_ISSUE = re.compile(r"(create|edit|update).*issue", re.I)


def call(payload):
    """훅 입력을 (작업 이름, 인자)로 바꿉니다. executeWrite는 감싼 작업을 꺼냅니다."""
    operation, args = payload["tool_name"].rsplit("__", 1)[-1], payload["tool_input"]
    if operation == "executeWrite":
        return args["name"], args.get("inputs") or {}
    return operation, args


def plain(text):
    return html.unescape(TAG.sub("", text)).strip()


def sections(text, is_html):
    """제목마다 내용이 있는지 돌려줍니다. 같은 제목이 여러 번 나오면 하나라도 내용이 있으면 됩니다."""
    heads = list((HTML_HEADING if is_html else MARKDOWN_HEADING).finditer(text))
    found = {}
    for head, after in zip(heads, heads[1:] + [None]):
        title = plain(head["title"])
        body = plain(text[head.end():after.start() if after else len(text)])
        found[title] = found.get(title, False) or bool(body)
    return found


def review(operation, args):
    """막을 이유를 돌려줍니다. 통과하면 None입니다."""
    if operation == "createJiraIssue":
        kind = args.get("issueType") or "Task"
        text = args.get("description")
        if text is None:
            text = (args.get("additional_fields") or {}).get("description")
    elif operation == "editJiraIssue":
        fields = {**(args.get("additional_fields") or {}), **(args.get("fields") or {})}
        if "description" not in fields:
            return None
        kind, text = fields.get("issuetype"), fields["description"]
        if isinstance(kind, dict):
            kind = kind.get("name")
    elif WRITE_ISSUE.search(operation):
        return f"[Jira 티켓] executeWrite의 {operation} 작업은 템플릿을 검사할 수 없어 막았습니다. 이슈는 createJiraIssue나 editJiraIssue로 만들고 고치세요."
    else:
        return None
    if text is None:
        text = ""
    if not isinstance(text, str):
        return "[Jira 티켓] description이 문자열이 아니라 칸을 검사할 수 없어 막았습니다. ADF 대신 마크다운으로 보내세요."
    found = sections(text, args.get("contentFormat") == "html")
    if kind:
        template = "Epic" if str(kind).lower() == "epic" else "Task"
    else:
        template = "Task" if any(name in found for name in TASK_ONLY) else "Epic"
    missing = [name for name in TEMPLATES[template] if name not in found]
    empty = [name for name in TEMPLATES[template] if found.get(name) is False]
    if not missing and not empty:
        return None
    lines = [f"[Jira 티켓] {template} 템플릿의 칸이 모자라 막았습니다."]
    if not kind:
        lines.append(f"이슈 유형을 받지 못해 칸 제목을 보고 {template} 템플릿으로 판단했습니다. 다르면 fields.issuetype을 함께 보내세요.")
    if missing:
        lines.append("빠진 칸: " + ", ".join(missing))
    if empty:
        lines.append("비어 있는 칸: " + ", ".join(empty))
    lines.append(f"칸마다 제목 줄(예: ## 목표)과 내용을 넣으세요. 템플릿: {GUIDE}")
    return "\n".join(lines)


def main():
    problem = review(*call(json.load(sys.stdin)))
    if problem:
        print(problem, file=sys.stderr)
        sys.exit(2)


if __name__ == "__main__":
    main()
