"""테스트용 가짜 GitHub REST 서버. 응답 키는 cli/cli 공개 저장소의 실제 응답과 맞췄습니다(2026-11-01 확인)."""
import base64
import json
import threading
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, unquote, urlparse


def now():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class State:
    def __init__(self, collaborators):
        self.collaborators = set(collaborators)
        self.items = {}  # 이슈와 PR은 번호 공간을 함께 씁니다.
        self.comments = {}
        self.comment_by = {}  # (번호, 순서)마다 댓글을 단 로그인입니다. 테스트가 직접 넣은 댓글은 팀원 lead가 단 것으로 봅니다.
        self.files = {}
        self.commits = {}  # PR마다 커밋 목록입니다. 실제 응답처럼 sha, commit.message, parents를 둡니다.
        self.reviews = {}
        self.review_comments = {}
        self.events = {}
        self.statuses = {}  # 커밋마다 올라온 상태입니다.
        self.checks = {}  # 커밋마다 돈 자동 테스트입니다. check-runs 응답의 name, status, conclusion입니다.
        self.behind = {}  # 마지막 커밋이 기준 브랜치보다 몇 커밋 뒤처졌는지입니다.
        self.merges = []  # 병합 요청이 받아들여진 기록입니다.
        self.contents = {}  # (브랜치, 경로)마다 파일의 글입니다.
        self.before = None  # 요청을 처리하기 직전에 테스트가 끼워 넣는 동작입니다. (method, path)를 받습니다.
        self.gone = set()  # 강제 push로 사라진 커밋입니다.
        self.deleted = {}  # PR마다 댓글 삭제 기록입니다. GraphQL의 CommentDeletedEvent 모양입니다(2026-11-19 실제 응답과 맞춤).
        self.deleted_more = False  # 삭제 기록이 한 쪽을 넘는 경우입니다.
        self.graphql_down = False  # 토큰이 GraphQL을 읽지 못하는 경우입니다.
        self.failures = {}
        self.green = []
        self.workflow = "ci.yml"
        self.me: str = ""
        self.reject_inline = False
        self.next = 1
        self.log = []
        self.slack = []

    def _base(self, body, kind):
        number, self.next = self.next, self.next + 1
        item = {
            "number": number, "id": 100000 + number, "title": body["title"], "body": body.get("body") or "",
            "state": "open", "state_reason": None, "labels": [{"name": x} for x in body.get("labels", [])],
            "assignees": [{"login": x} for x in body.get("assignees", [])], "user": {"login": self.me or "lead"},
            "created_at": now(), "updated_at": now(), "html_url": f"https://example.test/{kind}/{number}",
        }
        self.items[number] = item
        return item

    def create_issue(self, body):
        return self._base(body, "issues")

    def create_pull(self, body):
        item = self._base(body, "pull")
        item.update(head={"ref": body["head"], "sha": "0" * 40}, base={"ref": body["base"]}, draft=bool(body.get("draft")),
                    merged_at=None, auto_merge=body.get("auto_merge"), requested_reviewers=[], pull_request={"url": "x"})
        return item

    def touch(self, item):
        item["updated_at"] = now()

    def actor(self, who=None):
        login = who or self.me or "lead"
        return {"login": login, "type": "Bot" if login.endswith("[bot]") else "User"}

    def event(self, number, kind, who=None, **more):
        """이슈의 이벤트 기록 한 줄입니다. 실제 응답처럼 오래된 것부터 쌓이고 지워지지 않습니다."""
        rows = self.events.setdefault(number, [])
        rows.append({"id": 1000 * number + len(rows) + 1, "event": kind, "actor": self.actor(who), "created_at": now(), **more})
        return rows[-1]


class Handler(BaseHTTPRequestHandler):
    state: State = None  # type: ignore[assignment]

    def log_message(self, *args):
        pass

    def _send(self, code, data=None):
        raw = b"" if data is None else json.dumps(data).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def _body(self):
        size = int(self.headers.get("Content-Length") or 0)
        return json.loads(self.rfile.read(size)) if size else {}

    def _route(self, method):
        s = self.state
        url = urlparse(self.path)
        query = {k: v[0] for k, v in parse_qs(url.query).items()}
        path = url.path
        body = self._body() if method in ("POST", "PATCH", "PUT") else {}
        s.log.append((method, path, body))
        if s.before:
            s.before(method, path)
        if path == "/slack":
            s.slack.append(body["text"])
            return self._send(200, {})
        if path == "/user":
            return self._send(200, {"login": s.me})
        if path == "/graphql":
            return self._graphql(body)
        pieces = path.split("/")
        if len(pieces) < 5 or pieces[1] != "repos":
            return self._send(404, {"message": "Not Found"})
        parts = pieces[4:]
        if parts[0] == "issues":
            return self._issues(method, parts, query, body)
        if parts[0] == "pulls":
            return self._pulls(method, parts, query, body)
        if parts[0] == "actions":
            return self._runs(parts, query)
        if parts[0] == "statuses" and method == "POST":
            if parts[1] in s.gone:
                return self._send(422, {"message": f"No commit found for SHA: {parts[1]}"})
            s.statuses.setdefault(parts[1], []).append({**body, "creator": s.actor(), "created_at": now()})
            return self._send(201, body)
        if parts[0] == "contents" and method == "GET":
            text = s.contents.get((query.get("ref"), unquote("/".join(parts[1:]))))
            if text is None:
                return self._send(404, {"message": "Not Found"})
            # 실제 응답처럼 base64를 줄바꿈으로 끊어 줍니다.
            return self._send(200, {"type": "file", "encoding": "base64", "content": base64.encodebytes(text.encode()).decode()})
        if parts[0] == "commits" and len(parts) == 3 and parts[2] == "check-runs":
            rows = s.checks.get(parts[1], [])
            return self._send(200, {"total_count": len(rows), "check_runs": rows})
        if parts[0] == "compare" and len(parts) == 2 and "..." in parts[1]:
            head = unquote(parts[1]).split("...", 1)[1]
            behind = s.behind.get(head, 0)
            return self._send(200, {"status": "behind" if behind else "ahead", "ahead_by": 1, "behind_by": behind})
        if parts[0] == "commits" and len(parts) == 3 and parts[2] == "statuses":
            # 실제 응답은 새 것부터이고, 없는 커밋에는 빈 목록을 줍니다(2026-11-19 확인).
            return self._send(200, s.statuses.get(parts[1], [])[::-1])
        return self._send(404, {"message": "Not Found"})

    def _graphql(self, body):
        """댓글 삭제 기록을 조회하는 질의 하나만 처리합니다. 실제처럼 오류도 200으로 응답합니다."""
        s = self.state
        query, variables = body.get("query") or "", body.get("variables") or {}
        if s.graphql_down:
            return self._send(200, {"data": {"repository": None}, "errors": [{"type": "FORBIDDEN", "message": "Resource not accessible by integration"}]})
        known = all(word in query for word in ("COMMENT_DELETED_EVENT", "deletedCommentAuthor", "__typename", "hasNextPage"))
        if not known or not isinstance(variables.get("number"), int) or not variables.get("owner") or not variables.get("name"):
            return self._send(200, {"errors": [{"message": "모르는 질의입니다"}]})
        nodes = s.deleted.get(variables["number"], [])
        return self._send(200, {"data": {"repository": {"pullRequest": {"timelineItems": {"pageInfo": {"hasNextPage": s.deleted_more}, "nodes": nodes}}}}})

    def _issues(self, method, parts, query, body):
        s = self.state
        if len(parts) == 1:
            if method == "POST":
                bad = set(body.get("assignees", [])) - s.collaborators
                if bad:
                    return self._send(422, {"message": f"invalid assignees {bad}"})
                return self._send(201, s.create_issue(body))
            rows = list(s.items.values())
            state = query.get("state", "open")
            if state != "all":
                rows = [x for x in rows if x["state"] == state]
            if "labels" in query:
                want = set(query["labels"].split(","))
                rows = [x for x in rows if want <= {y["name"] for y in x["labels"]}]
            if "assignee" in query:
                rows = [x for x in rows if query["assignee"] in {y["login"] for y in x["assignees"]}]
            return self._send(200, rows)
        number = int(parts[1])
        item = s.items.get(number)
        if not item:
            return self._send(404, {"message": "Not Found"})
        if len(parts) == 2:
            if method == "PATCH":
                if "labels" in body:
                    item["labels"] = [{"name": x} for x in body["labels"]]
                if "assignees" in body:
                    bad = set(body["assignees"]) - s.collaborators
                    if bad:
                        return self._send(422, {"message": f"invalid assignees {bad}"})
                    item["assignees"] = [{"login": x} for x in body["assignees"]]
                if "state" in body:
                    item["state"], item["state_reason"] = body["state"], body.get("state_reason")
                s.touch(item)
            return self._send(200, item)
        if parts[2] == "comments":
            if method == "GET":
                return self._send(200, [{"body": x, "user": {"login": s.comment_by.get((number, i), "lead")}} for i, x in enumerate(s.comments.get(number, []))])
            s.comment_by[(number, len(s.comments.get(number, [])))] = s.me or "lead"
            s.comments.setdefault(number, []).append(body["body"])
            s.touch(item)
            return self._send(201, {"id": 1, "body": body["body"]})
        if parts[2] == "events":
            return self._send(200, s.events.get(number, []))
        if parts[2] == "labels":
            if method == "POST":
                fresh = [x for x in body["labels"] if x not in {y["name"] for y in item["labels"]}]
                item["labels"] += [{"name": x} for x in fresh]
                for x in fresh:
                    s.event(number, "labeled", label={"name": x})
                s.touch(item)
                return self._send(200, item["labels"])
            name = unquote(parts[3])
            if name not in {y["name"] for y in item["labels"]}:
                return self._send(404, {"message": "Label does not exist"})
            item["labels"] = [y for y in item["labels"] if y["name"] != name]
            s.event(number, "unlabeled", label={"name": name})
            s.touch(item)
            return self._send(200, item["labels"])
        if parts[2] in ("sub_issues", "dependencies"):
            return self._send(201, {"ok": True})
        return self._send(404, {"message": "Not Found"})

    def _pulls(self, method, parts, query, body):
        s = self.state
        if len(parts) == 1:
            if method == "POST":
                return self._send(201, s.create_pull(body))
            rows = [x for x in s.items.values() if "head" in x]
            state = query.get("state", "open")
            if state != "all":
                rows = [x for x in rows if x["state"] == state]
            return self._send(200, rows)
        number = int(parts[1])
        if len(parts) == 2:
            return self._send(200, s.items[number])
        if parts[2] == "merge" and method == "PUT":
            item = s.items[number]
            if item["state"] != "open" or item.get("draft") or item.get("mergeable") is False:
                return self._send(405, {"message": "Pull Request is not mergeable"})
            if body.get("sha") and body["sha"] != item["head"]["sha"]:
                return self._send(409, {"message": "Head branch was modified. Review and try the merge again."})
            item.update(state="closed", merged=True, merged_at=now())
            s.merges.append({"number": number, **body})
            return self._send(200, {"sha": "f" * 40, "merged": True, "message": "Pull Request successfully merged"})
        if parts[2] == "files":
            return self._send(200, s.files.get(number, []))
        if parts[2] == "commits":
            return self._send(200, s.commits.get(number, []))
        if parts[2] == "comments":
            return self._send(200, s.review_comments.get(number, []))
        if parts[2] == "reviews":
            if method == "POST":
                if s.reject_inline and body.get("comments"):
                    return self._send(422, {"message": "line must be part of the diff"})
                s.reviews.setdefault(number, []).append({"state": "COMMENTED", "body": body["body"], "comments": body.get("comments", [])})
                return self._send(200, {"id": 1})
            return self._send(200, s.reviews.get(number, []))
        return self._send(404, {"message": "Not Found"})

    def _runs(self, parts, query):
        s = self.state
        if parts[2] != s.workflow:
            return self._send(404, {"message": "Not Found"})
        if query.get("status") == "success":
            runs = [{"head_sha": x} for x in s.green]
            return self._send(200, {"total_count": len(runs), "workflow_runs": runs[:1]})
        count = s.failures.get(query.get("branch"), 0)
        return self._send(200, {"total_count": count, "workflow_runs": []})

    def do_GET(self):
        self._route("GET")

    def do_POST(self):
        self._route("POST")

    def do_PATCH(self):
        self._route("PATCH")

    def do_PUT(self):
        self._route("PUT")

    def do_DELETE(self):
        self._route("DELETE")


def start(collaborators):
    state = State(collaborators)
    handler = type("BoundHandler", (Handler,), {"state": state})
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, state
