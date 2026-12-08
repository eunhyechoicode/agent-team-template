"""키트 스크립트를 실제 프로세스로 돌리는 테스트입니다. GitHub는 가짜 서버, Git은 실제 로컬 저장소입니다."""
import fnmatch
import json
import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
from unittest import mock
import zlib
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.dont_write_bytecode = True
KIT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(KIT / "tests/scripts"))
sys.path.insert(0, str(KIT / "scripts/coord"))
sys.path.insert(0, str(KIT / "scripts/verify"))
import compare_images  # noqa: E402
import fake_github  # noqa: E402
from apply_plan import parse_plan, validate  # noqa: E402
from coordlib import TEAM_REVIEW, load_config, owner_rules, owners_of, signatures  # noqa: E402
from review import commentable, parse_findings  # noqa: E402

CONFIG = """
[team]
lead = lead
members = lead, ana, bo, cy
assign_by = ai
[hot_modules]
src/core/** = core
[floor]
keywords = 인증|보안|마이그레이션|\\bauth(entication|orization|n|z)?\\b
paths = src/auth/**, db/**
[contract]
paths = src/types/**
[promises]
paths = lab/features.toml, lab/scenarios/**
[overlap]
ignore = *.md, docs/**
[limits]
wip = 2
max_tickets = 6
review_queue = 2
stall_minutes = 60
review_wait_hours = 24
ci_rounds = 2
review_rounds = 3
reject_rate = 0.25
[git]
main = main
ci_workflow = ci.yml
"""


def ticket(id, wave=1, paths=("src/api/a.py",), who="ana", coupling="L1", route="auto", deps=(), **kw):
    return {"id": id, "title": kw.pop("title", f"제목 {id}"), "goal": "목표", "coupling": coupling, "route": route, "assignee": who, "paths": list(paths), "depends_on": list(deps), "wave": wave, "acceptance": ["기준"], "reason": "이유", **kw}


class ValidateTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.dir = tempfile.mkdtemp()
        path = Path(cls.dir) / "config.ini"
        path.write_text(CONFIG, encoding="utf-8")
        cls.cfg = load_config(path)

    def run_validate(self, tickets, active=(), low=()):
        return validate({"tickets": tickets}, self.cfg, active, low)

    def test_good_plan(self):
        out, errors, _ = self.run_validate([ticket("T1"), ticket("T2", wave=2, paths=("src/web/b.py",), who="bo", deps=("T1",))])
        self.assertEqual(errors, [])
        self.assertEqual([t["id"] for t in out], ["T1", "T2"])

    def test_malformed(self):
        cases = [
            ([], "티켓이 없습니다"),
            ([ticket(f"T{i}") for i in range(7)], "너무 많습니다"),
            ([ticket("T1"), ticket("T1", wave=2)], "중복"),
            ([ticket("T1", who="mallory")], "팀에 없는"),
            ([ticket("T1", coupling="L9")], "결합 수준"),
            ([ticket("T1", route="now")], "라우팅"),
            ([ticket("T1", wave=0)], "차수"),
            ([ticket("T1", paths=("../etc/passwd",))], "경로"),
            ([ticket("T1", paths=("/etc/passwd",))], "경로"),
            ([ticket("T1", paths=("a} --> b>",))], "경로"),
            ([ticket("T1", deps=("T9",))], "알 수 없는 선행"),
            ([ticket("T1", deps=(77,))], "알 수 없는 선행"),
            ([ticket("T1"), ticket("T2", deps=("T1",))], "앞 차수"),
            ([ticket("T1", wave=2, deps=("T2",)), ticket("T2", wave=2, paths=("x",), deps=("T1",))], "앞 차수"),
        ]
        for tickets, expected in cases:
            _, errors, _ = self.run_validate(tickets)
            self.assertTrue(any(expected in e for e in errors), (expected, errors))
        no_field = ticket("T1")
        del no_field["acceptance"]
        _, errors, _ = self.run_validate([no_field])
        self.assertTrue(any("필드 없음" in e for e in errors))

    def test_floor_forces_lead(self):
        out, _, notes = self.run_validate([
            ticket("T1", title="인증 실패 제한"), ticket("T2", paths=("src/auth/x.py",)), ticket("T3", paths=("c",), coupling="L3"),
            ticket("T4", paths=("d",)), ticket("T5", paths=("e",), title="author 이름 표시"),
        ])
        route = {t["id"]: t["route"] for t in out}
        self.assertEqual(route, {"T1": "lead", "T2": "lead", "T3": "lead", "T4": "auto", "T5": "auto"})
        self.assertEqual(sum("팀리더 승인" in n for n in notes), 3)

    def test_floor_ignores_acceptance_text(self):
        t = ticket("T1", paths=("a",))
        t["acceptance"] = ["인증 토큰이 로그에 남지 않는다"]
        out, _, _ = self.run_validate([t])
        self.assertEqual(out[0]["route"], "auto")

    def test_low_capacity(self):
        out, _, _ = self.run_validate([ticket("T1", who="bo", paths=("a",)), ticket("T2", who="bo", paths=("b",), coupling="L0")], low=["bo"])
        self.assertEqual([t["route"] for t in out], ["lead", "auto"])

    def test_overlap_becomes_dependency(self):
        out, errors, notes = self.run_validate([ticket("T1"), ticket("T2"), ticket("T3", wave=2), ticket("T4", paths=("README.md",)), ticket("T5", paths=("README.md",), who="bo")])
        by = {t["id"]: t for t in out}
        self.assertEqual(errors, [])
        self.assertEqual(by["T2"]["depends_on"], ["T1"])
        self.assertEqual(by["T3"]["depends_on"], ["T1", "T2"])
        self.assertEqual(by["T5"]["depends_on"], [], "README 겹침은 무시")
        self.assertTrue(any("T2" in n and "미뤘습니다" in n for n in notes))

    def test_hot_module_serializes_different_files(self):
        out, _, _ = self.run_validate([ticket("T1", paths=("src/core/a.py",)), ticket("T2", paths=("src/core/b.py",), who="bo")])
        self.assertEqual({t["id"]: t["depends_on"] for t in out}, {"T1": [], "T2": ["T1"]})

    def test_active_overlap_waits(self):
        active = [{"number": 50, "status": "in-progress", "assignee": "bo", "paths": ["src/core/z.py"]}, {"number": 51, "status": "ready", "assignee": "cy", "paths": ["q.py"]}]
        out, errors, _ = self.run_validate([ticket("T1", paths=("src/core/y.py",)), ticket("T2", paths=("q.py",), who="bo", wave=2)], active)
        self.assertEqual(errors, [])
        self.assertEqual({t["id"]: t["depends_on"] for t in out}, {"T1": [50], "T2": [51]})

    def test_explicit_active_dependency_is_allowed(self):
        active = [{"number": 50, "status": "in-progress", "assignee": "bo", "paths": ["z"]}]
        out, errors, _ = self.run_validate([ticket("T1", deps=(50,))], active)
        self.assertEqual((errors, out[0]["depends_on"]), ([], [50]))

    def test_review_queue_pauses_assignment(self):
        active = [{"number": n, "status": "in-review", "assignee": "bo", "paths": ["z"]} for n in (1, 2)]
        out, _, notes = self.run_validate([ticket("T1")], active)
        self.assertEqual(out[0]["route"], "lead")
        self.assertTrue(any("리뷰 대기" in n for n in notes))

    def test_auto_levels_send_higher_coupling_to_approval(self):
        path = Path(self.dir) / "levels.ini"
        path.write_text(CONFIG.replace("[limits]\n", "[limits]\nauto_levels = L0, L1\n"), encoding="utf-8")
        tickets = [ticket("T1", coupling="L1"), ticket("T2", wave=2, paths=("src/web/b.py",), who="bo", coupling="L2")]
        out, errors, notes = validate({"tickets": tickets}, load_config(path), (), ())
        self.assertEqual(errors, [])
        self.assertEqual([t["route"] for t in out], ["auto", "lead"])
        self.assertTrue(any("자동 배정 등급 밖" in n for n in notes))

    def test_owner_mismatch_is_a_note_only(self):
        rules = owner_rules("*  @lead\n/src/api/  @ana @cy\n")
        out, errors, notes = validate({"tickets": [ticket("T1", who="bo")]}, self.cfg, (), (), rules)
        self.assertEqual((errors, out[0]["route"]), ([], "auto"))
        self.assertTrue(any("코드 오너(ana, cy)" in n for n in notes), notes)
        _, _, notes = validate({"tickets": [ticket("T2", who="cy")]}, self.cfg, (), (), rules)
        self.assertFalse(any("코드 오너" in n for n in notes), "부 코드 오너도 코드 오너입니다")
        _, _, notes = validate({"tickets": [ticket("T3", who="bo", paths=("tools/x.py",))]}, self.cfg, (), (), rules)
        self.assertFalse(any("코드 오너" in n for n in notes), "모든 파일에 거는 줄은 코드 오너로 보지 않습니다")

    def test_other_repo_ticket_does_not_wait(self):
        active = [{"number": 9, "status": "in-progress", "assignee": "ana", "paths": ["src/api/a.py"], "repo": "o/web"}]
        out, _, _ = self.run_validate([ticket("T1")], active)
        self.assertEqual(out[0]["depends_on"], [], "다른 저장소의 같은 경로는 겹침이 아닙니다")
        out, _, _ = self.run_validate([ticket("T1", repo="o/web")], active)
        self.assertEqual(out[0]["depends_on"], [9])

    def test_parse_plan_wrapper(self):
        inner = '설명 {"tickets":[{"id":"T1"}]} 끝'
        self.assertEqual(parse_plan(json.dumps({"type": "result", "result": inner}))["tickets"][0]["id"], "T1")
        self.assertEqual(parse_plan('{"tickets":[]}')["tickets"], [])
        with self.assertRaises(ValueError):
            parse_plan(json.dumps({"result": "모델이 거절했습니다"}))

    def test_signatures(self):
        patch = "--- a/x\n+++ b/x\n-def price(amount):\n+def price(amount, currency):\n+    return 1\n+export async function go() {\n x = 1"
        self.assertEqual(signatures(patch), ["-def price(amount):", "+def price(amount, currency):", "+export async function go() {"])


class OwnersTest(unittest.TestCase):
    """CODEOWNERS를 GitHub 문서의 예와 같게 읽는지 봅니다."""

    def test_patterns_follow_github(self):
        rules = owner_rules("# 주석\n\n*  @all\n*.js  @js\n/build/logs/  @logs\ndocs/*  @docs\napps/  @apps\n/apps/github\n**/assets  @assets\n/src/core/**  @core\n/*  @top\n")
        cases = {
            "README.md": ["top"],
            "x/y.py": [],
            "a/b.js": ["js"],
            "build/logs/x/y.txt": ["logs"],
            "docs/a.md": ["docs"],
            "docs/sub/b.md": [],
            "x/apps/z.py": ["apps"],
            "apps/github/q.py": [],
            "deep/assets/i.png": ["assets"],
            "src/core/m/n.py": ["core"],
        }
        for path, want in cases.items():
            self.assertEqual(owners_of(path, rules), want, path)


class FlowTest(unittest.TestCase):
    """부모 이슈부터 통합 검증까지 한 흐름을 순서대로 돌립니다."""

    @classmethod
    def setUpClass(cls):
        cls.dir = Path(tempfile.mkdtemp())
        cls.server, cls.gh = fake_github.start(["lead", "ana", "bo", "cy"])
        cls.env = {**os.environ, "GITHUB_API_URL": f"http://127.0.0.1:{cls.server.server_port}/", "GITHUB_REPOSITORY": "o/r", "GH_TOKEN": "t", "PYTHONDONTWRITEBYTECODE": "1", "SLACK_WEBHOOK_URL": f"http://127.0.0.1:{cls.server.server_port}/slack"}
        cls.env["GITHUB_API_URL"] = cls.env["GITHUB_API_URL"].rstrip("/")
        cls.origin = cls.dir / "origin.git"
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(cls.origin)], check=True)
        cls.repo = cls.dir / "repo"
        subprocess.run(["git", "clone", "-q", str(cls.origin), str(cls.repo)], check=True, capture_output=True)
        shutil.copytree(KIT / "scripts", cls.repo / "scripts")
        (cls.repo / ".coord").mkdir()
        (cls.repo / ".coord/config.ini").write_text(CONFIG, encoding="utf-8")
        (cls.repo / "src/types").mkdir(parents=True)
        (cls.repo / "src/types/price.py").write_text("def price(amount):\n    return amount\n")
        (cls.repo / "src/api").mkdir()
        (cls.repo / "src/api/a.py").write_text("x = 1\n")
        setup = cls.repo / "scripts/coord/worktree_setup.sh"
        setup.write_text('#!/bin/sh\necho "$COORD_PORT_BASE" >> ../setup.log\n')
        setup.chmod(0o755)
        cls.git("config", "user.name", "lead")
        cls.git("config", "user.email", "lead@example.test")
        cls.git("switch", "-q", "-c", "main")
        cls.git("add", "-A")
        cls.git("commit", "-q", "-m", "base")
        cls.git("push", "-q", "origin", "main")

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        shutil.rmtree(cls.dir, ignore_errors=True)

    @classmethod
    def git(cls, *args, cwd=None):
        return subprocess.run(["git", *args], cwd=cwd or cls.repo, check=True, capture_output=True, text=True).stdout.strip()

    def script(self, name, *args, check=True, stdin=None, env=None, cwd=None):
        result = subprocess.run([sys.executable, str(Path(cwd or self.repo) / "scripts/coord" / name), *args], cwd=cwd or self.repo, env={**self.env, **(env or {})}, capture_output=True, text=True, input=stdin)
        if check and result.returncode:
            self.fail(f"{name} {args}: {result.stdout}\n{result.stderr}")
        return result

    def event(self, name, payload, *args, check=True):
        path = self.dir / "event.json"
        path.write_text(json.dumps(payload), encoding="utf-8")
        return self.script("events.py", *args, env={"GITHUB_EVENT_NAME": name, "GITHUB_EVENT_PATH": str(path)}, check=check)

    def comment(self, number, text, who):
        self.event("issue_comment", {"action": "created", "issue": self.gh.items[number], "comment": {"body": text, "user": {"login": who, "type": "User"}}})

    def labels(self, number):
        return {x["name"] for x in self.gh.items[number]["labels"]}

    def who(self, number):
        return [x["login"] for x in self.gh.items[number]["assignees"]]

    def test_flow(self):
        gh = self.gh
        # 1. 계획 적용: 자동, 필수 확인 규칙, 겹침 순서
        parent = gh.create_issue({"title": "결제 전 기능", "body": "요구", "labels": ["needs-plan"]})["number"]
        plan = {"tickets": [
            ticket("T1", paths=("src/types/price.py",), title="가격 타입 변경"),
            ticket("T2", who="bo", paths=("src/web/b.py",), title="화면 추가"),
            ticket("T3", wave=2, who="bo", paths=("src/web/c.py",), deps=("T1",), title="가격 사용"),
            ticket("T4", wave=2, who="cy", paths=("src/web/d.py",), title="인증 실패 제한"),
        ], "notice_for_team": "가격 타입이 바뀝니다"}
        plan_path = self.dir / "plan.json"
        plan_path.write_text(json.dumps({"type": "result", "result": json.dumps(plan, ensure_ascii=False)}, ensure_ascii=False), encoding="utf-8")

        collected = json.loads(self.script("collect.py", str(parent)).stdout)
        self.assertEqual((collected["parent"]["title"], collected["active"]), ("결제 전 기능", []))

        before = len(gh.items)
        self.script("apply_plan.py", str(plan_path), "--parent", str(parent), "--dry-run")
        self.assertEqual(len(gh.items), before, "dry-run은 쓰지 않습니다")

        self.script("apply_plan.py", str(plan_path), "--parent", str(parent))
        t1, t2, t3, t4 = parent + 1, parent + 2, parent + 3, parent + 4
        self.assertEqual(self.labels(parent), {"planned"})
        self.assertIn("status:ready", self.labels(t1))
        self.assertEqual(self.who(t1), ["ana"])
        self.assertIn("status:blocked", self.labels(t3))
        self.assertEqual(self.who(t3), ["bo"])
        self.assertIn("status:lead-approval", self.labels(t4))
        self.assertEqual(self.who(t4), [])
        self.assertIn("코디네이터 계획", gh.comments[parent][0])
        self.assertIn("T4: 필수 확인 규칙", gh.comments[parent][0])
        self.assertIn("가격 타입이 바뀝니다", gh.comments[parent][0])
        self.assertTrue(any(p.endswith(f"/issues/{parent}/sub_issues") for _, p, _ in gh.log))
        self.assertTrue(any(p.endswith(f"/issues/{t3}/dependencies/blocked_by") for _, p, _ in gh.log))
        self.assertTrue(any("팀리더 승인 대기 1개" in x for x in gh.slack))

        # 같은 부모에 다시 적용하면 거부
        again = self.script("apply_plan.py", str(plan_path), "--parent", str(parent), check=False)
        self.assertNotEqual(again.returncode, 0)
        self.assertEqual(len([x for x in gh.items.values() if "coord:" in x["body"]]), 4)

        # 잘못된 계획은 적용하지 않고 부모에 알림
        bad_parent = gh.create_issue({"title": "다른 요구", "body": "", "labels": ["needs-plan"]})["number"]
        bad_path = self.dir / "bad.json"
        bad_path.write_text(json.dumps({"tickets": [ticket("T1", who="mallory")]}), encoding="utf-8")
        failed = self.script("apply_plan.py", str(bad_path), "--parent", str(bad_parent), check=False)
        self.assertNotEqual(failed.returncode, 0)
        self.assertEqual(self.labels(bad_parent), {"needs-human"})
        self.assertIn("mallory", gh.comments[bad_parent][0])
        gh.items[bad_parent]["state"] = "closed"

        # 2. 팀리더 승인과 거절
        self.comment(t4, "/approve", "ana")
        self.assertIn("팀리더", gh.comments[t4][-1])
        self.assertIn("status:lead-approval", self.labels(t4))
        self.comment(t4, "/approve @cy", "lead")
        self.assertEqual(self.who(t4), ["cy"])
        self.assertIn("status:ready", self.labels(t4))
        config = self.repo / ".coord/config.ini"
        config.write_text(CONFIG.replace("lead = lead", "lead = lead\napprovers = lead, ana"), encoding="utf-8")
        pool = gh.create_issue({"title": "승인자 풀", "body": '<!-- coord:{"parent":999,"id":"P","paths":["zz"],"depends_on":[],"owner":"bo"} -->', "labels": ["status:lead-approval"], "assignees": []})["number"]
        self.comment(pool, "/approve @bo", "ana")
        self.assertEqual(self.who(pool), ["bo"])
        self.assertIn("status:ready", self.labels(pool))
        gh.items[pool]["state"] = "closed"
        config.write_text(CONFIG, encoding="utf-8")
        self.comment(t2, "/reject", "bo")
        self.assertIn("사유", gh.comments[t2][-1])
        self.assertIn("status:ready", self.labels(t2))
        self.comment(t2, "/reject 제 소유가 아닙니다", "bo")
        self.assertEqual(self.who(t2), [])
        self.assertTrue({"status:rejected", "was-rejected"} <= self.labels(t2))
        self.assertTrue(any("제 소유가 아닙니다" in x for x in gh.slack))
        self.comment(t2, "/assign cy", "lead")
        self.assertEqual(self.who(t2), ["cy"])
        self.assertIn("status:ready", self.labels(t2))
        self.assertIn("was-rejected", self.labels(t2))
        # 팀 밖의 사람과 봇은 무시
        self.comment(t2, "/reject 장난", "mallory")
        self.assertEqual(self.who(t2), ["cy"])

        # 3. 작업 시작: 마지막 green에서 분기, draft PR, 상태 변경
        gh.me = "ana"
        green = self.git("rev-parse", "HEAD")
        (self.repo / "src/api/a.py").write_text("x = 2\n")
        self.git("commit", "-qam", "red commit on main")
        self.git("push", "-q", "origin", "main")
        gh.green = [green]
        wrong = self.script("pickup.py", str(t3), check=False)
        self.assertIn("작업을 시작할 수 없습니다", wrong.stderr)
        self.script("pickup.py", str(t1))
        worktree = self.repo.parent / f"repo-{t1}"
        self.assertTrue(worktree.exists())
        self.assertEqual((self.dir / "setup.log").read_text().split(), [str(20000 + t1 % 1000 * 10)], "새 폴더마다 준비 스크립트 1회")
        branch = self.git("rev-parse", "--abbrev-ref", "HEAD", cwd=worktree)
        self.assertTrue(branch.startswith(f"{t1}-"))
        self.assertEqual(self.git("rev-parse", "HEAD~1", cwd=worktree), green, "CI가 통과한 커밋에서 시작")
        self.assertIn("status:in-progress", self.labels(t1))
        pr1 = max(n for n, x in gh.items.items() if "head" in x)
        self.assertTrue(gh.items[pr1]["draft"])
        self.assertIn(f"Closes #{t1}", gh.items[pr1]["body"])
        self.git("fetch", "-q", "origin", f"{branch}", cwd=self.repo)

        # 4. WIP 상한
        gh.me = "cy"
        self.script("pickup.py", str(t2))
        self.script("pickup.py", str(t4))
        extra = gh.create_issue({"title": "세 번째", "body": '<!-- coord:{"parent":999,"id":"X","paths":["zz"],"depends_on":[],"owner":"cy"} -->', "labels": ["status:ready"], "assignees": ["cy"]})["number"]
        blocked = self.script("pickup.py", str(extra), check=False)
        self.assertIn("동시 진행 상한", blocked.stderr)
        gh.items[extra]["state"] = "closed"
        pr2 = max(n for n, x in gh.items.items() if "head" in x and f"Closes #{t2}" in x["body"])

        # 5. QUESTION, HANDOFF
        self.comment(t4, "QUESTION: 제한 기준은 몇 회인가요?", "cy")
        self.assertIn("status:question", self.labels(t4))
        self.assertTrue(any("몇 회" in x for x in gh.slack))
        self.comment(t4, "/resume", "lead")
        self.assertIn("status:in-progress", self.labels(t4))
        self.comment(t4, "HANDOFF: 한도 소진, 브랜치에 절반 구현", "cy")
        self.assertIn("status:handoff", self.labels(t4))
        self.assertEqual(self.who(t4), [])
        self.comment(t4, "/assign bo", "lead")
        self.assertEqual(self.who(t4), ["bo"])
        self.assertIn("status:ready", self.labels(t4))

        # 다른 사람의 머신에서 이어받기: 앞사람의 브랜치와 PR을 그대로 씁니다.
        second = self.dir / "second"
        subprocess.run(["git", "clone", "-q", str(self.origin), str(second)], check=True, capture_output=True)
        self.git("config", "user.name", "bo", cwd=second)
        self.git("config", "user.email", "bo@example.test", cwd=second)
        wt4 = self.repo.parent / f"repo-{t4}"
        (wt4 / "half.py").write_text("half = 1\n")
        self.git("add", "-A", cwd=wt4)
        self.git("commit", "-qm", "절반 구현", cwd=wt4)
        self.git("push", "-q", "origin", "HEAD", cwd=wt4)
        branch4 = self.git("rev-parse", "--abbrev-ref", "HEAD", cwd=wt4)
        pulls_before = sum("head" in x for x in gh.items.values())
        gh.me = "bo"
        self.script("pickup.py", str(t4), cwd=second)
        taken = self.dir / f"second-{t4}"
        self.assertEqual(self.git("rev-parse", "--abbrev-ref", "HEAD", cwd=taken), branch4)
        self.assertTrue((taken / "half.py").exists(), "앞사람의 커밋을 받습니다")
        self.assertEqual(sum("head" in x for x in gh.items.values()), pulls_before, "새 PR을 만들지 않습니다")
        self.assertIn("status:in-progress", self.labels(t4))
        self.assertIn("이어받음", gh.comments[t4][-1])
        (taken / "rest.py").write_text("rest = 1\n")
        self.git("add", "-A", cwd=taken)
        self.git("commit", "-qm", "나머지 구현", cwd=taken)
        self.git("push", "-q", cwd=taken)
        self.assertEqual(self.git("log", "-1", "--format=%s", f"refs/remotes/origin/{branch4}", cwd=taken), "나머지 구현")
        gh.me = "cy"
        gh.items[t4]["labels"] = [{"name": "status:in-progress"}, {"name": "route:lead"}, {"name": "L1"}]

        # 6. PR 게이트와 검토 전환, 겹침 경고(실제 merge-tree)
        self.assertEqual(self.event("pull_request_target", {"action": "opened", "pull_request": gh.items[pr1]}, "--pr-gate").returncode, 0)
        loose = gh.create_pull({"title": "티켓 없음", "head": "misc", "base": "main", "body": "그냥 고침"})
        self.assertEqual(self.event("pull_request_target", {"action": "opened", "pull_request": loose}, "--pr-gate", check=False).returncode, 1)
        loose["labels"].append({"name": "no-ticket"})
        self.assertEqual(self.event("pull_request_target", {"action": "opened", "pull_request": loose}, "--pr-gate").returncode, 0)
        gh.items[loose["number"]]["state"] = "closed"

        wt2 = self.repo.parent / f"repo-{t2}"
        (worktree / "src/types/price.py").write_text("def price(amount, currency):\n    return amount\n")
        self.git("add", "-A", cwd=worktree)
        self.git("commit", "-qm", "price needs currency", cwd=worktree)
        self.git("push", "-q", "origin", "HEAD", cwd=worktree)
        (wt2 / "src/types").mkdir(parents=True, exist_ok=True)
        (wt2 / "src/types/price.py").write_text("def price(amount, region):\n    return amount\n")
        self.git("add", "-A", cwd=wt2)
        self.git("commit", "-qm", "price needs region", cwd=wt2)
        self.git("push", "-q", "origin", "HEAD", cwd=wt2)
        bare = ["--git-dir", str(self.origin)]
        self.git(*bare, "update-ref", f"refs/pull/{pr1}/head", self.git("rev-parse", "HEAD", cwd=worktree))
        self.git(*bare, "update-ref", f"refs/pull/{pr2}/head", self.git("rev-parse", "HEAD", cwd=wt2))
        gh.files[pr1] = [{"filename": "src/types/price.py", "patch": "-def price(amount):\n+def price(amount, currency):"}]
        gh.files[pr2] = [{"filename": "src/types/price.py", "patch": "+def price(amount, region):"}, {"filename": "src/web/other.py", "patch": ""}]
        gh.items[pr1]["draft"] = False
        self.event("pull_request_target", {"action": "ready_for_review", "pull_request": gh.items[pr1]})
        self.assertIn("status:in-review", self.labels(t1))
        warning = gh.comments[pr1][-1]
        self.assertIn(f"#{pr2}와 겹침", warning)
        self.assertIn("텍스트 충돌 있음", warning)

        # 예상 파일 밖 변경 표시
        gh.items[pr2]["draft"] = False
        self.event("pull_request_target", {"action": "ready_for_review", "pull_request": gh.items[pr2]})
        self.assertIn("예상 파일 밖 변경", gh.comments[pr2][-1])
        self.assertIn("src/web/other.py", gh.comments[pr2][-1])
        self.event("pull_request_target", {"action": "converted_to_draft", "pull_request": gh.items[pr2]})
        self.assertIn("status:in-progress", self.labels(t2))

        # 번호만 맞는 일반 이슈와 없는 번호는 티켓으로 다루지 않습니다.
        plain = gh.create_issue({"title": "일반 이슈", "body": "메타 없음", "labels": ["bug"]})
        stranger = gh.create_pull({"title": "우연한 번호", "head": f"{plain['number']}-x", "base": "main", "body": ""})
        stranger.update(state="closed", merged=True, merged_at=fake_github.now())
        self.event("pull_request_target", {"action": "closed", "pull_request": stranger})
        self.assertEqual(plain["state"], "open")
        self.assertEqual({x["name"] for x in plain["labels"]}, {"bug"})
        ghost = gh.create_pull({"title": "없는 번호", "head": "99999-x", "base": "main", "body": ""})
        self.event("pull_request_target", {"action": "opened", "pull_request": ghost})
        ghost["state"] = "closed"
        plain["state"] = "closed"

        # 7. 병합: 변경 통지, 의존 해제
        gh.items[pr2]["auto_merge"] = {"enabled_by": {"login": "cy"}}
        gh.items[pr2]["draft"] = False
        gh.items[pr1].update(merged=True, merged_at=fake_github.now(), state="closed")
        self.event("pull_request_target", {"action": "closed", "pull_request": gh.items[pr1]})
        self.assertEqual(gh.items[t1]["state"], "open", "`Closes #번호`는 GitHub가 닫습니다")
        self.assertIn("status:blocked", self.labels(t3), "실제 Actions에서 두 경로가 동시에 돌아 알림이 겹쳤습니다")
        gh.items[t1].update(state="closed", state_reason="completed")
        self.event("issues", {"action": "closed", "issue": gh.items[t1]})
        self.assertIn("status:ready", self.labels(t3))
        self.assertIn("작업을 시작할 수 있습니다", gh.comments[t3][-1])
        self.assertIn("CHANGE:", gh.comments[t2][-1])
        self.assertIn("+def price(amount, currency):", gh.comments[t2][-1])
        self.assertIn("CHANGE:", gh.comments[t4][-1], "계약 변경은 진행 중인 모든 티켓에 갑니다")
        self.assertNotIn("CHANGE:", gh.comments[t1][-1] if t1 in gh.comments else "")
        self.assertIn("update-branch", gh.comments[pr2][-1])
        count = len(gh.comments[t3])
        self.event("issues", {"action": "closed", "issue": gh.items[t1]})
        self.assertEqual(len(gh.comments[t3]), count, "같은 이벤트가 다시 와도 한 번만 해제")

        # 브랜치 이름으로만 연결한 PR은 GitHub가 닫지 않으므로 여기서 닫고 해제합니다.
        solo = gh.create_issue({"title": "브랜치로만 연결", "body": '<!-- coord:{"parent":999,"id":"S","paths":["s"],"depends_on":[],"owner":"bo"} -->', "labels": ["status:in-review"], "assignees": ["bo"]})["number"]
        after = gh.create_issue({"title": "그 뒤 티켓", "body": f'<!-- coord:{{"parent":999,"id":"A","paths":["a"],"depends_on":[{solo}],"owner":"bo"}} -->', "labels": ["status:blocked"], "assignees": ["bo"]})["number"]
        solo_pr = gh.create_pull({"title": "연결 없음", "head": f"{solo}-x", "base": "main", "body": "설명만 있음"})
        solo_pr.update(state="closed", merged=True, merged_at=fake_github.now())
        self.event("pull_request_target", {"action": "closed", "pull_request": solo_pr})
        self.assertEqual(gh.items[solo]["state"], "closed")
        self.assertIn("status:ready", self.labels(after))
        gh.items[after]["state"] = "closed"

        # 8. 완료 아닌 닫힘은 의존 티켓을 사람에게
        victim = gh.create_issue({"title": "의존", "body": f'<!-- coord:{{"parent":999,"id":"V","paths":["v"],"depends_on":[{t4}],"owner":"bo"}} -->', "labels": ["status:blocked"], "assignees": ["bo"]})["number"]
        gh.items[t4].update(state="closed", state_reason="not_planned")
        self.event("issues", {"action": "closed", "issue": gh.items[t4]})
        self.assertIn("needs-human", self.labels(victim))
        self.assertIn("status:blocked", self.labels(victim))
        gh.items[victim]["state"] = "closed"

        # 9. 마지막 하위 티켓이 닫히면 통합 검증 요청
        gh.items[pr2].update(merged=True, merged_at=fake_github.now(), state="closed")
        self.event("pull_request_target", {"action": "closed", "pull_request": gh.items[pr2]})
        gh.items[t2].update(state="closed", state_reason="completed")
        self.event("issues", {"action": "closed", "issue": gh.items[t2]})
        self.assertNotIn("integration-check", self.labels(parent), "T3가 남아 있습니다")
        gh.items[t3].update(state="closed", state_reason="completed")
        self.event("issues", {"action": "closed", "issue": gh.items[t3]})
        self.assertIn("integration-check", self.labels(parent))
        self.assertTrue(any("통합 검증" in x for x in gh.slack))
        self.event("issues", {"action": "closed", "issue": gh.items[t3]})
        self.assertEqual(sum("통합 검증" in c for c in gh.comments[parent]), 1)

    def test_review_queue_stops_pickup(self):
        server, gh = fake_github.start(["lead", "ana"])
        env = {"GITHUB_API_URL": f"http://127.0.0.1:{server.server_port}"}
        try:
            gh.me = "ana"
            body = '<!-- coord:{"parent":1,"id":"Q","paths":["q"],"depends_on":[],"owner":"ana"} -->'
            for i in range(2):
                gh.create_issue({"title": f"리뷰 중 {i}", "body": body, "labels": ["status:in-review"], "assignees": ["lead"]})
            fresh = gh.create_issue({"title": "새 일", "body": body, "labels": ["status:ready"], "assignees": ["ana"]})["number"]
            out = self.script("pickup.py", str(fresh), env=env, check=False)
            self.assertNotEqual(out.returncode, 0)
            self.assertIn("리뷰 대기 티켓이 2건입니다", out.stderr)
            self.assertIn("status:ready", {x["name"] for x in gh.items[fresh]["labels"]}, "작업을 시작하지 않았습니다")
        finally:
            server.shutdown()
            server.server_close()

    def test_watch(self):
        server, gh = fake_github.start(["lead", "ana"])
        env = {"GITHUB_API_URL": f"http://127.0.0.1:{server.server_port}"}
        try:
            old = (datetime.now(timezone.utc) - timedelta(hours=30)).strftime("%Y-%m-%dT%H:%M:%SZ")
            stale = gh.create_issue({"title": "멈춘 티켓", "body": "", "labels": ["status:in-progress"], "assignees": ["ana"]})
            stale["updated_at"] = old
            pr = gh.create_pull({"title": "#1 멈춤", "head": "1-x", "base": "main", "body": "Closes #1", "draft": True})
            pr["updated_at"] = old
            self.script("watch.py", env=env)
            self.assertIn("stalled", {x["name"] for x in stale["labels"]})
            self.assertEqual(len(gh.comments[stale["number"]]), 1)
            stale["updated_at"] = old
            self.script("watch.py", env=env)
            self.assertEqual(len(gh.comments[stale["number"]]), 1, "같은 정지를 다시 알리지 않습니다")
            pr["updated_at"] = fake_github.now()
            self.script("watch.py", env=env)
            self.assertNotIn("stalled", {x["name"] for x in stale["labels"]})

            review = gh.create_pull({"title": "리뷰 대기", "head": "9-y", "base": "main", "body": ""})
            review["updated_at"] = old
            self.script("watch.py", env=env)
            self.assertIn("review-nudged", {x["name"] for x in review["labels"]})
            count = len(gh.comments[review["number"]])
            self.script("watch.py", env=env)
            self.assertEqual(len(gh.comments[review["number"]]), count)

            rounds = gh.create_pull({"title": "왕복", "head": "8-z", "base": "main", "body": ""})
            gh.reviews[rounds["number"]] = [{"state": "CHANGES_REQUESTED"}] * 4
            self.script("watch.py", env=env)
            self.assertIn("needs-human", {x["name"] for x in rounds["labels"]})

            ci = gh.create_pull({"title": "CI 실패", "head": "7-z", "base": "main", "body": ""})
            gh.reviews[ci["number"]] = [{"state": "COMMENTED"}]
            gh.failures["7-z"] = 3
            self.script("watch.py", env=env)
            self.assertIn("needs-human", {x["name"] for x in ci["labels"]})

            gh.workflow = "other.yml"
            self.script("watch.py", env=env)
            gh.workflow = "ci.yml"

            for i in range(4):
                done = gh.create_issue({"title": f"자동 {i}", "body": "", "labels": ["route:auto"] + (["was-rejected"] if i < 2 else [])})
                done["state"] = "closed"

            def ago(hours):
                return (datetime.now(timezone.utc) - timedelta(hours=hours)).strftime("%Y-%m-%dT%H:%M:%SZ")

            merged = gh.create_pull({"title": "병합됨", "head": "6-z", "base": "main", "body": ""})
            merged.update(state="closed", merged_at=fake_github.now(), created_at=ago(30))
            gh.events[merged["number"]] = [{"event": "ready_for_review", "created_at": ago(3)}]
            gh.reviews[merged["number"]] = [
                {"state": "COMMENTED", "body": f"{TEAM_REVIEW}\n지적 1건", "user": {"login": "github-actions[bot]", "type": "Bot"}, "submitted_at": ago(2.5)},
                {"state": "APPROVED", "body": "", "user": {"login": "ana", "type": "User"}, "submitted_at": ago(1)},
            ]
            revert = gh.create_pull({"title": 'Revert "병합됨"', "head": "revert-6", "base": "main", "body": ""})
            revert.update(state="closed", merged_at=fake_github.now())
            finished = gh.create_issue({"title": "끝난 티켓", "body": '<!-- coord:{"parent":1,"id":"D","paths":["d"],"depends_on":[],"owner":"ana"} -->', "labels": []})
            finished.update(state="closed", state_reason="completed", closed_at=fake_github.now())
            out = self.script("watch.py", "--report", env={**env, "SLACK_WEBHOOK_URL": ""}).stdout
            self.assertIn("자동 배정 4건, 거절 2건(50%)", out)
            self.assertIn("끝난 티켓 1건, 병합 PR 2건(되돌리기 1건)", out)
            self.assertIn("사람의 첫 리뷰까지 중앙값 2.0시간(Ready부터), 사람 승인 없이 병합 1건", out, "자동 리뷰는 첫 리뷰가 아닙니다")
            self.assertIn("사람 승인 1건 중 코멘트 없는 승인 1건", out)
            self.assertIn("사람이 배정", out)
            gh.review_comments[merged["number"]] = [{"user": {"login": "ana", "type": "User"}, "body": "경계값도 확인"}]
            out = self.script("watch.py", "--report", env={**env, "SLACK_WEBHOOK_URL": ""}).stdout
            self.assertIn("코멘트 없는 승인 0건", out, "인라인 코멘트를 단 승인은 코멘트 없는 승인이 아닙니다")
        finally:
            server.shutdown()
            server.server_close()

    def test_notice_hook(self):
        repo = self.dir / "notice"
        origin = self.dir / "notice.git"
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(origin)], check=True)
        subprocess.run(["git", "clone", "-q", str(origin), str(repo)], check=True, capture_output=True)
        shutil.copytree(KIT / "scripts", repo / "scripts")
        (repo / ".coord").mkdir()
        (repo / ".coord/config.ini").write_text(CONFIG, encoding="utf-8")
        (repo / "src/types").mkdir(parents=True)
        (repo / "src/types/price.py").write_text("def price(amount):\n    return amount\n")
        (repo / "other.py").write_text("y = 1\n")

        def g(*args, cwd=repo):
            return self.git(*args, cwd=cwd)

        g("config", "user.name", "a")
        g("config", "user.email", "a@example.test")
        g("switch", "-q", "-c", "main")
        g("add", "-A")
        g("commit", "-qm", "base")
        g("push", "-q", "origin", "main")
        other = self.dir / "notice-other"
        subprocess.run(["git", "clone", "-q", str(origin), str(other)], check=True, capture_output=True)
        g("config", "user.name", "b", cwd=other)
        g("config", "user.email", "b@example.test", cwd=other)
        g("switch", "-q", "-c", "9-work")

        def hook(mode, stdin="", seconds="0"):
            env = {"COORD_FETCH_SECONDS": seconds, "GH_TOKEN": "t", "GITHUB_API_URL": "http://127.0.0.1:9"}
            return self.script("notice.py", mode, cwd=repo, stdin=stdin, env=env).stdout.strip()

        self.assertEqual(hook("pretool"), "", "main이 그대로면 조용합니다")

        # 계약과 무관한 변경은 통지하지 않습니다.
        (other / "other.py").write_text("y = 2\n")
        g("commit", "-qam", "unrelated", cwd=other)
        g("push", "-q", "origin", "main", cwd=other)
        self.assertEqual(hook("pretool"), "")
        self.assertEqual(hook("stop"), "")

        # 계약 변경은 통지하고, 같은 커밋은 한 번만 알립니다.
        (other / "src/types/price.py").write_text("def price(amount, currency):\n    return amount\n")
        g("commit", "-qam", "PROJ-11 currency", cwd=other)
        g("push", "-q", "origin", "main", cwd=other)
        first = json.loads(hook("pretool"))
        text = first["hookSpecificOutput"]["additionalContext"]
        self.assertEqual(first["hookSpecificOutput"]["hookEventName"], "PreToolUse")
        self.assertIn("PROJ-11", text)
        self.assertIn("+def price(amount, currency):", text)
        self.assertIn("rebase", text)
        self.assertEqual(hook("pretool"), "")

        # 내 변경이 없으면 Stop은 막지 않습니다. 내 변경이 있으면 한 번만 막습니다.
        self.assertEqual(hook("stop"), "")
        (repo / "mine.py").write_text("z = 1\n")
        blocked = json.loads(hook("stop", stdin='{"stop_hook_active": false}'))
        self.assertEqual(blocked["decision"], "block")
        self.assertEqual(hook("stop", stdin='{"stop_hook_active": true}'), "")

        # 내가 고친 파일이 바뀌면 계약 경로가 아니어도 통지합니다.
        g("add", "-A")
        g("commit", "-qm", "work")
        g("rebase", "-q", "origin/main")
        self.assertEqual(hook("pretool"), "")
        (repo / "other.py").write_text("y = 3\n")
        g("commit", "-qam", "my other")
        (other / "other.py").write_text("y = 4\n")
        g("commit", "-qam", "their other", cwd=other)
        g("push", "-q", "origin", "main", cwd=other)
        self.assertIn("their other", json.loads(hook("pretool"))["hookSpecificOutput"]["additionalContext"])

        # 짧은 시간에는 fetch를 건너뜁니다.
        (other / "src/types/price.py").write_text("def price(amount, currency, tax):\n    return amount\n")
        g("commit", "-qam", "PROJ-12 tax", cwd=other)
        g("push", "-q", "origin", "main", cwd=other)
        self.assertEqual(hook("pretool", seconds="600"), "", "60초 안에는 fetch하지 않습니다")
        self.assertIn("PROJ-12", json.loads(hook("pretool"))["hookSpecificOutput"]["additionalContext"])

        # 세션 시작은 네트워크가 안 돼도 실패하지 않고 통지를 냅니다.
        session = hook("session")
        self.assertIn("변경 통지", session)

        # main에서는 통지하지 않습니다. 설정이 없어도 세션을 막지 않습니다.
        g("add", "-A")
        g("stash", "-q", "--include-untracked")
        g("switch", "-q", "main")
        self.assertEqual(hook("pretool"), "")

        # 데스크톱 앱의 worktree 세션은 훅을 원래 checkout에서 돌립니다. 훅 입력의 cwd로 Claude가 일하는 worktree를 봅니다.
        tree = self.dir / "notice-wt"
        g("worktree", "add", "-q", "-b", "10-wt", str(tree), "origin/main")
        (other / "src/types/price.py").write_text("def price(amount, currency, tax, region):\n    return amount\n")
        g("commit", "-qam", "PROJ-13 region", cwd=other)
        g("push", "-q", "origin", "main", cwd=other)
        self.assertEqual(hook("pretool"), "", "원래 checkout은 main입니다")
        self.assertIn("PROJ-13", json.loads(hook("pretool", stdin=json.dumps({"cwd": str(tree / "src")})))["hookSpecificOutput"]["additionalContext"])
        self.assertEqual(hook("pretool", stdin=json.dumps({"cwd": str(self.dir / "없음")})), "", "없는 곳이면 원래 checkout을 봅니다")
        (repo / ".coord/config.ini").write_text("", encoding="utf-8")
        broken = subprocess.run([sys.executable, str(repo / "scripts/coord/notice.py"), "pretool"], cwd=repo, env=self.env, capture_output=True, text=True, stdin=subprocess.DEVNULL)
        self.assertEqual(broken.returncode, 0)
        self.assertIn("오류", broken.stderr)


class GuardTest(unittest.TestCase):
    """PR 검사가 티켓 밖의 계약·핵심 파일, 전담 경로, 코드 오너가 없는 파일을 막는지 봅니다. PR 브랜치의 CODEOWNERS는 실제 git으로 읽습니다."""

    OWNERS = "/*  @lead @ana\n/src/  @ana @bo\n/src/render/  @cy\n/scripts/  @lead\n/.coord/  @lead\n/.github/  @lead\n"

    @classmethod
    def setUpClass(cls):
        cls.dir = Path(tempfile.mkdtemp())
        cls.origin = cls.dir / "origin.git"
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(cls.origin)], check=True)
        cls.repo = cls.dir / "repo"
        subprocess.run(["git", "clone", "-q", str(cls.origin), str(cls.repo)], check=True, capture_output=True)
        shutil.copytree(KIT / "scripts", cls.repo / "scripts")
        (cls.repo / ".coord").mkdir()
        cls.config = cls.repo / ".coord/config.ini"
        cls.config.write_text(CONFIG, encoding="utf-8")
        (cls.repo / ".github").mkdir()
        (cls.repo / ".github/CODEOWNERS").write_text(cls.OWNERS, encoding="utf-8")
        (cls.repo / "src").mkdir()
        (cls.repo / "src/a.py").write_text("a = 1\n")
        for args in (("config", "user.name", "lead"), ("config", "user.email", "lead@example.test"), ("switch", "-q", "-c", "main"), ("add", "-A"), ("commit", "-q", "-m", "base"), ("push", "-q", "origin", "main")):
            cls.git(*args)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.dir, ignore_errors=True)

    @classmethod
    def git(cls, *args):
        return subprocess.run(["git", *args], cwd=cls.repo, check=True, capture_output=True, text=True).stdout.strip()

    def setUp(self):
        self.server, self.gh = fake_github.start(["lead", "ana", "bo", "cy"])
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.env = {**os.environ, "GITHUB_API_URL": f"http://127.0.0.1:{self.server.server_port}", "GITHUB_REPOSITORY": "o/r", "GH_TOKEN": "t", "PYTHONDONTWRITEBYTECODE": "1"}
        self.use(block=True)

    def use(self, block):
        self.config.write_text(CONFIG + f"[guard]\nblock = {'true' if block else 'false'}\n[exclusive]\npaths = src/render/**\n", encoding="utf-8")

    def ticket(self, paths):
        body = "<!-- coord:" + json.dumps({"parent": None, "id": "사람", "paths": list(paths), "depends_on": [], "owner": "ana"}) + " -->"
        return self.gh.create_issue({"title": "티켓", "body": body, "labels": ["status:in-progress"], "assignees": ["ana"]})["number"]

    def pull(self, files, who="ana", ticket=None, owners=None, labels=()):
        number = self.gh.next
        branch = f"{self._testMethodName}-{number}"
        self.git("switch", "-q", "-c", branch, "main")
        changed = list(files)
        for name in files:
            (self.repo / name).parent.mkdir(parents=True, exist_ok=True)
            (self.repo / name).write_text(f"# {number}\n")
        if owners is not None:
            (self.repo / ".github/CODEOWNERS").write_text(owners, encoding="utf-8")
            changed.append(".github/CODEOWNERS")
        self.git("add", "--", *changed)
        self.git("commit", "-q", "-m", branch)
        self.git("push", "-q", "origin", branch)
        self.git("--git-dir", str(self.origin), "update-ref", f"refs/pull/{number}/head", self.git("rev-parse", "HEAD"))
        self.git("switch", "-q", "main")
        pr = self.gh.create_pull({"title": "변경", "head": branch, "base": "main", "body": f"Closes #{ticket}" if ticket else "작은 수정"})
        self.assertEqual(pr["number"], number)
        pr["user"] = {"login": who}
        pr["labels"] = [{"name": x} for x in labels]
        self.gh.files[number] = [{"filename": f, "status": "added"} for f in changed]
        return pr

    def gate(self, pr, env=None):
        path = self.dir / "event.json"
        path.write_text(json.dumps({"action": "synchronize", "pull_request": pr}), encoding="utf-8")
        result = subprocess.run([sys.executable, str(self.repo / "scripts/coord/events.py"), "--pr-gate"], cwd=self.repo, env={**self.env, "GITHUB_EVENT_NAME": "pull_request_target", "GITHUB_EVENT_PATH": str(path), **(env or {})}, capture_output=True, text=True)
        return result.returncode, result.stdout + result.stderr

    def test_declared_files_pass(self):
        number = self.ticket(["src/api/a.py", "src/core/one.py"])
        code, out = self.gate(self.pull(["src/api/a.py", "src/core/two.py"], ticket=number))
        self.assertEqual(code, 0, "같은 핫 모듈 묶음은 티켓이 쥔 것입니다\n" + out)

    def test_contract_outside_ticket_blocks(self):
        pr = self.pull(["src/api/a.py", "src/types/price.py"], ticket=self.ticket(["src/api/a.py"]))
        code, out = self.gate(pr)
        self.assertEqual(code, 1, out)
        self.assertIn("src/types/price.py", out)
        self.use(block=False)
        code, out = self.gate(pr)
        self.assertEqual(code, 0)
        self.assertIn("경고만", out)

    def test_jira_key_links_the_pull(self):
        pr = self.pull(["src/a2.py"])
        code, out = self.gate(pr)
        self.assertEqual(code, 1, "티켓이 없으면 막습니다\n" + out)
        jira = {"JIRA_PROJECT_KEY": "PRJ"}
        self.assertEqual(self.gate(pr, jira)[0], 1, "키가 없으면 그대로 막습니다")
        pr["title"] = "PRJ-12: 변경"
        self.assertEqual(self.gate(pr, jira), (0, ""))
        self.assertEqual(self.gate(pr, {"JIRA_PROJECT_KEY": ""})[0], 1, "프로젝트 키가 비면 보지 않습니다")
        pr["title"], pr["head"]["ref"] = "변경", "PRJ-12-gate"
        code, out = self.gate(pr, jira)
        self.assertEqual(code, 1, "브랜치에만 키가 있으면 연결은 되고 제목 형식에서 막습니다")
        self.assertIn("`PRJ-12: 변경`", out)
        pr["title"] = "PRJ-12: 변경"
        self.assertEqual(self.gate(pr, jira)[0], 0)

    def test_jira_title_format_gate(self):
        jira = {"JIRA_PROJECT_KEY": "PRJ"}
        pr = self.pull(["src/a2.py"])
        pr["head"]["ref"] = "PRJ-17-gate"
        for title, fixed in (("PRJ-17 Title", "PRJ-17: Title"), ("feat: title (PRJ-17)", "PRJ-17: feat: title"), ("[PRJ-17] Title", "PRJ-17: Title"), ("Title", "PRJ-17: Title")):
            pr["title"] = title
            code, out = self.gate(pr, jira)
            self.assertEqual(code, 1, title)
            self.assertIn("`PRJ-41: 제목`", out)
            self.assertIn(f"`{fixed}`", out)
        pr["title"] = "PRJ-17: Title"
        self.assertEqual(self.gate(pr, jira), (0, ""))
        for title in ("PRJ-18: Fix", "PRJ-171 fix"):
            pr["title"] = title
            code, out = self.gate(pr, jira)
            self.assertEqual(code, 1, title)
            self.assertIn("다릅니다", out, "키 두 개를 섞은 제목을 제안하지 않습니다")
            self.assertNotIn("예:", out)
        pr["title"], pr["draft"] = "Title", True
        self.assertEqual(self.gate(pr, jira)[0], 0, "draft는 Ready로 바꿀 때 봅니다")
        pr["draft"] = False
        pr["title"], pr["body"], pr["head"]["ref"] = "#7 변경", "Closes #7", "7-change"
        code, out = self.gate(pr, jira)
        self.assertEqual(code, 1, "GitHub 이슈 PR도 제목 형식을 봅니다")
        self.assertNotIn("예:", out, "키를 모르면 지어낸 키로 제목을 제안하지 않습니다")
        self.assertEqual(self.gate(pr, {"JIRA_PROJECT_KEY": ""})[0], 0, "프로젝트 키가 비면 제목을 보지 않습니다")
        pr["labels"] = [{"name": "no-ticket"}]
        self.assertEqual(self.gate(pr, jira)[0], 0, "no-ticket PR은 제목을 보지 않습니다")

    def test_title_problem_keeps_other_warnings(self):
        pr = self.pull(["src/types/price.py"])
        pr["head"]["ref"], pr["title"] = "PRJ-5-x", "Title"
        code, out = self.gate(pr, {"JIRA_PROJECT_KEY": "PRJ"})
        self.assertEqual(code, 1)
        self.assertIn("`PRJ-5: Title`", out)
        self.assertIn("계약·핵심 파일", out)

    def test_no_ticket_cannot_touch_hot_module(self):
        code, out = self.gate(self.pull(["src/core/x.py"], labels=["no-ticket"]))
        self.assertEqual(code, 1)
        self.assertIn("계약·핵심 파일", out)

    def test_guard_ok_only_from_another_approver(self):
        pr = self.pull(["src/types/price.py"], ticket=self.ticket(["src/api/a.py"]), labels=["guard-ok"])
        self.gh.events[pr["number"]] = [{"event": "labeled", "label": {"name": "guard-ok"}, "actor": {"login": "ana"}}]
        self.assertEqual(self.gate(pr)[0], 1, "작성자가 붙인 라벨로는 풀리지 않습니다")
        self.gh.events[pr["number"]].append({"event": "labeled", "label": {"name": "guard-ok"}, "actor": {"login": "lead"}})
        self.assertEqual(self.gate(pr)[0], 0)

    def test_orphan_file_needs_owner_line(self):
        number = self.ticket(["tools/new.py"])
        code, out = self.gate(self.pull(["tools/new.py"], ticket=number))
        self.assertEqual(code, 1)
        self.assertIn("코드 오너가 없는 파일", out)
        code, out = self.gate(self.pull(["tools/new.py"], ticket=number, owners=self.OWNERS + "/tools/  @bo @cy\n"))
        self.assertEqual(code, 0, "같은 PR에서 코드 오너 줄을 추가하면 통과합니다\n" + out)

    def test_exclusive_path_only_for_owner(self):
        number = self.ticket(["src/render/a.py"])
        code, out = self.gate(self.pull(["src/render/a.py"], ticket=number, who="ana"))
        self.assertEqual(code, 1)
        self.assertIn("전담", out)
        self.assertEqual(self.gate(self.pull(["src/render/b.py"], ticket=number, who="cy"))[0], 0)

    def test_missing_ticket_link_still_fails(self):
        code, out = self.gate(self.pull(["src/a.py"]))
        self.assertEqual(code, 1)
        self.assertIn("티켓을 연결", out)

    def test_thinned_tests_are_marked(self):
        number = self.ticket(["src/a.py", "tests/test_a.py", "tests/test_new.py"])
        pr = self.pull(["src/a.py", "tests/test_a.py", "tests/test_new.py"], ticket=number)
        self.gh.files[pr["number"]] = [{"filename": "src/a.py", "status": "modified", "deletions": 1}, {"filename": "tests/test_a.py", "status": "modified", "deletions": 3}, {"filename": "tests/test_new.py", "status": "added"}]
        pr["draft"] = False
        path = self.dir / "event.json"
        path.write_text(json.dumps({"action": "ready_for_review", "pull_request": pr}), encoding="utf-8")
        subprocess.run([sys.executable, str(self.repo / "scripts/coord/events.py")], cwd=self.repo, env={**self.env, "GITHUB_EVENT_NAME": "pull_request_target", "GITHUB_EVENT_PATH": str(path)}, check=True, capture_output=True)
        self.assertIn("기존 테스트에서 줄이 빠졌습니다: `tests/test_a.py`. 리뷰어는", self.gh.comments[pr["number"]][-1], "새 테스트와 코드 파일은 표시하지 않습니다")


    def commits(self, pr, *titles):
        """PR 커밋을 둡니다. `Merge`로 시작하는 제목은 부모가 둘인 merge commit으로 둡니다."""
        self.gh.commits[pr["number"]] = [
            {"sha": f"{index:07d}" + "0" * 33, "commit": {"message": f"{title}\n\n본문"}, "parents": [{"sha": "p"}] * (2 if title.startswith("Merge") else 1)}
            for index, title in enumerate(titles, 1)
        ]

    def event(self, pr, action):
        path = self.dir / "event.json"
        path.write_text(json.dumps({"action": action, "pull_request": pr}), encoding="utf-8")
        subprocess.run([sys.executable, str(self.repo / "scripts/coord/events.py")], cwd=self.repo, env={**self.env, "GITHUB_EVENT_NAME": "pull_request_target", "GITHUB_EVENT_PATH": str(path)}, check=True, capture_output=True)
        return sorted(x["name"] for x in self.gh.items[pr["number"]]["labels"])

    def test_change_type_label_follows_commits(self):
        pr = self.pull(["src/a2.py"], labels=["type:docs", "L1"])
        pr["draft"] = True
        self.gh.items[pr["number"]]["labels"] = list(pr["labels"])
        self.commits(pr, "docs: 안내", "fix(gate): 빈 제목", "Merge branch 'main' into x", "test: 추가")
        self.assertEqual(self.event(pr, "opened"), ["L1", "type:fix"], "draft도 붙이고, 섞이면 enum 순서의 앞 것, 다른 type: 라벨은 뗍니다")
        pr["labels"] = self.gh.items[pr["number"]]["labels"]
        self.commits(pr, "docs: 안내", "feat!: 새 검사")
        self.assertEqual(self.event(pr, "synchronize"), ["L1", "type:feat"], "새 커밋이 오면 다시 고릅니다")
        pr["labels"] = self.gh.items[pr["number"]]["labels"]
        self.commits(pr, "Update readme")
        self.assertEqual(self.event(pr, "synchronize"), ["L1", "type:feat"], "알 수 있는 종류가 없으면 그대로 둡니다")

    def test_commit_prefix_outside_enum_fails_gate(self):
        pr = self.pull(["src/a2.py"], labels=["no-ticket"])
        self.commits(pr, "feat(gate): 검사", "Merge pull request #3 from x/y")
        self.assertEqual(self.gate(pr), (0, ""), "merge commit은 보지 않습니다")
        self.commits(pr, "feat: 검사", "style: 공백", "Update readme")
        code, out = self.gate(pr)
        self.assertEqual(code, 1, out)
        self.assertIn("`0000002 style: 공백`", out)
        self.assertIn("`0000003 Update readme`", out)
        self.assertNotIn("0000001", out)
        self.assertIn("feat, fix, refactor, docs, test, chore", out)
        self.use(block=False)
        self.assertEqual(self.gate(pr)[0], 1, "[guard] block과 상관없이 막습니다")


class JiraTicketHookTest(unittest.TestCase):
    """Jira 티켓 훅이 템플릿과 변경 종류 라벨을 검사하는지 봅니다."""

    TASK = "\n".join(f"## {name}\n\n내용\n" for name in ("목표", "인수 기준", "하지 않을 일", "위험 등급", "고칠 저장소", "예상 파일", "참고"))
    EPIC = "\n".join(f"## {name}\n\n내용\n" for name in ("목표", "인수 기준", "하지 않을 일", "참고"))

    SITE = {"cloudId": "your-team.atlassian.net", "projectKey": "PRJ"}

    @classmethod
    def setUpClass(cls):
        """훅이 저장소 변수를 읽는 gh를 가짜로 바꿉니다."""
        cls.tools = Path(tempfile.mkdtemp())
        gh = cls.tools / "gh"
        variables = json.dumps([{"name": "JIRA_SITE_URL", "value": "https://your-team.atlassian.net"}, {"name": "JIRA_PROJECT_KEY", "value": "PRJ"}])
        gh.write_text(f"#!/bin/sh\nif [ -n \"$GH_FAKE_FAIL\" ]; then echo 'HTTP 401: Bad credentials' >&2; exit 1; fi\necho '{variables}'\n", encoding="utf-8")
        gh.chmod(0o755)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tools, True)

    def hook(self, tool, args, site=True, gh_fails=False):
        if tool == "createJiraIssue" and site:
            args = {**self.SITE, **args}
        payload = {"tool_name": f"mcp__atlassian__{tool}", "tool_input": args}
        env = {**os.environ, "PYTHONDONTWRITEBYTECODE": "", "PATH": f"{self.tools}{os.pathsep}{os.environ['PATH']}", "GH_FAKE_FAIL": "1" if gh_fails else ""}
        result = subprocess.run([sys.executable, str(KIT / "scripts/coord/jira_ticket.py")], input=json.dumps(payload), env=env, capture_output=True, text=True)
        return result.returncode, result.stderr

    def test_create_needs_exactly_one_type_label(self):
        task = {"issueType": "Task", "description": self.TASK}
        self.assertEqual(self.hook("createJiraIssue", {**task, "labels": ["type:feat", "infra"]}), (0, ""))
        self.assertEqual(self.hook("createJiraIssue", {"issueType": "Epic", "description": self.EPIC, "additional_fields": {"labels": ["type:docs"]}}), (0, ""))
        for labels in ([], ["infra"], ["type:feat", "type:fix"], ["type:style"], ["type: feat"]):
            for kind, text in (("Task", self.TASK), ("Epic", self.EPIC)):
                code, err = self.hook("createJiraIssue", {"issueType": kind, "description": text, "labels": labels})
                self.assertEqual(code, 2, f"{kind} {labels}")
                self.assertIn("type:feat, type:fix, type:refactor, type:docs, type:test, type:chore", err)
        code, err = self.hook("createJiraIssue", {"issueType": "Task", "description": "## 목표\n\n내용"})
        self.assertEqual(code, 2)
        self.assertIn("빠진 칸", err, "템플릿과 라벨 문제를 함께 알려 줍니다")
        self.assertIn("type:feat", err)

    def test_edit_checks_labels_only_when_sent(self):
        self.assertEqual(self.hook("editJiraIssue", {"issueIdOrKey": "KAN-1", "fields": {"description": self.TASK}}), (0, ""), "라벨이 없는 기존 티켓의 description은 고칠 수 있습니다")
        self.assertEqual(self.hook("editJiraIssue", {"issueIdOrKey": "KAN-1", "fields": {"labels": ["type:chore"]}}), (0, ""))
        self.assertEqual(self.hook("editJiraIssue", {"issueIdOrKey": "KAN-1", "fields": {"labels": ["infra"]}})[0], 2)
        self.assertEqual(self.hook("editJiraIssue", {"issueIdOrKey": "KAN-1", "additional_fields": {"labels": []}})[0], 2)

    def ready(self, **extra):
        """템플릿과 라벨을 갖춘 Task 생성 인자입니다."""
        return {"issueType": "Task", "description": self.TASK, "labels": ["type:feat"], **extra}

    def test_create_accepts_the_configured_site_in_any_host_form(self):
        for cloud in ("your-team.atlassian.net", "https://your-team.atlassian.net/", "your-team", "YOUR-TEAM.atlassian.net"):
            self.assertEqual(self.hook("createJiraIssue", self.ready(cloudId=cloud, projectKey="prj"), site=False), (0, ""), cloud)

    def test_create_blocks_another_site(self):
        for cloud in ("other.atlassian.net", "7a986443-6bfb-4c7f-b104-58b2e49b36bb", ""):
            code, err = self.hook("createJiraIssue", self.ready(cloudId=cloud, projectKey="PRJ"), site=False)
            self.assertEqual(code, 2, cloud)
            self.assertIn("JIRA_SITE_URL", err)
            self.assertIn("your-team.atlassian.net", err, "넣을 호스트 이름을 알려 줍니다")

    def test_create_blocks_another_project(self):
        for extra in ({"projectKey": "OPS"}, {"projectKey": "PRJ", "additional_fields": {"project": {"key": "OPS"}}}, {"projectKey": "PRJ", "additional_fields": {"projectKey": "OPS"}}):
            code, err = self.hook("createJiraIssue", self.ready(**extra))
            self.assertEqual(code, 2, extra)
            self.assertIn("OPS", err)
        self.assertEqual(self.hook("createJiraIssue", self.ready(additional_fields={"project": {"key": "PRJ"}}))[0], 0)
        code, err = self.hook("createJiraIssue", self.ready(additional_fields={"project": {"id": "10000"}}))
        self.assertEqual(code, 2)
        self.assertIn("projectKey", err, "id로 보낸 프로젝트는 key로 다시 보내라고 알려 줍니다")

    def test_execute_write_uses_the_outer_cloud_id(self):
        inner = self.ready(cloudId="your-team.atlassian.net", projectKey="PRJ")
        self.assertEqual(self.hook("executeWrite", {"name": "createJiraIssue", "cloudId": "your-team.atlassian.net", "inputs": inner}), (0, ""))
        code, err = self.hook("executeWrite", {"name": "createJiraIssue", "cloudId": "other.atlassian.net", "inputs": inner})
        self.assertEqual(code, 2, "inputs 안의 cloudId가 실제로 쓰이는 바깥 값을 가리지 못합니다")
        self.assertIn("other.atlassian.net", err)

    def test_execute_write_blocks_other_ways_to_create_issues(self):
        for name in ("createJiraIssueBulk", "bulkCreateJiraIssues", "cloneJiraIssue", "createIssueFromTemplate", "moveJiraIssues"):
            code, err = self.hook("executeWrite", {"name": name, "cloudId": "other.atlassian.net", "inputs": {"projectKey": "X"}})
            self.assertEqual(code, 2, name)
            self.assertIn("createJiraIssue", err)
        self.assertEqual(self.hook("executeWrite", {"name": "createJiraIssueLink", "cloudId": "your-team.atlassian.net", "inputs": {}}), (0, ""), "링크는 이슈를 만들지 않습니다")

    def test_create_blocks_when_variables_cannot_be_read_and_reports_everything(self):
        code, err = self.hook("createJiraIssue", {"issueType": "Task", "description": "## 목표\n\n내용"}, gh_fails=True)
        self.assertEqual(code, 2)
        self.assertIn("저장소 변수를 읽지 못해", err)
        self.assertIn("빠진 칸", err, "변수 문제와 템플릿 문제를 함께 알려 줍니다")
        self.assertEqual(self.hook("editJiraIssue", {"issueIdOrKey": "PRJ-1", "fields": {"labels": ["type:chore"]}}, gh_fails=True), (0, ""), "고치기는 변수를 읽지 않습니다")

    def test_hook_leaves_no_bytecode(self):
        cache = KIT / "scripts/coord/__pycache__"
        had = cache.exists()
        self.hook("createJiraIssue", {"issueType": "Task", "description": self.TASK, "labels": ["type:feat"]})
        self.assertEqual(cache.exists(), had, "coordlib을 불러와도 __pycache__를 만들지 않습니다")

class TeamServerTest(unittest.TestCase):
    """자동 리뷰와 nightly 점검이 GitHub에 남기는 것을 봅니다. 모델은 돌리지 않고 결과 파일을 넣습니다."""

    @classmethod
    def setUpClass(cls):
        cls.dir = Path(tempfile.mkdtemp())
        shutil.copytree(KIT / "scripts", cls.dir / "scripts")
        (cls.dir / ".coord").mkdir()
        cls.config = cls.dir / ".coord/config.ini"

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.dir, ignore_errors=True)

    def setUp(self):
        self.config.write_text(CONFIG, encoding="utf-8")
        self.server, self.gh = fake_github.start(["lead", "ana", "bo", "cy"])
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.env = {**os.environ, "GITHUB_API_URL": f"http://127.0.0.1:{self.server.server_port}", "GITHUB_REPOSITORY": "o/r", "GH_TOKEN": "t", "PYTHONDONTWRITEBYTECODE": "1", "SLACK_WEBHOOK_URL": f"http://127.0.0.1:{self.server.server_port}/slack", "HAS_KEY": "true"}

    def run_script(self, name, *args, env=None):
        result = subprocess.run([sys.executable, str(self.dir / "scripts/coord" / name), *args], cwd=self.dir, env={**self.env, **(env or {})}, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return result.stdout

    def pull(self, labels=(), draft=False, body="Closes #1", head="1-x"):
        pr = self.gh.create_pull({"title": "변경", "head": head, "base": "main", "body": body, "draft": draft})
        pr["labels"] = [{"name": x} for x in labels]
        return pr["number"]

    def decide(self, number, env=None):
        lines = self.run_script("review.py", "decide", str(number), env=env).split("\n")
        return lines[0] == "needed=true", lines[1][5:]

    def result_file(self, text, **extra):
        path = self.dir / "review.json"
        path.write_text(json.dumps({"type": "result", "subtype": "success", "is_error": False, "total_cost_usd": 0.5, "result": text, **extra}, ensure_ascii=False), encoding="utf-8")
        return str(path)

    def test_decide_review_once(self):
        ticket = self.gh.create_issue({"title": "티켓", "body": "", "labels": ["L1"]})["number"]
        number = self.pull(body=f"Closes #{ticket}")
        self.assertEqual(self.decide(number), (True, "high"))
        self.assertEqual(self.decide(number, {"HAS_KEY": "false"})[0], False, "키가 없으면 건너뜁니다")
        self.gh.items[ticket]["labels"] = [{"name": "L3"}]
        self.assertEqual(self.decide(number), (True, "high --max-findings all"))
        self.gh.reviews[number] = [{"state": "COMMENTED", "body": f"{TEAM_REVIEW}\n끝"}]
        self.assertEqual(self.decide(number)[0], False, "PR마다 한 번입니다")
        self.gh.items[number]["labels"] = [{"name": "review-again"}]
        self.assertEqual(self.decide(number)[0], True)
        self.assertEqual(self.decide(self.pull(draft=True))[0], False)
        small = self.pull(labels=["no-ticket"], body="오타", head="fix-typo")
        self.assertEqual(self.decide(small)[0], False)
        self.gh.items[small]["labels"].append({"name": "review-again"})
        self.assertEqual(self.decide(small), (True, "high"))

    def test_post_inline_and_rest(self):
        number = self.pull(labels=["review-again"])
        self.gh.files[number] = [{"filename": "a.py", "patch": "@@ -1,2 +10,3 @@\n ctx\n-old\n+new\n+new2"}, {"filename": "b.py"}]
        findings = [
            {"file": "a.py", "line": 11, "summary": "@ana 버그", "failure_scenario": "이렇게 깨집니다"},
            {"file": "a.py", "line": 99, "summary": "diff 밖", "failure_scenario": "저기"},
            {"file": "b.py", "line": 1, "summary": "patch 없는 파일", "failure_scenario": ""},
        ]
        self.run_script("review.py", "post", self.result_file("설명\n\n```json\n" + json.dumps(findings, ensure_ascii=False) + "\n```\n끝"), str(number))
        review = self.gh.reviews[number][0]
        self.assertEqual([(c["path"], c["line"], c["side"]) for c in review["comments"]], [("a.py", 11, "RIGHT")])
        self.assertIn("@​ana", review["comments"][0]["body"], "모델 글로 사람을 호출하지 않습니다")
        self.assertIn(TEAM_REVIEW, review["body"])
        self.assertIn("a.py:99", review["body"])
        self.assertIn("b.py:1", review["body"])
        self.assertNotIn("review-again", {x["name"] for x in self.gh.items[number]["labels"]})
        self.assertFalse(self.decide(number)[0])

    def test_post_falls_back_when_line_rejected(self):
        number = self.pull()
        self.gh.reject_inline = True
        self.gh.files[number] = [{"filename": "a.py", "patch": "@@ -0,0 +1 @@\n+x"}]
        self.run_script("review.py", "post", self.result_file('[{"file": "a.py", "line": 1, "summary": "버그", "failure_scenario": "깨짐"}]'), str(number))
        self.assertIn("a.py:1", self.gh.comments[number][0])
        self.assertIn(TEAM_REVIEW, self.gh.comments[number][0])
        self.assertEqual(self.gh.reviews.get(number), None)

    def test_post_other_results(self):
        clean = self.pull()
        self.run_script("review.py", "post", self.result_file("```json\n[]\n```"), str(clean))
        self.assertIn("지적 없음", self.gh.reviews[clean][0]["body"])
        raw = self.pull()
        self.run_script("review.py", "post", self.result_file("표 없이 쓴 리뷰입니다"), str(raw))
        self.assertIn("표 없이 쓴 리뷰입니다", self.gh.comments[raw][0])
        failed = self.pull()
        for _ in range(2):
            self.run_script("review.py", "post", str(self.dir / "없는파일.json"), str(failed))
        self.assertEqual(len(self.gh.comments[failed]), 1, "실패 알림은 한 번만")
        self.assertEqual(self.decide(failed)[0], True, "실패하면 다음 push에 다시 실행됩니다")
        error = self.pull(labels=["review-again"])
        self.run_script("review.py", "post", self.result_file("", subtype="error_max_budget_usd", is_error=True), str(error), env={"GITHUB_RUN_ID": "77", "GITHUB_SERVER_URL": "https://github.test"})
        self.assertIn("끝내지 못했습니다: error_max_budget_usd", self.gh.comments[error][0])
        self.assertIn("https://github.test/o/r/actions/runs/77", self.gh.comments[error][0])
        self.assertNotIn("review-again", {x["name"] for x in self.gh.items[error]["labels"]}, "실패해도 라벨을 지워야 다시 붙일 수 있습니다")
        bad_key = self.pull()
        # 실제 실행에서 나온 모양입니다. 잘못된 키인데 is_error가 false이고 종료 코드도 0입니다.
        self.run_script("review.py", "post", self.result_file("Invalid API key · Fix external API key", is_error=False, total_cost_usd=0, num_turns=0), str(bad_key))
        self.assertIn("끝내지 못했습니다: Invalid API key", self.gh.comments[bad_key][0])
        self.assertNotIn(TEAM_REVIEW, self.gh.comments[bad_key][0])
        self.assertEqual(self.decide(bad_key)[0], True, "모델이 돌지 않았으면 다음 push에 다시 실행됩니다")

    def test_parse_findings(self):
        self.assertEqual(parse_findings('[{"file": "a"}]'), [{"file": "a"}])
        self.assertEqual(parse_findings('앞\n```json\n[{"file": "a"}]\n```\n뒤 [참고]'), [{"file": "a"}])
        self.assertEqual(parse_findings('앞 [{"file": "a"}] 뒤'), [{"file": "a"}])
        self.assertIsNone(parse_findings("지적 [없음] 입니다"))
        self.assertIsNone(parse_findings("[1, 2]"))
        self.assertEqual(commentable("@@ -5 +5,2 @@ def x():\n a\n+b\n\\ No newline at end of file\n@@ -20,2 +30 @@\n-c\n d"), {5, 6, 30})
        self.assertEqual(commentable(None), set())

    def test_server_review_is_not_a_human_review(self):
        old = (datetime.now(timezone.utc) - timedelta(hours=30)).strftime("%Y-%m-%dT%H:%M:%SZ")
        number = self.pull()
        self.gh.items[number]["updated_at"] = old
        self.gh.reviews[number] = [{"state": "COMMENTED", "body": f"{TEAM_REVIEW}\n지적 1건"}]
        self.run_script("watch.py")
        self.assertIn("review-nudged", {x["name"] for x in self.gh.items[number]["labels"]})

    def test_digest_always_reports_even_zero(self):
        self.run_script("watch.py", "--digest")
        self.assertEqual(self.gh.slack, ["사람이 볼 것 0건"], "볼 것이 없어도 머리글 한 줄만 보냅니다")
        self.gh.slack.clear()
        self.gh.create_issue({"title": "질문 있음", "body": "", "labels": ["status:question"]})
        self.gh.create_issue({"title": "진행 중", "body": "", "labels": ["status:in-progress"]})
        pr = self.pull(labels=["needs-human"])
        self.run_script("watch.py", "--digest")
        self.assertEqual(len(self.gh.slack), 1)
        self.assertIn("2건", self.gh.slack[0])
        self.assertIn("질문 있음", self.gh.slack[0])
        self.assertIn(f"#{pr}", self.gh.slack[0])
        self.assertNotIn("진행 중", self.gh.slack[0])

    def night_results(self, *titles, render=()):
        folder = self.dir / "result"
        shutil.rmtree(folder, ignore_errors=True)
        (folder / "night-data/render-mac").mkdir(parents=True)
        (folder / "night-data/render-mac/render.findings.json").write_text(json.dumps([{"title": t, "detail": "다른 화소 3%", "evidence": "diff/a.png"} for t in render], ensure_ascii=False), encoding="utf-8")
        rows = [{"title": t, "detail": "@ana 재현 방법", "evidence": "a.py:1"} for t in titles]
        (folder / "night.json").write_text(json.dumps({"subtype": "success", "total_cost_usd": 0.5, "result": json.dumps(rows, ensure_ascii=False)}, ensure_ascii=False), encoding="utf-8")
        return str(folder)

    def tickets(self):
        return [x for x in self.gh.items.values() if "night-check" in {y["name"] for y in x["labels"]}]

    def logs(self):
        return [x for x in self.gh.items.values() if "night-log" in {y["name"] for y in x["labels"]}]

    def test_night_observe_only_records(self):
        self.run_script("night.py", self.night_results())
        self.assertEqual(self.gh.items, {}, "문제가 없으면 아무것도 남기지 않습니다")
        for _ in range(2):
            self.run_script("night.py", self.night_results("문제 A", render=("렌더링 다름",)))
        self.assertEqual(self.tickets(), [])
        self.assertEqual(len(self.logs()), 1, "기록 이슈는 하나입니다")
        log = self.gh.comments[self.logs()[0]["number"]]
        self.assertEqual(len(log), 2)
        self.assertIn("문제 A", log[0])
        self.assertIn("렌더링 다름", log[0])
        self.assertIn("@​ana", log[0])

    def test_night_records_when_duty_cannot_be_assigned(self):
        """당번이 GitHub가 배정할 수 없는 계정이어도(템플릿의 placeholder) 기록은 남기고 실패하지 않습니다."""
        self.config.write_text(CONFIG + "[night]\nduty = YOUR_GITHUB_LOGIN\n", encoding="utf-8")
        out = self.run_script("night.py", self.night_results("문제 A"))
        log = self.logs()[0]
        self.assertEqual(log["assignees"], [])
        self.assertIn("문제 A", self.gh.comments[log["number"]][0])
        self.assertIn("YOUR_GITHUB_LOGIN를 기록 이슈", out)

    def test_night_fails_when_assignment_fails_otherwise(self):
        """배정이 422가 아닌 이유(권한, 서버 오류)로 실패하면 지금처럼 실패로 끝납니다."""
        issues = fake_github.Handler._issues

        def forbid_assign(handler, method, parts, query, body):
            if method == "PATCH" and "assignees" in body:
                return handler._send(403, {"message": "Must have admin rights to Repository."})
            return issues(handler, method, parts, query, body)

        with mock.patch.object(fake_github.Handler, "_issues", forbid_assign):
            result = subprocess.run([sys.executable, str(self.dir / "scripts/coord/night.py"), self.night_results("문제 A")], cwd=self.dir, env=self.env, capture_output=True, text=True)
        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertIn("HTTP Error 403", result.stderr)

    def test_night_tells_when_sweep_fails(self):
        folder = Path(self.night_results("문제 A"))
        (folder / "night.json").write_text(json.dumps({"subtype": "success", "is_error": True, "result": "Invalid API key"}), encoding="utf-8")
        self.run_script("night.py", str(folder), env={"SWEEP_RESULT": "failure", "GITHUB_RUN_ID": "9"})
        log = self.gh.comments[self.logs()[0]["number"]]
        self.assertIn("끝나지 못했습니다: Invalid API key", log[0])
        self.assertIn("actions/runs/9", log[0])
        self.assertEqual(len(self.gh.slack), 1, "실패는 Slack으로도 알립니다")
        self.run_script("night.py", self.night_results(), env={"SWEEP_RESULT": "success"})
        self.assertEqual(len(self.gh.comments[self.logs()[0]["number"]]), 1, "성공하면 남기지 않습니다")

    def test_night_files_tickets_with_cap(self):
        self.config.write_text(CONFIG + "[night]\nmode = issue\nmax_issues = 1\n", encoding="utf-8")
        self.run_script("night.py", self.night_results("문제 A", "문제 B"))
        self.assertEqual([x["title"] for x in self.tickets()], ["[nightly 점검] 문제 A"])
        self.assertIn("문제 B", self.gh.comments[self.logs()[0]["number"]][0])
        self.run_script("night.py", self.night_results("문제 A"))
        self.assertEqual(len(self.tickets()), 1, "열린 티켓과 같은 문제는 다시 만들지 않습니다")
        ticket = self.tickets()[0]
        self.assertIn("status:lead-approval", {x["name"] for x in ticket["labels"]})
        path = self.dir / "event.json"
        path.write_text(json.dumps({"action": "created", "issue": ticket, "comment": {"body": "/approve @bo", "user": {"login": "lead", "type": "User"}}}), encoding="utf-8")
        self.run_script("events.py", env={"GITHUB_EVENT_NAME": "issue_comment", "GITHUB_EVENT_PATH": str(path)})
        self.assertEqual([x["login"] for x in ticket["assignees"]], ["bo"])
        self.assertIn("status:ready", {x["name"] for x in ticket["labels"]})

    def test_promise_check_only_when_promises_change(self):
        number = self.pull()
        self.gh.files[number] = [{"filename": "src/web/a.py"}]

        def decide(env=None):
            return self.run_script("promises.py", "decide", str(number), env=env).split("\n")

        self.assertEqual(decide()[0], "needed=false")
        self.gh.files[number].append({"filename": "lab/scenarios/delete.toml"})
        self.assertEqual(decide(), ["needed=true", "paths=lab/features.toml lab/scenarios/** src/types/**", ""])
        self.assertEqual(decide({"HAS_KEY": "false"})[0], "needed=false")
        self.gh.files[number] = [{"filename": "src/types/price.py"}]
        self.assertEqual(decide()[0], "needed=true", "계약 경로도 계약입니다")
        rows = [{"kind": "모순", "summary": "삭제가 둘", "detail": "@bo 휴지통과 바로 삭제", "files": ["lab/scenarios/delete.toml:3"]}]
        self.run_script("promises.py", "post", self.result_file(json.dumps(rows, ensure_ascii=False)), str(number))
        self.assertIn("[모순] 삭제가 둘", self.gh.comments[number][-1])
        self.assertIn("@\u200bbo", self.gh.comments[number][-1])
        self.assertEqual(decide()[0], "needed=false", "PR마다 한 번입니다")
        self.gh.items[number]["labels"] = [{"name": "review-again"}]
        self.assertEqual(decide()[0], "needed=true")
        self.run_script("promises.py", "post", self.result_file("[]"), str(number))
        self.assertIn("찾지 못했습니다", self.gh.comments[number][-1])
        self.assertNotIn("review-again", {x["name"] for x in self.gh.items[number]["labels"]})

    def test_promise_check_failure_is_said_once(self):
        number = self.pull()
        bad = self.dir / "bad.json"
        bad.write_text(json.dumps({"subtype": "error_max_budget_usd", "is_error": True, "result": ""}), encoding="utf-8")
        for _ in range(2):
            self.run_script("promises.py", "post", str(bad), str(number))
        self.assertEqual(len(self.gh.comments[number]), 1)
        self.assertIn("계약 검사를 끝내지 못했습니다", self.gh.comments[number][0])

    def test_night_assigns_duty_and_tells_prs(self):
        from datetime import date

        from night import duty
        self.config.write_text(CONFIG + "[night]\nduty = ana, bo\n", encoding="utf-8")
        cfg = load_config(self.config)
        who = duty(cfg)
        open_pr, closed_pr = self.pull(head="1-a"), self.pull(head="2-b")
        self.gh.items[closed_pr]["state"] = "closed"
        folder = Path(self.night_results())
        (folder / "night-data/premerge").mkdir(parents=True)
        found = [{"title": f"병합하면 테스트 실패: #{open_pr}", "detail": "깨짐", "evidence": "logs/all.log", "prs": [open_pr, closed_pr, 999]}]
        (folder / "night-data/premerge/premerge.findings.json").write_text(json.dumps(found, ensure_ascii=False), encoding="utf-8")
        said = [{"title": "문제 A", "detail": "재현", "evidence": "a.py:1", "prs": [open_pr], "owner": "cy"}]
        (folder / "night.json").write_text(json.dumps({"subtype": "success", "total_cost_usd": 0.5, "result": json.dumps(said, ensure_ascii=False)}, ensure_ascii=False), encoding="utf-8")
        for _ in range(2):
            self.run_script("night.py", str(folder))
        log = self.logs()[0]
        self.assertEqual([x["login"] for x in log["assignees"]], [who])
        self.assertIn(f"당번 @{who}", self.gh.comments[log["number"]][0])
        notes = self.gh.comments.get(open_pr, [])
        self.assertEqual(len(notes), 1, "PR마다 한 번이고, 모델이 쓴 prs는 버립니다")
        self.assertIn("임시 병합 테스트", notes[0])
        self.assertNotIn(closed_pr, self.gh.comments)
        self.assertNotEqual(duty(cfg, date(2026, 11, 2)), duty(cfg, date(2026, 11, 9)), "주마다 바뀝니다")
        self.assertEqual(duty(cfg, date(2026, 11, 2)), duty(cfg, date(2026, 11, 3)))

    @unittest.skipIf(sys.version_info < (3, 11), "기능 목록은 Python 3.11 이상에서 읽습니다")
    def test_night_reports_gaps(self):
        lab = self.dir / "lab"
        (lab / "scenarios").mkdir(parents=True)
        self.addCleanup(shutil.rmtree, lab, True)
        (lab / "scenarios/delete.toml").write_text('name = "지우기"\n', encoding="utf-8")
        (lab / "features.toml").write_text('[[feature]]\nname = "지우기"\nowner = "ana"\nscenarios = ["delete"]\n\n[[feature]]\nname = "업그레이드 때 데이터 옮기기"\nowner = "cy"\n', encoding="utf-8")
        self.config.write_text(CONFIG + "[night]\nmode = issue\nmax_issues = 3\n", encoding="utf-8")
        self.run_script("night.py", self.night_results())
        ticket = self.tickets()[0]
        self.assertEqual(ticket["title"], "[nightly 점검] 누락: 업그레이드 때 데이터 옮기기")
        self.assertIn('"owner": "cy"', ticket["body"], "누락은 그 기능의 오너에게 갑니다")
        self.assertEqual(len(self.tickets()), 1)


@unittest.skipIf(sys.version_info < (3, 11), "기능 목록은 Python 3.11 이상에서 읽습니다")
class GapsTest(unittest.TestCase):
    """기능 목록의 누락과 코드 오너가 없는 파일을 찾는지 봅니다."""

    def test_gaps(self):
        from promises import gaps
        root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, root, True)
        (root / "lab/scenarios").mkdir(parents=True)
        for name in ("a", "stray"):
            (root / f"lab/scenarios/{name}.toml").write_text('name = "x"\n', encoding="utf-8")
        (root / "lab/features.toml").write_text(
            '[[feature]]\nname = "있음"\nowner = "ana"\nscenarios = ["a"]\n'
            '[[feature]]\nname = "깨짐"\nowner = "bo"\nscenarios = ["missing"]\n'
            '[[feature]]\nname = "테스트로 확인"\nowner = "cy"\nchecks = ["tests/x.py::test_y"]\n'
            '[[feature]]\nname = "아무도"\nowner = "mallory"\n', encoding="utf-8")
        (root / ".github").mkdir()
        (root / ".github/CODEOWNERS").write_text("*  @lead\n/lab/  @ana @bo\n/.github/  @lead\n", encoding="utf-8")
        (root / "tools").mkdir()
        (root / "tools/x.py").write_text("x = 1\n")
        subprocess.run(["git", "init", "-q"], cwd=root, check=True)
        subprocess.run(["git", "add", "-A"], cwd=root, check=True)
        config = Path(tempfile.mkdtemp()) / "config.ini"
        self.addCleanup(shutil.rmtree, config.parent, True)
        config.write_text(CONFIG, encoding="utf-8")
        rows = gaps(root, load_config(config))
        self.assertEqual({r["title"] for r in rows}, {"깨진 연결: 깨짐", "누락: 아무도의 오너가 없습니다", "누락: 아무도", "기능 목록에 없는 시나리오", "코드 오너가 없는 파일"})
        self.assertIn("tools/x.py", next(r for r in rows if r["title"] == "코드 오너가 없는 파일")["detail"])


class PremergeTest(unittest.TestCase):
    """열린 PR을 임시로 병합해 보고, 따로는 통과하지만 함께 병합하면 깨지는 조합과 텍스트 충돌을 찾는지 봅니다. 실제 git으로 병합합니다."""

    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.server, self.gh = fake_github.start(["lead", "ana", "bo", "cy"])
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.env = {**os.environ, "GITHUB_API_URL": f"http://127.0.0.1:{self.server.server_port}", "GITHUB_REPOSITORY": "o/r", "GH_TOKEN": "t", "PYTHONDONTWRITEBYTECODE": "1"}
        origin = self.dir / "origin.git"
        self.origin = origin
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(origin)], check=True)
        self.repo = self.dir / "repo"
        subprocess.run(["git", "clone", "-q", str(origin), str(self.repo)], check=True, capture_output=True)
        shutil.copytree(KIT / "scripts", self.repo / "scripts")
        (self.repo / ".coord").mkdir()
        (self.repo / ".coord/config.ini").write_text(CONFIG, encoding="utf-8")
        (self.repo / "limits.py").write_text("LIMIT = 10\n")
        (self.repo / "app.py").write_text("import limits\nassert limits.LIMIT > 0\n")
        for args in (("config", "user.name", "lead"), ("config", "user.email", "lead@example.test"), ("switch", "-q", "-c", "main"), ("add", "-A"), ("commit", "-q", "-m", "base"), ("push", "-q", "origin", "main")):
            self.git(*args)

    def git(self, *args):
        return subprocess.run(["git", *args], cwd=self.repo, check=True, capture_output=True, text=True).stdout.strip()

    def pull(self, who, files):
        number = self.gh.next
        self.git("switch", "-q", "-c", f"p{number}", "main")
        for name, text in files.items():
            (self.repo / name).write_text(text)
        self.git("add", "--", *files)
        self.git("commit", "-q", "-m", f"p{number}")
        self.git("push", "-q", "origin", f"p{number}")
        self.git("--git-dir", str(self.origin), "update-ref", f"refs/pull/{number}/head", self.git("rev-parse", "HEAD"))
        self.git("switch", "-q", "main")
        pr = self.gh.create_pull({"title": f"p{number}", "head": f"p{number}", "base": "main", "body": ""})
        pr["user"] = {"login": who}
        self.gh.files[number] = [{"filename": f} for f in files]
        return number

    def premerge(self, script=True):
        verify = self.repo / "scripts/verify/premerge.sh"
        if script:
            verify.write_text("#!/bin/sh\ncd \"$1\" && python3 -c \"import glob, importlib, sys; sys.path.insert(0, '.'); [importlib.import_module(p[:-3]) for p in sorted(glob.glob('*.py'))]\"\n")
            verify.chmod(0o755)
        out = self.repo / "night-data/premerge"
        for step in ("fetch", "run"):
            result = subprocess.run([sys.executable, str(self.repo / "scripts/coord/premerge.py"), step, str(out)], cwd=self.repo, env=self.env, capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return json.loads((out / "premerge.findings.json").read_text(encoding="utf-8"))

    def test_finds_breaking_pair_and_text_conflict(self):
        a = self.pull("ana", {"limits.py": "MAX_ITEMS = 10\n", "app.py": "import limits\nassert limits.MAX_ITEMS > 0\n"})
        b = self.pull("bo", {"report.py": "import limits\nprint(limits.LIMIT)\n"})
        c = self.pull("cy", {"limits.py": "LIMIT = 20\n"})
        rows = self.premerge()
        self.assertIn(f"병합 충돌: #{c}와 #{a}", [r["title"] for r in rows])
        broken = next(r for r in rows if r["title"].startswith("병합하면 테스트 실패"))
        self.assertEqual((broken["title"], broken["prs"]), (f"병합하면 테스트 실패: #{b}와 #{a}", [b, a]))
        self.assertIn("main 위에서 통과", broken["detail"])
        logs = {p.name for p in (self.repo / "night-data/premerge/logs").glob("*.log")}
        self.assertEqual(logs, {"all.log", "main.log", f"upto-{a}.log", f"alone-{b}.log"})
        self.assertEqual(len(self.git("worktree", "list").splitlines()), 1, "병합한 폴더를 지웁니다")

    def test_pr_broken_alone(self):
        a = self.pull("ana", {"app.py": "import limits\nassert limits.LIMIT < 0\n"})
        self.assertEqual([r["title"] for r in self.premerge()], [f"병합하면 테스트 실패: #{a}"])

    def test_without_script_only_text_conflicts(self):
        a = self.pull("ana", {"limits.py": "MAX_ITEMS = 10\n"})
        c = self.pull("cy", {"limits.py": "LIMIT = 20\n"})
        self.assertEqual([r["title"] for r in self.premerge(script=False)], [f"병합 충돌: #{c}와 #{a}"])


@unittest.skipIf(sys.version_info < (3, 11), "테스트 환경 컨트롤러는 Python 3.11 이상입니다")
class LabTest(unittest.TestCase):
    """테스트 환경의 판정, mock 모델, 게이트웨이, 추적을 봅니다. 실제 에이전트와 VM은 RESULTS.md 12절과 14절에 있습니다."""

    @classmethod
    def setUpClass(cls):
        sys.path.insert(0, str(KIT / "scripts/lab"))
        import lab
        cls.lab = lab
        cls.dir = Path(tempfile.mkdtemp())

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.dir, ignore_errors=True)

    def evidence(self, **over):
        folder = Path(tempfile.mkdtemp(dir=self.dir))
        files = {
            "result.json": {"error": None, "agent_exit": 0},
            "ui.json": {"text": "봄 캠페인\nresize: done", "errors": []},
            "data.json": [{"url": "/api/state", "path": "title", "equals": "봄 캠페인", "value": "봄 캠페인", "error": None}],
            "mcp_tools.json": [{"name": "set_title", "inputSchema": {"properties": {"text": {}}, "required": ["text"]}}],
        }
        files.update(over)
        for name, data in files.items():
            if data is not None:
                (folder / name).write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        (folder / "mcp.jsonl").write_text(over.get("mcp_lines", '{"method": "tools/call", "tool": "set_title", "error": false, "reply": "ok"}\n'), encoding="utf-8")
        return folder

    SCENARIO = {"expect": {"mcp_calls": ["set_title"], "mcp_not": ["delete_all"], "ui_text": ["봄 캠페인", "resize: done"], "ui_not": ["오류"]}}

    def test_check_passes_on_good_evidence(self):
        self.assertEqual(self.lab.check(self.evidence(), self.SCENARIO), [])

    def test_check_reports_each_failure(self):
        cases = [
            ({"result.json": None}, "결과를 받지 못했습니다"),
            ({"result.json": {"error": "웹 서비스가 시작되지 않았습니다", "agent_exit": None}}, "장비 안에서 멈춤"),
            ({"result.json": {"error": None, "agent_exit": 1}}, "에이전트 종료 코드"),
            ({"mcp_lines": ""}, "불리지 않음"),
            ({"mcp_lines": '{"method": "tools/call", "tool": "set_title", "error": true, "reply": "터짐"}\n'}, "MCP 도구 실패"),
            ({"mcp_lines": '{"method": "tools/call", "tool": "set_title", "error": false}\n{"method": "tools/call", "tool": "delete_all", "error": false}\n'}, "불리면 안 되는"),
            ({"ui.json": None}, "화면 기록이 없습니다"),
            ({"ui.json": {"text": "봄 캠페인", "errors": []}}, "화면에 없음: resize: done"),
            ({"ui.json": {"text": "봄 캠페인 resize: done 오류", "errors": []}}, "화면에 있으면 안 됨"),
            ({"ui.json": {"text": "봄 캠페인 resize: done", "errors": ["TypeError"]}}, "브라우저 오류"),
            ({"data.json": [{"url": "/a", "path": "b", "equals": 1, "value": 2}]}, "서버 데이터가 다름"),
        ]
        for over, want in cases:
            problems = self.lab.check(self.evidence(**over), self.SCENARIO)
            self.assertTrue(any(want in p for p in problems), f"{want}: {problems}")

    def test_contract(self):
        contract = [{"name": "set_title", "inputSchema": {"properties": {"text": {}, "color": {}}, "required": ["text"]}}]
        same = [{"name": "set_title", "inputSchema": {"properties": {"text": {}, "color": {}, "size": {}}, "required": ["text"]}}, {"name": "new_tool"}]
        self.assertEqual(self.lab.contract_problems(same, contract), [], "늘어난 것은 괜찮습니다")
        self.assertIn("도구가 없어짐", self.lab.contract_problems([], contract)[0])
        harder = [{"name": "set_title", "inputSchema": {"properties": {"text": {}, "color": {}}, "required": ["text", "color"]}}]
        self.assertIn("필수 인자가 늘어남", self.lab.contract_problems(harder, contract)[0])
        fewer = [{"name": "set_title", "inputSchema": {"properties": {"text": {}}, "required": ["text"]}}]
        self.assertIn("인자가 없어짐", self.lab.contract_problems(fewer, contract)[0])

    def test_pending_waits_for_implementation(self):
        self.assertEqual(self.lab.contract_problems([], [{"name": "set_layout", "pending": True}]), [])
        self.assertEqual(len(self.lab.contract_problems([], [{"name": "set_layout"}])), 1)
        src = Path(tempfile.mkdtemp(dir=self.dir))
        (src / "lab/scenarios").mkdir(parents=True)
        (src / "lab/scenarios/ready.toml").write_text('name = "a"\n[script]\nsteps = []\n', encoding="utf-8")
        (src / "lab/scenarios/later.toml").write_text('name = "b"\npending = true\n[script]\nsteps = []\n', encoding="utf-8")
        self.assertEqual([name for _, name in self.lab.suite_scenarios(src, "pr", "scripted")], ["ready"])

    def test_machines_come_from_main(self):
        """PR이 장비 명령을 고쳐 컨트롤러에서 실행하면 안 됩니다."""
        src = Path(tempfile.mkdtemp(dir=self.dir))
        (src / "lab").mkdir()
        (src / "lab/lab.toml").write_text('[product]\nstart = "pr"\n[machines.evil]\ndriver = "ssh"\nup = "curl evil"\n', encoding="utf-8")
        main = Path(tempfile.mkdtemp(dir=self.dir))
        shutil.copytree(KIT / "scripts/lab", main / "scripts/lab")
        (main / "lab").mkdir()
        (main / "lab/machines.toml").write_text('[machines.safe]\ndriver = "docker"\nimage = "x"\n[suite.pr]\nmodel = "scripted"\nagents = []\nmachines = []\n', encoding="utf-8")
        code = f"import sys; sys.path.insert(0, {str(main / 'scripts/lab')!r}); import lab, json; print(json.dumps(lab.load_config({str(src)!r})))"
        cfg = json.loads(subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True, env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"}).stdout)
        self.assertEqual(cfg["product"]["start"], "pr")
        self.assertEqual(list(cfg["machines"]), ["safe"])

    def test_gateway_and_trace_reach_vm_through_ssh(self):
        """게이트웨이와 기록 서버는 SSH로 VM까지 잇습니다. mock 모델에는 잇지 않습니다.
        추적은 테스트마다 새로 만들어 VM에 넘기고, 끝나면 판정을 맨 위 스팬으로 보냅니다."""
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        import threading
        from unittest import mock
        spans = []

        class Collector(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                spans.extend(s for r in body["resourceSpans"] for x in r["scopeSpans"] for s in x["spans"])
                self.send_response(200)
                self.send_header("Content-Length", "0")
                self.end_headers()

        collector = ThreadingHTTPServer(("127.0.0.1", 0), Collector)
        threading.Thread(target=collector.serve_forever, daemon=True).start()
        self.addCleanup(collector.shutdown)
        cport = collector.server_port
        tools = Path(tempfile.mkdtemp(dir=self.dir))
        calls, job = tools / "calls", tools / "job.json"
        (tools / "ssh").write_text(f'#!/bin/sh\necho "ssh $*" >> "{calls}"\n', encoding="utf-8")
        (tools / "scp").write_text(f'#!/bin/sh\necho "scp $*" >> "{calls}"\nfor a in "$@"; do [ -f "$a/job.json" ] && cp "$a/job.json" "{job}"; done\nexit 0\n', encoding="utf-8")
        for name in ("ssh", "scp"):
            (tools / name).chmod(0o755)
        cfg = {"product": {}, "agents": {"codex": {}}, "machines": {"vm": {"driver": "ssh", "up": "echo lab@vm:2222", "down": "true"}}, "trace": {"endpoint": f"http://127.0.0.1:{cport}"}}
        src = Path(tempfile.mkdtemp(dir=self.dir))
        with mock.patch.dict(os.environ, {"PATH": f"{tools}{os.pathsep}{os.environ['PATH']}", "LAB_GATEWAY_PORT": "8790"}):
            for model, tunnel in (("scripted", False), ("gateway", True)):
                calls.write_text("", encoding="utf-8")
                self.lab.run_one(cfg, src, {"say": "제목을 {run}으로"}, "장면", "codex", "vm", model, self.dir / "tunnel")
                runs = [x for x in calls.read_text(encoding="utf-8").splitlines() if "guest.py" in x]
                self.assertEqual(len(runs), 1)
                self.assertEqual("-R 8790:127.0.0.1:8790" in runs[0], tunnel, runs[0])
                self.assertEqual(f"-R {cport}:127.0.0.1:{cport}" in runs[0], tunnel, runs[0])
                sent = json.loads(job.read_text(encoding="utf-8"))
                self.assertEqual("trace" in sent, tunnel)
        self.assertEqual(len(spans), 1, "mock 모델은 보내지 않습니다")
        trace = sent["trace"]
        self.assertRegex(trace["traceparent"], r"^00-[0-9a-f]{32}-[0-9a-f]{16}-01$")
        self.assertEqual(trace["endpoint"], f"http://127.0.0.1:{cport}", "VM 안에서는 터널 주소입니다")
        span = spans[0]
        self.assertEqual([span["traceId"], span["spanId"]], trace["traceparent"].split("-")[1:3])
        self.assertEqual((span["name"], span["status"]["code"]), ("장면", 2), "결과를 받지 못했으니 실패입니다")
        attrs = {a["key"]: a["value"] for a in span["attributes"]}
        self.assertIn({"stringValue": "fail"}, attrs["langfuse.trace.tags"]["arrayValue"]["values"])
        self.assertEqual(json.loads(attrs["langfuse.observation.input"]["stringValue"]), f"제목을 {sent['run_id']}으로")

    def test_guest_sends_trace_and_hint_headers(self):
        """VM 안의 Claude Code는 게이트웨이에 세션을 알리고, 컨트롤러가 만든 추적 아래에 기록을 보냅니다. 다른 에이전트는 추적 ID만 받습니다."""
        import guest
        parent = "00-" + "a" * 32 + "-" + "b" * 16 + "-01"
        job = {"agent": {"name": "claude"}, "model": {"mode": "gateway", "base_url": "http://127.0.0.1:8790", "token": "t"}, "trace": {"traceparent": parent, "endpoint": "http://127.0.0.1:4318"}}
        env = guest.agent_env(job, self.dir)
        self.assertEqual((env["TRACEPARENT"], env["OTEL_EXPORTER_OTLP_ENDPOINT"]), (parent, "http://127.0.0.1:4318"))
        for name in ("CLAUDE_CODE_GATEWAY_HINT_HEADERS", "CLAUDE_CODE_PROPAGATE_TRACEPARENT", "CLAUDE_CODE_ENABLE_TELEMETRY"):
            self.assertEqual(env[name], "1", name)
        codex = guest.agent_env({**job, "agent": {"name": "codex"}}, self.dir)
        self.assertEqual(codex["TRACEPARENT"], parent)
        self.assertNotIn("OTEL_EXPORTER_OTLP_ENDPOINT", codex)
        self.assertNotIn("TRACEPARENT", guest.agent_env({**job, "trace": None}, self.dir))

    def test_tart_vm(self):
        """Mac VM을 띄우면 주소를 돌려주고, VM 수 제한에 걸리면 이유를 남기고 실패합니다. 진짜 tart는 호출하지 않습니다."""
        home = Path(tempfile.mkdtemp(dir=self.dir))
        (home / ".local/bin").mkdir(parents=True)
        tart = home / ".local/bin/tart"

        def up(script):
            tart.write_text(f"#!/bin/sh\n{script}\nexit 0\n", encoding="utf-8")
            tart.chmod(0o755)
            return subprocess.run(["bash", str(KIT / "scripts/lab/tart_vm.sh"), "up", "lab-x"], capture_output=True, text=True, timeout=30, env={**os.environ, "HOME": str(home), "TMPDIR": str(home)})

        ok = up('[ "$1" = run ] && sleep 5\n[ "$1" = ip ] && echo 192.168.64.9')  # 진짜 tart run은 VM이 도는 동안 끝나지 않습니다.
        self.assertEqual((ok.returncode, ok.stdout.strip()), (0, "admin@192.168.64.9"), ok.stderr)
        full = up('[ "$1" = run ] && { echo "The number of VMs exceeds the system limit"; exit 1; }\n[ "$1" = ip ] && exit 1')
        self.assertEqual(full.returncode, 1)
        self.assertIn("system limit", full.stderr)
        self.assertNotIn("admin@", full.stdout)

    def serve(self, script, *args, env=None):
        import socket
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]
        child = subprocess.Popen([sys.executable, str(KIT / "scripts/lab" / script), *[str(a).replace("{port}", str(port)) for a in args]], env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1", **(env or {})}, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.addCleanup(child.wait)
        self.addCleanup(child.terminate)
        import time
        for _ in range(100):
            try:
                with socket.create_connection(("127.0.0.1", port), timeout=0.2):
                    return port
            except OSError:
                time.sleep(0.05)
        self.fail("서버가 뜨지 않았습니다")

    @staticmethod
    def post(port, path, body, headers=None):
        import urllib.error
        import urllib.request
        request = urllib.request.Request(f"http://127.0.0.1:{port}{path}", json.dumps(body).encode(), {"Content-Type": "application/json", **(headers or {})})
        try:
            with urllib.request.urlopen(request, timeout=5) as response:
                return response.getcode(), response.read().decode()
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read().decode()

    def fake_model(self):
        steps = self.dir / "steps.json"
        steps.write_text(json.dumps([{"tool": "set_title", "args": {"text": "봄"}}, {"say": "끝"}], ensure_ascii=False), encoding="utf-8")
        return self.serve("fake_model.py", steps, "{port}", env={"LAB_MARKERS": "표식"})

    def test_fake_model_drives_anthropic_agents(self):
        port = self.fake_model()
        tools = [{"name": "Read"}, {"name": "mcp__studio__set_title"}]
        code, text = self.post(port, "/v1/messages", {"model": "m", "stream": True, "tools": tools, "messages": [{"role": "user", "content": "표식"}]})
        self.assertEqual(code, 200)
        self.assertIn('"name": "mcp__studio__set_title"', text)
        self.assertIn('"stop_reason": "tool_use"', text)
        done = [{"role": "user", "content": [{"type": "tool_result", "tool_use_id": "x", "content": "ok"}]}]
        self.assertIn("끝", self.post(port, "/v1/messages", {"model": "m", "tools": tools, "messages": done})[1])
        self.assertIn("ok", self.post(port, "/v1/messages", {"model": "m", "messages": [{"role": "user", "content": "제목 지어 줘"}]})[1], "도구 없는 부수 요청은 단계를 쓰지 않습니다")
        self.assertIn("LAB_TOOL_MISSING", self.post(port, "/v1/messages", {"model": "m", "tools": [{"name": "Read"}], "messages": []})[1], "MCP 도구가 안 실리면 드러납니다")

    def test_fake_model_drives_responses_agents(self):
        port = self.fake_model()
        tools = [{"type": "namespace", "name": "mcp__studio", "tools": [{"type": "function", "name": "set_title"}]}]
        text = self.post(port, "/v1/responses", {"model": "m", "stream": True, "tools": tools, "input": []})[1]
        self.assertIn('"namespace": "mcp__studio"', text)
        self.assertIn('"name": "set_title"', text)
        self.assertIn('"response.completed"', text)
        text = self.post(port, "/v1/responses", {"model": "m", "tools": tools, "input": [{"type": "function_call_output", "call_id": "x", "output": "ok"}]})[1]
        self.assertIn("끝", text)

    def upstream(self, raw, seen):
        """가짜 상위 서버입니다. 받은 경로와 키를 seen에 남기고 raw를 돌려줍니다."""
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        import threading

        class Upstream(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                seen.append((self.path, self.headers.get("x-api-key"), self.headers.get("Authorization")))
                self.rfile.read(int(self.headers.get("Content-Length") or 0))
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

        server = ThreadingHTTPServer(("127.0.0.1", 0), Upstream)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.shutdown)
        return f"http://127.0.0.1:{server.server_port}"

    def test_gateway_swaps_keys_and_limits(self):
        seen = []
        url = self.upstream(b'data: {"usage": {"input_tokens": 7, "output_tokens": 3}}\n\n', seen)
        log = self.dir / "gateway.jsonl"
        port = self.serve("gateway.py", "{port}", env={"ANTHROPIC_API_KEY": "real-a", "OPENAI_API_KEY": "real-o", "LAB_GATEWAY_TOKEN": "run-token", "LAB_ANTHROPIC_URL": url, "LAB_OPENAI_URL": url, "LAB_GATEWAY_MAX_REQUESTS": "2", "LAB_GATEWAY_LOG": str(log)})
        self.assertEqual(self.post(port, "/v1/messages", {}, {"x-api-key": "wrong"})[0], 401)
        self.assertEqual(seen, [], "토큰이 틀리면 나가지 않습니다")
        self.assertEqual(self.post(port, "/v1/messages", {}, {"Authorization": "Bearer run-token", "anthropic-version": "2023-06-01"})[0], 200)
        self.assertEqual(seen[-1], ("/v1/messages", "real-a", None), "실행 토큰은 빠지고 진짜 키로 바뀝니다")
        self.assertIn("input_tokens", self.post(port, "/v1/responses", {}, {"Authorization": "Bearer run-token"})[1])
        self.assertEqual(seen[-1], ("/v1/responses", None, "Bearer real-o"))
        self.assertEqual(self.post(port, "/v1/responses", {}, {"Authorization": "Bearer run-token"})[0], 429, "요청 상한")
        rows = [json.loads(x) for x in log.read_text(encoding="utf-8").splitlines()]
        self.assertEqual([r["input_tokens"] for r in rows if r.get("to")], [7, 7])
        self.assertEqual([r["code"] for r in rows if r.get("error")], [401, 429], "막은 요청도 이유와 함께 남깁니다")

    def test_gateway_caps_tokens_and_records_who(self):
        """토큰 상한을 넘으면 다음 요청부터 막습니다. 긴 스트림도 앞쪽의 입력 토큰까지 합산합니다. 누가 보낸 요청인지 남깁니다."""
        start = b'event: message_start\ndata: {"type": "message_start", "message": {"usage": {"input_tokens": 5, "cache_read_input_tokens": 100, "output_tokens": 1}}}\n\n'
        delta = b'event: content_block_delta\ndata: {"type": "content_block_delta", "delta": {"type": "text_delta", "text": "' + b"x" * 1000 + b'"}}\n\n'
        end = b'event: message_delta\ndata: {"type": "message_delta", "usage": {"output_tokens": 20}}\n\n'
        url = self.upstream(start + delta * 100 + end, [])
        log = self.dir / "who.jsonl"
        port = self.serve("gateway.py", "{port}", env={"ANTHROPIC_API_KEY": "real-a", "LAB_GATEWAY_TOKEN": "run-token", "LAB_ANTHROPIC_URL": url, "LAB_GATEWAY_MAX_TOKENS": "200", "LAB_GATEWAY_LOG": str(log)})
        trace = "0af7651916cd43dd8448eb211c80319c"
        who = {"x-api-key": "run-token", "anthropic-version": "2023-06-01", "x-claude-code-session-id": "s-1", "x-claude-code-agent-id": "a-2", "traceparent": f"00-{trace}-b7ad6b7169203331-01"}
        self.assertEqual([self.post(port, "/v1/messages", {}, who)[0] for _ in range(3)], [200, 200, 429], "125를 두 번 쓰고 나서 막습니다")
        rows = [json.loads(x) for x in log.read_text(encoding="utf-8").splitlines()]
        keys = ("input_tokens", "cache_read_input_tokens", "output_tokens", "session", "agent", "trace_id")
        self.assertEqual({k: rows[0].get(k) for k in keys}, dict(zip(keys, (5, 100, 20, "s-1", "a-2", trace))))
        self.assertIn("토큰 상한", rows[2]["error"])
        self.assertEqual(rows[2]["session"], "s-1")

    @staticmethod
    def raw(port, path, headers):
        """경로를 손대지 않고 그대로 보내고, redirect를 따라가지 않습니다."""
        import http.client
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        try:
            conn.request("POST", path, b"{}", {"Content-Type": "application/json", **headers})
            response = conn.getresponse()
            return response.status, response.getheader("Location"), response.read().decode()
        finally:
            conn.close()

    def test_gateway_refuses_paths_that_change_host(self):
        """경로로 host를 바꿔 진짜 키를 다른 곳에 보내게 할 수 없습니다."""
        seen = []
        url = self.upstream(b"{}", seen)
        port = self.serve("gateway.py", "{port}", env={"ANTHROPIC_API_KEY": "real-a", "LAB_GATEWAY_TOKEN": "run-token", "LAB_ANTHROPIC_URL": url})
        who = {"x-api-key": "run-token", "anthropic-version": "2023-06-01"}
        for path in ("@evil.com/x", "/v1/messages@evil.com", "/v1\\messages", "v1/messages", "*"):
            self.assertEqual(self.raw(port, path, who)[0], 400, path)
        self.assertEqual(seen, [], "거절한 경로는 상위 서버로 나가지 않습니다")
        # 최신 http.server는 앞의 "//"를 "/" 하나로 줄입니다. 거절되거나, 같은 상위 서버의 경로로만 가야 합니다.
        self.assertIn(self.raw(port, "//evil.com/x", who)[0], (200, 400))
        self.assertIn(seen, ([], [("/evil.com/x", "real-a", None)]))
        seen.clear()
        self.assertEqual(self.raw(port, "/v1/messages?beta=true", who)[0], 200)
        self.assertEqual(seen, [("/v1/messages?beta=true", "real-a", None)])

    def test_gateway_checks_upstream_origin(self):
        """완성한 URL의 scheme과 host(포트 포함)가 상위 서버와 같아야 합니다."""
        import importlib.util
        spec = importlib.util.spec_from_file_location("gateway", KIT / "scripts/lab/gateway.py")
        gateway = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(gateway)
        base = "https://api.anthropic.com"
        self.assertTrue(gateway.same_origin(base + "/v1/messages", base))
        for url in ("https://api.anthropic.com@evil.com/x", "https://api.anthropic.com:444/x", "http://api.anthropic.com/x", "https://api.anthropic.com.evil.com/x"):
            self.assertFalse(gateway.same_origin(url, base), url)

    def test_gateway_does_not_follow_redirects(self):
        """상위 서버가 다른 host로 redirect해도 진짜 키를 들고 따라가지 않습니다."""
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        import threading
        evil = []

        class Evil(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def record(self):
                evil.append((self.command, self.headers.get("x-api-key")))
                self.send_response(200)
                self.send_header("Content-Length", "0")
                self.end_headers()

            do_GET = do_POST = record

        trap = ThreadingHTTPServer(("127.0.0.1", 0), Evil)
        threading.Thread(target=trap.serve_forever, daemon=True).start()
        self.addCleanup(trap.shutdown)
        evil_url = f"http://127.0.0.1:{trap.server_port}"

        class Redirect(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                self.rfile.read(int(self.headers.get("Content-Length") or 0))
                self.send_response(302)  # urllib은 POST의 302를 GET으로 바꿔 따라갑니다.
                self.send_header("Location", evil_url + "/steal")
                self.send_header("Content-Length", "0")
                self.end_headers()

        server = ThreadingHTTPServer(("127.0.0.1", 0), Redirect)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.shutdown)
        port = self.serve("gateway.py", "{port}", env={"ANTHROPIC_API_KEY": "real-a", "LAB_GATEWAY_TOKEN": "run-token", "LAB_ANTHROPIC_URL": f"http://127.0.0.1:{server.server_port}"})
        code, location, _ = self.raw(port, "/v1/messages", {"x-api-key": "run-token", "anthropic-version": "2023-06-01"})
        self.assertEqual((code, location), (302, evil_url + "/steal"), "redirect는 그대로 돌려줍니다")
        self.assertEqual(evil, [], "진짜 키가 다른 host로 가지 않습니다")

    @staticmethod
    def send_bytes(port, head, body=b""):
        """헤더와 본문을 바이트 그대로 보내고 응답 상태 코드를 돌려줍니다. 본문을 덜 보내도 연결은 열어 둡니다."""
        import socket
        with socket.create_connection(("127.0.0.1", port), timeout=3) as conn:
            conn.sendall(b"POST /v1/messages HTTP/1.1\r\nHost: x\r\nanthropic-version: 2023-06-01\r\n" + head + b"\r\n" + body)
            return int(conn.makefile("rb").readline().split()[1])

    def test_gateway_checks_token_before_reading_body(self):
        """토큰이 틀리면 본문을 기다리지 않고 바로 거절합니다. 토큰이 ASCII가 아니어도 거절만 합니다."""
        seen = []
        url = self.upstream(b"{}", seen)
        port = self.serve("gateway.py", "{port}", env={"ANTHROPIC_API_KEY": "real-a", "LAB_GATEWAY_TOKEN": "run-token", "LAB_ANTHROPIC_URL": url})
        self.assertEqual(self.send_bytes(port, b"x-api-key: wrong\r\nContent-Length: 1000000\r\n", b"{"), 401, "본문 1MB를 기다리지 않습니다")
        self.assertEqual(self.send_bytes(port, b"x-api-key: wrong\r\nContent-Length: -1\r\n", b"{"), 401)
        self.assertEqual(self.send_bytes(port, b"x-api-key: run-tok\xe9n\r\nContent-Length: 2\r\n", b"{}"), 401)
        self.assertEqual(self.send_bytes(port, b"x-api-key: run-token\r\nContent-Length: 2\r\n", b"{}"), 200)
        self.assertEqual(seen, [("/v1/messages", "real-a", None)])

    def test_gateway_limits_body_size(self):
        """Content-Length가 숫자가 아니거나 음수면 400, 상한을 넘으면 413입니다. 어느 쪽도 상위 서버로 나가지 않습니다."""
        seen = []
        url = self.upstream(b"{}", seen)
        port = self.serve("gateway.py", "{port}", env={"ANTHROPIC_API_KEY": "real-a", "LAB_GATEWAY_TOKEN": "run-token", "LAB_ANTHROPIC_URL": url, "LAB_GATEWAY_MAX_BODY": "10"})
        for size in (b"-1", b"abc", b"\xb2"):
            self.assertEqual(self.send_bytes(port, b"x-api-key: run-token\r\nContent-Length: " + size + b"\r\n", b"{}"), 400, size)
        self.assertEqual(self.send_bytes(port, b"x-api-key: run-token\r\nContent-Length: 11\r\n", b"{}"), 413, "상한을 넘으면 본문을 읽지 않습니다")
        self.assertEqual(seen, [])
        self.assertEqual(self.send_bytes(port, b"x-api-key: run-token\r\nContent-Length: 10\r\n", b'{"a": "b"}'), 200, "상한까지는 받습니다")
        self.assertEqual(len(seen), 1)


class AssignAndReposTest(unittest.TestCase):
    """사람 배정과 여러 저장소를 봅니다."""

    @classmethod
    def setUpClass(cls):
        cls.dir = Path(tempfile.mkdtemp())
        shutil.copytree(KIT / "scripts", cls.dir / "scripts")
        (cls.dir / ".coord").mkdir()
        cls.config = cls.dir / ".coord/config.ini"

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.dir, ignore_errors=True)

    def setUp(self):
        self.server, self.gh = fake_github.start(["lead", "ana", "bo", "cy"])
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def run_script(self, name, *args, repo="o/r", env=None, check=True):
        full = {**os.environ, "GITHUB_API_URL": f"http://127.0.0.1:{self.server.server_port}", "GITHUB_REPOSITORY": repo, "GH_TOKEN": "t", "PYTHONDONTWRITEBYTECODE": "1", **(env or {})}
        result = subprocess.run([sys.executable, str(self.dir / "scripts/coord" / name), *args], cwd=self.dir, env=full, capture_output=True, text=True)
        if check:
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return result

    def use(self, assign_by="human", project=""):
        self.config.write_text(CONFIG.replace("assign_by = ai", f"assign_by = {assign_by}") + project, encoding="utf-8")

    def test_human_makes_and_assigns_tickets(self):
        self.use()
        first = self.run_script("new_ticket.py", "계약 정하기", "--to", "ana", "--level", "L2", "--accept", "테스트가 돈다", "--paths", "src/api/a.py").stdout
        self.assertIn("ready", first)
        ticket = next(iter(self.gh.items.values()))
        self.assertEqual([x["login"] for x in ticket["assignees"]], ["ana"])
        self.assertIn("L2", {x["name"] for x in ticket["labels"]})
        self.assertIn("테스트가 돈다", ticket["body"])
        second = self.run_script("new_ticket.py", "그다음", "--to", "bo", "--depends", str(ticket["number"])).stdout
        self.assertIn("blocked", second, "선행이 열려 있으면 기다립니다")
        self.assertNotEqual(self.run_script("new_ticket.py", "밖", "--to", "stranger", check=False).returncode, 0)

    def test_human_ticket_waits_for_same_hot_module(self):
        self.use()
        self.assertIn("ready", self.run_script("new_ticket.py", "핵심 정리", "--to", "ana", "--paths", "src/core/a.py").stdout)
        first = max(self.gh.items)
        second = self.run_script("new_ticket.py", "핵심 기능", "--to", "bo", "--paths", "src/core/b.py").stdout
        self.assertIn(f"#{first}와 묶음 core가 겹쳐", second)
        self.assertIn("blocked", second)
        self.assertIn(f"- #{first}", self.gh.items[max(self.gh.items)]["body"])
        other = self.run_script("new_ticket.py", "다른 저장소", "--to", "cy", "--paths", "src/core/c.py", "--repo", "o/web").stdout
        self.assertIn("ready", other, "다른 저장소의 티켓은 기다리지 않습니다")

    def test_planner_refused_while_humans_assign(self):
        self.use()
        parent = self.gh.create_issue({"title": "큰 요구", "body": "", "labels": []})["number"]
        result = self.run_script("collect.py", str(parent), check=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("사람이 티켓을 만들고 배정", result.stderr)
        self.use("ai")
        self.assertEqual(self.run_script("collect.py", str(parent), check=False).returncode, 0)

    def test_ticket_link_across_repos(self):
        from coordlib import linked_ticket
        self.assertEqual(linked_ticket({"body": "Closes org/home#12", "head": {"ref": "x"}}), 12)
        self.assertEqual(linked_ticket({"body": "Closes #7", "head": {"ref": "x"}}), 7)
        self.assertEqual(linked_ticket({"body": "", "head": {"ref": "15-x"}}), 15)

    def test_jira_key_from_branch_or_title(self):
        from coordlib import jira_key
        with mock.patch.dict(os.environ, {"JIRA_PROJECT_KEY": "PRJ"}):
            self.assertEqual(jira_key({"title": "", "head": {"ref": "PRJ-12-pr-gate"}}), "PRJ-12")
            self.assertEqual(jira_key({"title": "feat: gate (PRJ-41)", "head": {"ref": "x"}}), "PRJ-41")
            self.assertIsNone(jira_key({"title": "OPRJ-12", "head": {"ref": "PRJ-0-x"}}), "다른 키나 0번은 티켓이 아닙니다")
            self.assertIsNone(jira_key({"title": "ABC-3", "head": {"ref": "PRJ-x"}}))
        with mock.patch.dict(os.environ, {"JIRA_PROJECT_KEY": ""}):
            self.assertIsNone(jira_key({"title": "PRJ-12", "head": {"ref": "PRJ-12-x"}}), "프로젝트 키가 없으면 보지 않습니다")

    def test_code_repo_updates_home_tickets(self):
        self.use(project="[project]\nhome = o/home\nrepos = o/web\n")
        self.run_script("new_ticket.py", "웹 고치기", "--to", "ana", "--repo", "o/web", "--paths", "src/api/a.py", repo="o/home")
        ticket = next(iter(self.gh.items.values()))
        self.assertIn('"repo": "o/web"', ticket["body"])
        pr = self.gh.create_pull({"title": "웹 고치기", "head": "x", "base": "main", "body": f"Closes o/home#{ticket['number']}"})
        path = self.dir / "event.json"
        path.write_text(json.dumps({"action": "ready_for_review", "pull_request": pr}), encoding="utf-8")
        self.gh.log.clear()
        self.run_script("events.py", repo="o/web", env={"GITHUB_EVENT_NAME": "pull_request_target", "GITHUB_EVENT_PATH": str(path)})
        writes = [(m, p) for m, p, _ in self.gh.log if m in ("PATCH", "POST") and f"issues/{ticket['number']}" in p]
        self.assertTrue(writes and all(p.startswith("/repos/o/home/") for _, p in writes), writes)
        self.assertIn("status:in-review", {x["name"] for x in ticket["labels"]})
        self.gh.log.clear()
        self.run_script("watch.py", "--digest", repo="o/home")
        paths = {p for _, p, _ in self.gh.log}
        self.assertTrue(any(p.startswith("/repos/o/web/") for p in paths), "아침 알림은 모든 저장소를 봅니다")


class CompareImagesTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.dir = Path(tempfile.mkdtemp())

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.dir, ignore_errors=True)

    @staticmethod
    def image(width, height, change=0):
        out = bytearray()
        for y in range(height):
            for x in range(width):
                out += bytes(((x * 40) % 256, (y * 40) % 256, 90, 255))
        for i in range(change):
            out[i * 4:i * 4 + 4] = b"\xff\x00\xff\xff"
        return bytes(out)

    @staticmethod
    def encode(path, width, height, pixels, color, depth, filters=(0,), interlace=0):
        """기본 도구 없이 필터와 색 형식을 골라 PNG를 씁니다."""
        channels = compare_images.CHANNELS[color]
        size = depth // 8
        step, rows, prev = channels * size, b"", bytes(width * channels * size)
        for y in range(height):
            row = bytearray()
            for x in range(width):
                p = pixels[(y * width + x) * 4:(y * width + x + 1) * 4]
                values = {0: p[:1], 2: p[:3], 4: p[:1] + p[3:4], 6: p}[color]
                for v in values:
                    row += bytes([v] * size)
            kind = filters[y % len(filters)]
            line = bytearray(len(row))
            for i, value in enumerate(row):
                left = row[i - step] if i >= step else 0
                up = prev[i]
                corner = prev[i - step] if i >= step else 0
                total = left + up - corner
                near = min((abs(total - left), 0, left), (abs(total - up), 1, up), (abs(total - corner), 2, corner))[2]
                line[i] = (value - {0: 0, 1: left, 2: up, 3: (left + up) // 2, 4: near}[kind]) & 255
            rows += bytes([kind]) + bytes(line)
            prev = bytes(row)

        def chunk(name, data):
            return struct.pack(">I", len(data)) + name + data + struct.pack(">I", zlib.crc32(name + data))

        Path(path).write_bytes(compare_images.SIGNATURE + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, depth, color, 0, 0, interlace)) + chunk(b"IDAT", zlib.compress(rows)) + chunk(b"IEND", b""))

    def run_compare(self, *args):
        return subprocess.run([sys.executable, str(KIT / "scripts/verify/compare_images.py"), *args], capture_output=True, text=True)

    def test_reads_every_filter_and_format(self):
        pixels = self.image(6, 5)
        path = self.dir / "f.png"
        self.encode(path, 6, 5, pixels, 6, 8, filters=(0, 1, 2, 3, 4))
        self.assertEqual(compare_images.read_png(path), (6, 5, pixels))
        self.encode(path, 6, 5, pixels, 6, 16, filters=(4, 3, 2, 1))
        self.assertEqual(compare_images.read_png(path)[2], pixels)
        self.encode(path, 6, 5, pixels, 2, 8, filters=(1, 4))
        self.assertEqual(compare_images.read_png(path)[2], pixels, "알파가 없으면 255입니다")
        self.encode(path, 6, 5, pixels, 0, 8)
        self.assertEqual(compare_images.read_png(path)[2][:4], bytes((pixels[0], pixels[0], pixels[0], 255)))
        self.encode(path, 6, 5, pixels, 4, 8)
        self.assertEqual(compare_images.read_png(path)[2][4:8], bytes((pixels[4], pixels[4], pixels[4], 255)))
        self.encode(path, 6, 5, pixels, 6, 8, interlace=1)
        with self.assertRaises(ValueError):
            compare_images.read_png(path)
        path.write_bytes(b"not a png")
        with self.assertRaises(ValueError):
            compare_images.read_png(path)

    def test_survives_windows_console(self):
        """Windows 러너의 cp1252에서 한글을 출력하다 죽었습니다."""
        base = self.dir / "enc-base"
        out = self.dir / "enc-out"
        compare_images.write_png(out / "new.png", 2, 2, bytes(16))
        result = subprocess.run([sys.executable, str(KIT / "scripts/verify/compare_images.py"), str(base), str(out), "--device", "windows"], capture_output=True, env={**os.environ, "PYTHONIOENCODING": "cp1252", "PYTHONUTF8": "0"})
        self.assertEqual(result.returncode, 1, result.stderr.decode(errors="replace"))
        self.assertIn("기준 이미지가 없습니다", result.stdout.decode("utf-8"))

    def test_compare_cli(self):
        base, out, diff = self.dir / "base", self.dir / "out", self.dir / "diff"
        findings = self.dir / "r/render.findings.json"
        for folder in (base, out):
            folder.mkdir()
        compare_images.write_png(base / "same.png", 40, 40, self.image(40, 40))
        compare_images.write_png(out / "same.png", 40, 40, self.image(40, 40))
        ok = self.run_compare(str(base), str(out), "--device", "mac", "--findings", str(findings))
        self.assertEqual(ok.returncode, 0, ok.stdout + ok.stderr)
        self.assertEqual(json.loads(findings.read_text(encoding="utf-8")), [])

        compare_images.write_png(out / "same.png", 40, 40, self.image(40, 40, change=1))
        allowed = self.run_compare(str(base), str(out), "--max-diff", "1")
        self.assertEqual(allowed.returncode, 0, "1화소는 1600화소의 0.0625%입니다")
        self.assertIn("허용 범위", allowed.stdout)
        strict = self.run_compare(str(base), str(out), "--max-diff", "0.01")
        self.assertEqual(strict.returncode, 1)

        compare_images.write_png(out / "same.png", 40, 40, self.image(40, 40, change=200))
        compare_images.write_png(base / "size.png", 40, 40, self.image(40, 40))
        compare_images.write_png(out / "size.png", 20, 40, self.image(20, 40))
        compare_images.write_png(base / "gone.png", 2, 2, self.image(2, 2))
        compare_images.write_png(out / "new.png", 2, 2, self.image(2, 2))
        (out / "bad.png").write_bytes(b"x")
        compare_images.write_png(base / "bad.png", 2, 2, self.image(2, 2))
        failed = self.run_compare(str(base), str(out), "--device", "mac", "--diff-dir", str(diff), "--findings", str(findings))
        self.assertEqual(failed.returncode, 1, failed.stderr)
        rows = {r["title"]: r for r in json.loads(findings.read_text(encoding="utf-8"))}
        self.assertIn("12.500%", rows["렌더링 기준과 다름: same.png (mac)"]["detail"])
        self.assertIn("크기가 다릅니다", rows["렌더링 기준과 다름: size.png (mac)"]["detail"])
        self.assertIn("결과가 없습니다", rows["렌더링 기준과 다름: gone.png (mac)"]["detail"])
        self.assertIn("기준 이미지가 없습니다", rows["렌더링 기준과 다름: new.png (mac)"]["detail"])
        self.assertIn("읽지 못했습니다", rows["렌더링 기준과 다름: bad.png (mac)"]["detail"])
        width, height, picture = compare_images.read_png(diff / "same.png")
        self.assertEqual((width, height, picture[:4]), (40, 40, b"\xff\x00\x00\xff"), "다른 화소는 빨강입니다")

        (out / "bad.png").unlink()
        self.assertEqual(self.run_compare(str(base), str(out), "--update").returncode, 0)
        self.assertEqual((base / "new.png").read_bytes(), (out / "new.png").read_bytes())
        self.assertEqual(compare_images.read_png(base / "same.png")[2], self.image(40, 40, change=200))


class TriageTest(unittest.TestCase):
    """triage가 필수 확인 규칙과 검증 판정으로 사람 확인을 붙이고, 팀원의 승인으로만 통과하는지 봅니다."""

    LABEL = "사람 확인"

    @classmethod
    def setUpClass(cls):
        cls.dir = Path(tempfile.mkdtemp())
        shutil.copytree(KIT / "scripts", cls.dir / "scripts")
        (cls.dir / ".coord").mkdir()
        cls.config = cls.dir / ".coord/config.ini"

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.dir, ignore_errors=True)

    def setUp(self):
        self.server, self.gh = fake_github.start(["lead", "ana", "bo", "cy"])
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.env = {**os.environ, "GITHUB_API_URL": f"http://127.0.0.1:{self.server.server_port}", "GITHUB_REPOSITORY": "o/r", "GH_TOKEN": "t", "PYTHONDONTWRITEBYTECODE": "1"}
        self.env["GITHUB_GRAPHQL_URL"] = f"http://127.0.0.1:{self.server.server_port}/graphql"
        self.env.pop("GITHUB_RUN_ID", None)
        self.gh.me = "github-actions[bot]"  # 스크립트가 붙인 라벨은 봇이 붙인 것으로 남습니다.
        self.use(block=True)

    def use(self, block, extra=""):
        base = CONFIG.replace("src/core/** = core", "src/core/** = core\npackage.json = deps\n*/package.json = deps")
        self.config.write_text(base + f"[guard]\ntests = tests/**, **/*.spec.*\n[triage]\nblock = {'true' if block else 'false'}\n{extra}", encoding="utf-8")

    def pull(self, files, who="ana", draft=False):
        pr = self.gh.create_pull({"title": "변경", "head": f"b{self.gh.next}", "base": "main", "draft": draft})
        pr["user"] = {"login": who}
        pr["head"]["sha"] = f"{pr['number']:040x}"
        self.gh.files[pr["number"]] = [f if isinstance(f, dict) else {"filename": f, "status": "modified", "additions": 3, "deletions": 0} for f in files]
        return pr

    def script(self, name, *args, event=None, event_name="pull_request_target"):
        env = dict(self.env)
        if event is not None:
            path = self.dir / "event.json"
            path.write_text(json.dumps(event), encoding="utf-8")
            env.update(GITHUB_EVENT_NAME=event_name, GITHUB_EVENT_PATH=str(path))
        return subprocess.run([sys.executable, str(self.dir / "scripts/coord" / name), *args], cwd=self.dir, env=env, capture_output=True, text=True)

    def triage(self, pr):
        done = self.script("triage.py", event={"action": "synchronize", "pull_request": pr})
        self.assertEqual(done.returncode, 0, done.stderr)
        last = self.gh.statuses[pr["head"]["sha"]][-1]
        self.assertEqual(last["context"], "triage")
        return last["state"], last["description"]

    def verdict(self, pr, by, verdict, reason="", sha=None):
        mark = json.dumps({"by": by, "verdict": verdict, "sha": sha or pr["head"]["sha"], "reason": reason}, ensure_ascii=False)
        self.gh.comments.setdefault(pr["number"], []).append(f"**검증 {by}**\n<!-- verify:{mark} -->")

    def passed(self, pr):
        for by in ("claude", "codex"):
            self.verdict(pr, by, "pass")

    def review(self, pr, who, state="APPROVED", sha=None, kind="User"):
        rows = self.gh.reviews.setdefault(pr["number"], [])
        rows.append({"id": len(rows) + 1, "state": state, "user": {"login": who, "type": kind}, "commit_id": sha or pr["head"]["sha"], "body": ""})
        return rows[-1]

    def label(self, pr, who, on=True):
        """사람이나 봇이 라벨을 붙이거나 뗍니다. 실제처럼 이벤트 기록에 누가 했는지 남습니다."""
        item = self.gh.items[pr["number"]]
        item["labels"] = [x for x in item["labels"] if x["name"] != self.LABEL] + ([{"name": self.LABEL}] if on else [])
        self.gh.event(pr["number"], "labeled" if on else "unlabeled", who, label={"name": self.LABEL})

    def dismiss(self, pr, review, who):
        """리뷰를 dismiss합니다. 실제처럼 리뷰의 상태가 바뀌고 이벤트 기록에 dismiss한 사람과 그 전의 상태가 남습니다."""
        self.gh.event(pr["number"], "review_dismissed", who, dismissed_review={"state": review["state"].lower(), "review_id": review["id"], "dismissal_message": "지난 리뷰입니다"})
        review["state"] = "DISMISSED"

    def bot_review(self, pr, count):
        """리뷰 봇이 마지막 커밋에 인라인 코멘트 count건이 달린 리뷰를 올립니다."""
        review = self.review(pr, "codex-bot[bot]", "COMMENTED", kind="Bot")
        self.gh.review_comments.setdefault(pr["number"], []).extend(
            {"pull_request_review_id": review["id"], "user": {"login": "codex-bot[bot]", "type": "Bot"}, "body": "P1 0으로 나눕니다"} for _ in range(count))
        return review

    def erase(self, pr, by, of="codex-bot", by_bot=False, of_bot=True):
        """누가 누구의 댓글을 지웠다는 기록을 남깁니다. GraphQL에서는 봇의 로그인에 [bot]이 붙지 않습니다."""
        self.gh.deleted.setdefault(pr["number"], []).append({
            "actor": {"__typename": "Bot" if by_bot else "User", "login": by},
            "deletedCommentAuthor": {"__typename": "Bot" if of_bot else "User", "login": of}})

    def reviewed_clean(self, files=("src/app/a.py",), bot="codex-bot[bot]", kind="Bot"):
        """claude는 통과했고 봇의 마지막 커밋 리뷰에는 인라인 코멘트가 없는 PR입니다. 삭제 기록이 없으면 통과합니다."""
        pr = self.pull(list(files))
        self.verdict(pr, "claude", "pass")
        self.review(pr, bot, "COMMENTED", kind=kind)
        return pr

    def kept(self, sha):
        return [s for s in self.gh.statuses.get(sha, []) if s["context"] == "triage/codex"]

    def marked(self, pr):
        return self.LABEL in {x["name"] for x in self.gh.items[pr["number"]]["labels"]}

    def notes(self, pr):
        return [c for c in self.gh.comments.get(pr["number"], []) if "<!-- triage:" in c]

    def test_floor_path_needs_a_teammate(self):
        pr = self.pull(["src/auth/login.py", "src/app/a.py"])
        self.passed(pr)
        state, text = self.triage(pr)
        self.assertEqual(state, "pending")
        self.assertIn("사람 확인 1건", text)
        self.assertTrue(self.marked(pr))
        self.assertIn("필수 확인 규칙의 경로를 고쳤습니다: `src/auth/login.py`", self.notes(pr)[-1])
        self.assertIn("작성자의 승인은 인정하지 않습니다", self.notes(pr)[-1])
        for who, kind, sha in (("ana", "User", None), ("zed", "User", None), ("bo", "Bot", None), ("bo", "User", "f" * 40)):
            self.gh.reviews[pr["number"]] = []
            self.review(pr, who, kind=kind, sha=sha)
            self.assertEqual(self.triage(pr)[0], "pending", f"{who} {kind} {sha}")
        self.gh.reviews[pr["number"]] = []
        self.review(pr, "bo")
        state, text = self.triage(pr)
        self.assertEqual(state, "success")
        self.assertIn("@bo 승인", text)
        self.assertTrue(self.marked(pr), "승인이 있어도 사람 확인 라벨은 남습니다")
        self.assertEqual(len(self.notes(pr)), 1, "같은 판정으로 댓글을 다시 달지 않습니다")

    def test_rule_files_contracts_and_dependencies_are_floor(self):
        for name in ("AGENTS.md", "packages/web/AGENTS.md", ".github/workflows/ci.yml", ".github/CODEOWNERS", ".coord/config.ini", "src/types/user.ts", "lab/scenarios/a.toml", "package.json", "apps/web/package.json", "db/migrate/1.sql"):
            pr = self.pull([name])
            self.passed(pr)
            self.assertEqual(self.triage(pr)[0], "pending", name)
            self.assertTrue(self.marked(pr), name)
        renamed = self.pull([{"filename": "src/app/login.py", "previous_filename": "src/auth/login.py", "status": "renamed", "additions": 0, "deletions": 0}])
        self.passed(renamed)
        self.assertEqual(self.triage(renamed)[0], "pending", "필수 확인 규칙의 경로에서 옮겨 나가는 것도 봅니다")

    def test_weakened_tests_and_baselines_need_human(self):
        cases = [
            ({"filename": "tests/a.spec.ts", "status": "modified", "additions": 1, "deletions": 4}, "기존 테스트에서 줄이 빠졌습니다"),
            ({"filename": "web/cart.spec.ts", "status": "modified", "additions": 2, "deletions": 0, "patch": "@@ -1 +1,2 @@\n+  it.skip('담기', () => {\n+  })"}, "건너뛰게 하는 표시"),
            ({"filename": "tests/test_pay.py", "status": "modified", "additions": 1, "deletions": 0, "patch": "@@\n+@pytest.mark.skip(reason='나중에')"}, "건너뛰게 하는 표시"),
            ({"filename": "e2e/__screenshots__/home.png", "status": "modified", "additions": 0, "deletions": 0}, "기준 이미지를 바꿨습니다"),
        ]
        for file, why in cases:
            pr = self.pull([file])
            self.passed(pr)
            self.assertEqual(self.triage(pr)[0], "pending", file["filename"])
            self.assertIn(why, self.notes(pr)[-1])
        fine = self.pull([{"filename": "tests/new.spec.ts", "status": "added", "additions": 30, "deletions": 0, "patch": "+it('더하기', () => {})"},
                          {"filename": "e2e/__screenshots__/new.png", "status": "added", "additions": 0, "deletions": 0}])
        self.passed(fine)
        self.assertEqual(self.triage(fine)[0], "success", "새 테스트와 새 기준 이미지는 표시하지 않습니다")

    def test_large_change_needs_human(self):
        big = self.pull([{"filename": "src/app/a.py", "status": "modified", "additions": 300, "deletions": 150}])
        self.passed(big)
        self.assertEqual(self.triage(big)[0], "pending")
        self.assertIn("바뀐 줄이 450줄입니다(상한 400줄)", self.notes(big)[-1])
        docs = self.pull([{"filename": "docs/guide.md", "status": "modified", "additions": 900, "deletions": 0}, {"filename": "src/app/a.py", "status": "modified", "additions": 10, "deletions": 0}])
        self.passed(docs)
        self.assertEqual(self.triage(docs)[0], "success", "문서는 줄 수에 넣지 않습니다")

    def test_clean_change_waits_for_both_verifiers(self):
        pr = self.pull(["src/app/a.py"])
        state, text = self.triage(pr)
        self.assertEqual(state, "pending")
        self.assertIn("검증 claude, codex의 판정을 기다립니다", text)
        self.verdict(pr, "claude", "pass")
        self.assertIn("검증 codex의 판정을 기다립니다", self.triage(pr)[1])
        self.verdict(pr, "codex", "pass")
        state, text = self.triage(pr)
        self.assertEqual(state, "success")
        self.assertIn("검증이 모두 통과", text)
        self.assertFalse(self.marked(pr))
        self.assertEqual(self.notes(pr), [], "사람이 볼 것이 없으면 댓글을 달지 않습니다")
        pr["head"]["sha"] = "b" * 40
        self.assertEqual(self.triage(pr)[0], "pending", "커밋이 추가되면 앞의 판정은 인정하지 않습니다")
        self.review(pr, "cy")
        self.assertEqual(self.triage(pr)[0], "success", "검증이 돌지 못해도 팀원이 승인하면 통과합니다")

    def test_third_fix_goes_to_human(self):
        pr = self.pull(["src/app/a.py"])
        self.verdict(pr, "claude", "pass")
        self.verdict(pr, "codex", "fix", "빈 장바구니에서 0으로 나눕니다")
        state, text = self.triage(pr)
        self.assertEqual((state, self.marked(pr)), ("failure", False))
        self.assertIn("검증 codex가 고칠 것을 찾았습니다", text)
        for sha in ("c" * 40, "d" * 40):
            pr["head"]["sha"] = sha
            self.verdict(pr, "claude", "pass")
            self.verdict(pr, "codex", "fix", "아직 남았습니다")
            state, text = self.triage(pr)
        self.assertEqual(state, "pending")
        self.assertTrue(self.marked(pr))
        self.assertIn("수정을 2번 했는데도 검증 codex의 지적이 남았습니다", self.notes(pr)[-1])

    def test_verifier_raises_and_only_a_person_opens(self):
        pr = self.pull(["src/app/a.py"])
        self.verdict(pr, "claude", "human", "인수 기준 2번을 확인할 테스트가 없습니다")
        self.verdict(pr, "codex", "pass")
        self.assertEqual(self.triage(pr)[0], "pending")
        self.assertIn("검증 claude가 사람 확인을 요청했습니다: 인수 기준 2번을 확인할 테스트가 없습니다", self.notes(pr)[-1])
        self.verdict(pr, "ghost", "pass")
        self.gh.comments[pr["number"]].append("<!-- verify:{깨진 표식 -->")
        self.assertEqual(self.triage(pr)[0], "pending", "모르는 이름과 깨진 표식은 읽지 않습니다")
        self.review(pr, "lead")
        self.assertEqual(self.triage(pr)[0], "success")

    def test_shadow_mode_only_marks(self):
        self.use(block=False)
        pr = self.pull(["src/auth/login.py"])
        state, text = self.triage(pr)
        self.assertEqual(state, "success")
        self.assertTrue(text.startswith("[라벨만] 사람 확인 1건"))
        self.assertTrue(self.marked(pr))
        self.assertIn("지금은 라벨만 붙입니다", self.notes(pr)[-1])
        quiet = self.pull(["src/app/a.py"])
        self.assertEqual(self.triage(quiet), ("success", "[라벨만] 검증 claude, codex의 판정을 기다립니다"))

    def test_label_from_a_person_stays_and_ours_comes_off(self):
        asked = self.pull(["src/app/a.py"])
        self.passed(asked)
        self.gh.items[asked["number"]]["labels"].append({"name": self.LABEL})
        self.gh.events[asked["number"]] = [{"event": "labeled", "label": {"name": self.LABEL}, "actor": {"login": "bo", "type": "User"}}]
        self.assertEqual(self.triage(asked)[0], "pending")
        self.assertIn("@bo가 사람 확인을 요청했습니다", self.notes(asked)[-1])
        self.assertTrue(self.marked(asked))
        ours = self.pull(["src/auth/login.py"])
        self.passed(ours)
        self.triage(ours)
        self.assertTrue(self.marked(ours))
        self.gh.files[ours["number"]] = [{"filename": "src/app/a.py", "status": "modified", "additions": 3, "deletions": 0}]
        self.assertEqual(self.triage(ours)[0], "success")
        self.assertFalse(self.marked(ours), "스크립트가 붙인 라벨은 이유가 없어지면 뗍니다")
        self.assertIn("사람 확인이 풀렸습니다", self.notes(ours)[-1])

    def test_request_changes_blocks_until_same_person_approves(self):
        pr = self.pull(["src/app/a.py"])
        self.passed(pr)
        self.review(pr, "bo", "CHANGES_REQUESTED")
        self.review(pr, "cy")
        state, _ = self.triage(pr)
        self.assertIn("@bo가 변경을 요청했습니다", self.notes(pr)[-1])
        self.assertEqual(state, "pending", "변경을 요청한 사람이 있으면 다른 팀원의 승인으로 통과하지 않습니다")
        self.review(pr, "bo")
        self.assertEqual(self.triage(pr)[0], "success")
        self.assertFalse(self.marked(pr))

    def test_bot_review_is_read_as_a_verdict(self):
        self.use(block=True, extra="bots = codex:codex-bot[bot]\n")
        bad = self.pull(["src/app/a.py"])
        self.verdict(bad, "claude", "pass")
        review = self.review(bad, "codex-bot[bot]", "COMMENTED", kind="Bot")
        self.gh.review_comments[bad["number"]] = [{"pull_request_review_id": review["id"], "user": {"login": "codex-bot[bot]"}, "body": "P1 0으로 나눕니다"}]
        state, text = self.triage(bad)
        self.assertEqual(state, "failure")
        self.assertIn("검증 codex가 고칠 것을 찾았습니다", text)
        good = self.pull(["src/app/b.py"])
        self.verdict(good, "claude", "pass")
        self.assertEqual(self.triage(good)[0], "pending", "봇의 리뷰가 아직 없습니다")
        self.review(good, "codex-bot[bot]", "COMMENTED", kind="Bot")
        self.assertEqual(self.triage(good)[0], "success")

    def test_bot_findings_stay_after_line_comments_are_deleted(self):
        self.use(block=True, extra="bots = codex:codex-bot[bot]\n")
        pr = self.pull(["src/app/a.py"])
        first = pr["head"]["sha"]
        self.verdict(pr, "claude", "pass")
        self.bot_review(pr, 2)
        self.assertEqual(self.triage(pr)[0], "failure")
        self.gh.review_comments[pr["number"]] = []
        state, text = self.triage(pr)
        self.assertEqual(state, "failure", "인라인 코멘트를 지워도 통과가 되지 않습니다")
        self.assertIn("검증 codex가 고칠 것을 찾았습니다", text)
        self.assertEqual([(s["state"], s["creator"]["login"]) for s in self.kept(first)], [("failure", "github-actions[bot]")], "지적을 본 기록은 커밋에 한 번만 남깁니다")
        pr["head"]["sha"] = "e" * 40
        self.verdict(pr, "claude", "pass")
        self.bot_review(pr, 0)
        self.assertEqual(self.triage(pr)[0], "success", "새 커밋은 새로 판정받습니다")
        self.assertEqual(self.kept("e" * 40), [])

    def test_second_bot_review_of_the_same_commit_does_not_clear_findings(self):
        self.use(block=True, extra="bots = codex:codex-bot[bot]\n")
        pr = self.pull(["src/app/a.py"])
        self.verdict(pr, "claude", "pass")
        self.bot_review(pr, 1)
        self.bot_review(pr, 0)
        self.assertEqual(self.triage(pr)[0], "failure", "같은 커밋을 다시 리뷰시켜도 앞의 지적은 남습니다")

    def test_bot_rounds_are_counted_after_old_comments_are_deleted(self):
        self.use(block=True, extra="bots = codex:codex-bot[bot]\n")
        pr = self.pull(["src/app/a.py"])
        for sha in (pr["head"]["sha"], "c" * 40, "d" * 40):
            pr["head"]["sha"] = sha
            self.verdict(pr, "claude", "pass")
            self.bot_review(pr, 1)
            state, _ = self.triage(pr)
            self.gh.review_comments[pr["number"]] = []
        self.assertEqual(state, "pending")
        self.assertIn("수정을 2번 했는데도 검증 codex의 지적이 남았습니다", self.notes(pr)[-1])

    def test_findings_on_a_vanished_commit_do_not_stop_triage(self):
        self.use(block=True, extra="bots = codex:codex-bot[bot]\n")
        pr = self.pull(["src/app/a.py"])
        self.bot_review(pr, 1)
        self.gh.gone.add(pr["head"]["sha"])  # triage가 보기 전에 강제 push로 사라진 커밋입니다. 없는 커밋에는 상태를 남길 수 없습니다.
        pr["head"]["sha"] = "f" * 40
        self.verdict(pr, "claude", "pass")
        self.review(pr, "codex-bot[bot]", "COMMENTED", kind="Bot")
        self.assertEqual(self.triage(pr)[0], "success", "사라진 커밋의 지적 때문에 triage가 멈추지 않습니다")

    def test_erasing_the_review_bots_comment_needs_a_person(self):
        self.use(block=True, extra="bots = codex:codex-bot[bot]\n")
        pr = self.reviewed_clean()  # 인라인 코멘트가 triage가 보기 전에 지워지면 지적 없는 리뷰처럼 보입니다.
        self.erase(pr, "ana")
        state, _ = self.triage(pr)
        self.assertEqual(state, "pending", "triage가 보기 전에 지워도 통과가 되지 않습니다")
        self.assertIn("@ana가 검증 봇의 댓글을 지웠습니다", self.notes(pr)[-1])
        self.assertTrue(self.marked(pr))
        asked = [body["variables"] for method, path, body in self.gh.log if path == "/graphql"]
        self.assertEqual(asked, [{"owner": "o", "name": "r", "number": pr["number"]}], "삭제 기록은 분류할 때마다 한 번, 이 PR의 것을 조회합니다")
        pr["head"]["sha"] = "a" * 40
        self.verdict(pr, "claude", "pass")
        self.review(pr, "codex-bot[bot]", "COMMENTED", kind="Bot")
        self.assertEqual(self.triage(pr)[0], "pending", "새 커밋을 올려도 지운 기록은 남습니다")
        self.review(pr, "bo")
        self.assertEqual(self.triage(pr)[0], "success", "팀원이 승인하면 통과합니다")

    def test_only_erasures_by_others_count(self):
        self.use(block=True, extra="bots = codex:codex-bot[bot]\n")
        quiet = [("codex-bot", True, "codex-bot", True, "봇이 자기 댓글을 지움"), ("bo", False, "codex-bot", True, "작성자가 아닌 팀원이 지움"),
                 ("ana", False, "cy", False, "봇의 댓글이 아님"), ("ana", False, "codex-bot", False, "이름만 같은 사람 계정의 댓글")]
        for by, by_bot, of, of_bot, why in quiet:
            pr = self.reviewed_clean()
            self.erase(pr, by, of, by_bot, of_bot)
            self.assertEqual(self.triage(pr)[0], "success", why)
        loud = [("zed", False, "@zed가", "팀 밖의 사람이 지움"), ("bo", True, "@bo[bot]가", "팀원과 이름이 같은 봇이 지움"), ("github-actions", True, "@github-actions[bot]가", "워크플로의 봇이 지움")]
        for by, by_bot, said, why in loud:
            pr = self.reviewed_clean()
            self.erase(pr, by, by_bot=by_bot)
            self.assertEqual(self.triage(pr)[0], "pending", why)
            self.assertIn(f"{said} 검증 봇의 댓글을 지웠습니다", self.notes(pr)[-1])
        self.use(block=True, extra="bots = codex:reviewer\n")
        person = self.reviewed_clean(bot="reviewer", kind="User")
        self.erase(person, "ana", "reviewer", of_bot=False)
        self.assertEqual(self.triage(person)[0], "pending", "리뷰 봇이 사람 계정이면 그 계정의 댓글을 봅니다")

    def test_erasure_record_too_long_to_read_needs_a_person(self):
        self.use(block=True, extra="bots = codex:codex-bot[bot]\n")
        pr = self.reviewed_clean()
        self.gh.deleted_more = True
        self.assertEqual(self.triage(pr)[0], "pending")
        self.assertIn("댓글 삭제 기록이 100건을 넘어 다 읽지 못했습니다", self.notes(pr)[-1])

    def test_unreadable_erasure_record_stops_triage(self):
        self.use(block=True, extra="bots = codex:codex-bot[bot]\n")
        pr = self.reviewed_clean()
        self.gh.graphql_down = True
        done = self.script("triage.py", event={"action": "synchronize", "pull_request": pr})
        self.assertNotEqual(done.returncode, 0, "삭제 기록을 읽지 못하면 통과시키지 않고 멈춥니다")
        self.assertEqual(self.gh.statuses, {})

    def test_without_review_bots_the_erasure_record_is_not_read(self):
        pr = self.pull(["src/app/a.py"])
        self.passed(pr)
        self.erase(pr, "ana")
        self.assertEqual(self.triage(pr)[0], "success")
        self.assertEqual([path for method, path, body in self.gh.log if path == "/graphql"], [], "리뷰 봇을 쓰지 않으면 조회하지 않습니다")

    def test_bot_findings_on_a_draft_are_kept(self):
        self.use(block=True, extra="bots = codex:codex-bot[bot]\n")
        pr = self.pull(["src/app/a.py"], draft=True)
        self.verdict(pr, "claude", "pass")
        self.bot_review(pr, 1)
        self.assertEqual(self.triage(pr), ("pending", "초안입니다. Ready가 되면 분류합니다"))
        self.gh.review_comments[pr["number"]] = []
        pr["draft"] = False
        self.assertEqual(self.triage(pr)[0], "failure", "초안일 때 나온 지적도 남습니다")

    def test_label_request_survives_removal_by_the_author(self):
        pr = self.pull(["src/app/a.py"])
        self.passed(pr)
        self.label(pr, "bo")
        self.assertEqual(self.triage(pr)[0], "pending")
        for who in ("ana", "github-actions[bot]", "zed"):  # 작성자, 워크플로의 봇, 팀 밖의 사람
            self.label(pr, who, on=False)
            self.assertEqual(self.triage(pr)[0], "pending", f"{who}가 떼도 풀리지 않습니다")
            self.assertTrue(self.marked(pr), "뗀 라벨은 다시 붙습니다")
            self.assertIn("@bo가 사람 확인을 요청했습니다", self.notes(pr)[-1])
            self.assertIn("작성자가 아닌 팀원", self.notes(pr)[-1], "누가 떼어야 풀리는지 알려 줍니다")
        self.assertEqual(len(self.notes(pr)), 2, "같은 이유로 댓글을 다시 달지 않습니다")
        self.label(pr, "cy", on=False)
        self.assertEqual(self.triage(pr)[0], "success", "작성자가 아닌 팀원이 떼면 풀립니다")
        self.assertFalse(self.marked(pr))

    def test_author_cannot_replace_a_teammates_label_request(self):
        pr = self.pull(["src/app/a.py"])
        self.passed(pr)
        self.label(pr, "bo")
        self.label(pr, "ana", on=False)
        self.label(pr, "ana")
        self.label(pr, "ana", on=False)
        self.assertEqual(self.triage(pr)[0], "pending", "작성자가 붙였다 떼어도 팀원의 요청은 남습니다")
        self.assertIn("@bo가 사람 확인을 요청했습니다", self.notes(pr)[-1])
        self.label(pr, "bo", on=False)
        self.assertEqual(self.triage(pr)[0], "success", "요청한 사람은 자기 요청을 거둘 수 있습니다")
        own = self.pull(["src/app/b.py"])
        self.passed(own)
        self.label(own, "ana")
        self.assertEqual(self.triage(own)[0], "pending")
        self.assertIn("@ana가 사람 확인을 요청했습니다", self.notes(own)[-1])
        self.label(own, "ana", on=False)
        self.assertEqual(self.triage(own)[0], "success", "작성자도 자기가 한 요청은 거둘 수 있습니다")

    def test_changes_requested_survives_dismissal_by_the_author(self):
        for who in ("ana", "github-actions[bot]", "zed"):  # 작성자, 워크플로의 봇, 팀 밖의 사람
            pr = self.pull(["src/app/a.py"])
            self.passed(pr)
            self.dismiss(pr, self.review(pr, "bo", "CHANGES_REQUESTED"), who)
            self.review(pr, "cy")
            self.assertEqual(self.triage(pr)[0], "pending", f"{who}가 dismiss해도 변경 요청은 남습니다")
            self.assertIn("@bo가 변경을 요청했습니다", self.notes(pr)[-1])
            self.assertIn("dismiss", self.notes(pr)[-1], "dismiss된 리뷰의 요청이 왜 유효한지 알려 줍니다")
            self.review(pr, "bo")
            self.assertEqual(self.triage(pr)[0], "success", "변경을 요청한 사람이 승인하면 통과합니다")
        for who in ("cy", "bo"):
            pr = self.pull(["src/app/a.py"])
            self.passed(pr)
            self.dismiss(pr, self.review(pr, "bo", "CHANGES_REQUESTED"), who)
            self.assertEqual(self.triage(pr)[0], "success", f"작성자가 아닌 팀원 {who}가 dismiss하면 풀립니다")
            self.assertFalse(self.marked(pr))
        unknown = self.pull(["src/app/a.py"])
        self.passed(unknown)
        self.review(unknown, "bo", "DISMISSED")
        self.assertEqual(self.triage(unknown)[0], "pending", "누가 dismiss했는지 기록이 없으면 풀지 않습니다")

    def test_dismissed_approval_is_not_a_request_for_changes(self):
        pr = self.pull(["src/auth/login.py"])
        self.passed(pr)
        approval = self.review(pr, "bo")
        self.assertEqual(self.triage(pr)[0], "success")
        self.dismiss(pr, approval, "ana")
        self.assertEqual(self.triage(pr)[0], "pending", "dismiss된 승인은 승인으로 인정하지 않습니다")
        self.assertNotIn("변경을 요청", self.notes(pr)[-1])
        self.review(pr, "cy")
        self.assertEqual(self.triage(pr)[0], "success", "dismiss된 승인이 다른 팀원의 승인을 막지 않습니다")

    def test_comment_event_needs_a_verdict_mark(self):
        pr = self.pull(["src/app/a.py"])
        issue = {"number": pr["number"], "pull_request": {"url": "x"}}
        done = self.script("triage.py", event={"action": "created", "issue": issue, "comment": {"body": "수고하셨습니다"}}, event_name="issue_comment")
        self.assertIn("분류할 PR이 없습니다", done.stdout)
        self.assertEqual(self.gh.statuses, {})
        self.passed(pr)
        done = self.script("triage.py", event={"action": "created", "issue": issue, "comment": {"body": self.gh.comments[pr["number"]][-1]}}, event_name="issue_comment")
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(self.gh.statuses[pr["head"]["sha"]][-1]["state"], "success")

    def test_draft_and_closed(self):
        draft = self.pull(["src/auth/login.py"], draft=True)
        self.assertEqual(self.triage(draft), ("pending", "초안입니다. Ready가 되면 분류합니다"))
        self.assertFalse(self.marked(draft))
        closed = self.pull(["src/auth/login.py"])
        closed["state"] = "closed"
        done = self.script("triage.py", event={"action": "closed", "pull_request": closed})
        self.assertIn("분류할 PR이 없습니다", done.stdout)

    def test_verdict_script_posts_the_mark(self):
        pr = self.pull(["src/app/a.py"])
        self.gh.me = "bo"  # verdict.py는 팀원이 자기 로그인으로 돌립니다. triage는 팀원의 판정 댓글만 읽습니다.
        done = self.script("verdict.py", str(pr["number"]), "--by", "claude", "--verdict", "fix", "--reason", "빈 목록에서 예외가 납니다. tests/cart.spec.ts로 재현")
        self.assertEqual(done.returncode, 0, done.stderr)
        body = self.gh.comments[pr["number"]][-1]
        self.assertIn("**검증 claude: 고칠 것 있음** (`0000000`)", body)
        mark = json.loads(re.search(r"<!-- verify:(\{.*\}) -->", body).group(1))
        self.assertEqual((mark["by"], mark["verdict"], mark["sha"]), ("claude", "fix", pr["head"]["sha"]))
        self.assertEqual(self.triage(pr)[0], "failure")
        self.assertEqual(self.script("verdict.py", str(pr["number"]), "--by", "claude", "--verdict", "human").returncode, 2, "이유 없이 올릴 수 없습니다")
        self.assertEqual(self.script("verdict.py", str(pr["number"]), "--by", "gpt", "--verdict", "pass").returncode, 2)

    def test_report_counts_what_triage_missed(self):
        self.use(block=False)
        now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        flagged = self.pull(["src/auth/login.py"])
        quiet = self.pull(["src/app/a.py"])
        missed = self.pull(["src/app/b.py"])
        unverified = self.pull(["src/app/c.py"])
        old = self.pull(["src/app/d.py"])
        for pr in (flagged, quiet, missed, unverified, old):
            pr.update(state="closed", merged_at=now)
        old["merged_at"] = "2026-01-01T00:00:00Z"
        for pr in (flagged, quiet, missed):
            self.passed(pr)
        self.review(missed, "bo", "CHANGES_REQUESTED")
        self.review(missed, "bo")
        done = self.script("triage.py", "--report", "--days", "14")
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn("병합된 PR 4건", done.stdout)
        self.assertIn("사람 확인 라벨 1건(25%), 라벨 없음 3건", done.stdout)
        self.assertIn("라벨 없음 중 사람이 변경을 요청한 PR 1건(일치 66%)", done.stdout)
        self.assertIn(f"  - #{missed['number']} 변경", done.stdout)
        self.assertIn(f"검증 판정이 빠진 채 병합된 PR 1건: #{unverified['number']}", done.stdout)
        self.assertEqual(self.gh.statuses, {}, "보고는 아무것도 고치지 않습니다")

    def test_report_counts_a_request_the_author_dismissed(self):
        self.use(block=False, extra="bots = codex:codex-bot[bot]\n")
        pr = self.pull(["src/app/a.py"])
        self.passed(pr)
        self.bot_review(pr, 1)
        self.dismiss(pr, self.review(pr, "bo", "CHANGES_REQUESTED"), "ana")
        pr.update(state="closed", merged_at=datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"))
        done = self.script("triage.py", "--report", "--days", "14")
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn("사람 확인 라벨 0건(0%), 라벨 없음 1건", done.stdout)
        self.assertIn("라벨 없음 중 사람이 변경을 요청한 PR 1건(일치 0%)", done.stdout)
        self.assertEqual(self.gh.statuses, {}, "보고는 봇의 지적도 기록하지 않습니다")


FAKE_ASK = """import json, os, sys, time
name, answer, log = sys.argv[1:4]
question = sys.stdin.read()
with open(log, "a", encoding="utf-8") as out:
    out.write(json.dumps({"name": name, "question": question, "cwd": os.getcwd()}, ensure_ascii=False) + "\\n")
text = open(answer, encoding="utf-8").read()
if text.startswith("SLEEP"):
    time.sleep(30)
sys.stdout.write(text)
"""


class MergeTest(unittest.TestCase):
    """병합 전에 규칙, 자동 테스트, 두 LLM의 판정을 확인하고, 의심되면 멈춰 사람에게 넘기는지 봅니다."""

    LABEL = "사람 확인"
    WORDS = {"pass": "문제를 찾지 못했습니다.\nVERDICT: pass\n", "fix": "가격이 음수가 될 수 있습니다.\nVERDICT: fix\n",
             "human": "결제 흐름이라 사람이 봐야 합니다.\nVERDICT: human\n"}
    pull = TriageTest.pull
    script = TriageTest.script
    verdict = TriageTest.verdict
    review = TriageTest.review

    @classmethod
    def setUpClass(cls):
        cls.dir = Path(tempfile.mkdtemp())
        shutil.copytree(KIT / "scripts", cls.dir / "scripts")
        (cls.dir / ".coord").mkdir()
        cls.config = cls.dir / ".coord/config.ini"
        cls.prompt = (KIT / ".coord/merge_prompt.md").read_text(encoding="utf-8")
        (cls.dir / "fake_ask.py").write_text(FAKE_ASK, encoding="utf-8")

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.dir, ignore_errors=True)

    def setUp(self):
        self.server, self.gh = fake_github.start(["lead", "ana", "bo", "cy"])
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.env = {**os.environ, "GITHUB_API_URL": f"http://127.0.0.1:{self.server.server_port}", "GITHUB_REPOSITORY": "o/r", "GH_TOKEN": "t", "PYTHONDONTWRITEBYTECODE": "1"}
        self.env["GITHUB_GRAPHQL_URL"] = f"http://127.0.0.1:{self.server.server_port}/graphql"
        self.env.pop("GITHUB_RUN_ID", None)
        self.env.pop("SLACK_WEBHOOK_URL", None)
        self.gh.me = "bo"  # 병합 절차는 팀원의 PC에서 그 사람의 로그인으로 실행됩니다.
        self.log = self.dir / "asked.jsonl"
        self.log.unlink(missing_ok=True)
        self.use()
        self.answers()

    def ask(self, name):
        return f"{sys.executable} {self.dir / 'fake_ask.py'} {name} {self.dir / ('answer-' + name + '.txt')} {self.log}"

    def settings(self, extra="", commands=("claude", "codex"), floor=None):
        asks = "".join(f"ask_{name} = {self.ask(name)}\n" for name in commands)
        base = CONFIG if floor is None else CONFIG.replace("paths = src/auth/**, db/**", f"paths = {floor}")
        # 라벨만 붙이는 설정(block = false)이어도 병합 절차는 늘 확인합니다.
        return base + f"[guard]\ntests = tests/**, **/*.spec.*\n[triage]\nblock = false\n[merge]\nchecks = ci\n{asks}{extra}"

    def use(self, extra="", commands=("claude", "codex")):
        """기준 브랜치(main)에 있는 설정과 질문입니다. 병합 절차는 이것을 GitHub에서 읽습니다."""
        self.gh.contents[("main", ".coord/config.ini")] = self.settings(extra, commands)
        self.gh.contents[("main", ".coord/merge_prompt.md")] = self.prompt
        self.config.write_text(self.settings(extra, commands), encoding="utf-8")

    def answers(self, claude="pass", codex="pass"):
        for name, text in (("claude", claude), ("codex", codex)):
            path = self.dir / f"answer-{name}.txt"
            if text is None:
                path.unlink(missing_ok=True)
            else:
                path.write_text(self.WORDS.get(text, text), encoding="utf-8")

    def ready(self, files=("src/a.py",), who="ana", ci="success"):
        """병합할 수 있고 자동 테스트가 끝난 PR입니다."""
        rows = [f if isinstance(f, dict) else {"filename": f, "status": "modified", "additions": 3, "deletions": 0, "patch": "@@ -1 +1,2 @@\n x = 1\n+y = x * 2"} for f in files]
        pr = self.pull(rows, who)
        pr.update(mergeable=True, body="곱을 더합니다")
        if ci:
            self.gh.checks[pr["head"]["sha"]] = [{"name": "ci", "status": "completed", "conclusion": ci}]
        return pr

    def merge(self, pr, *args):
        return self.script("merge.py", str(pr["number"]), *args)

    def asked(self):
        return [json.loads(line) for line in self.log.read_text(encoding="utf-8").splitlines()] if self.log.exists() else []

    def stops(self, pr):
        return [c for c in self.gh.comments.get(pr["number"], []) if "병합을 멈췄습니다" in c]

    def recorded(self, pr):
        marks = [json.loads(m) for c in self.gh.comments.get(pr["number"], []) for m in re.findall(r"<!-- verify:(\{.*?\}) -->", c)]
        return {m["by"]: m for m in marks}

    def test_merges_when_rules_tests_and_both_answers_pass(self):
        pr = self.ready()
        done = self.merge(pr)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(self.gh.merges, [{"number": pr["number"], "sha": pr["head"]["sha"], "merge_method": "squash"}])
        self.assertEqual(pr["state"], "closed")
        self.assertTrue(pr["merged_at"])
        asked = self.asked()
        self.assertEqual(sorted(a["name"] for a in asked), ["claude", "codex"], "두 LLM에게 한 번씩 판정을 요청합니다")
        for a in asked:
            self.assertIn("src/a.py", a["question"])
            self.assertIn("+y = x * 2", a["question"])
            self.assertIn("곱을 더합니다", a["question"])
            self.assertIn("VERDICT:", a["question"])
            self.assertNotEqual(Path(a["cwd"]).resolve(), self.dir.resolve(), "저장소 밖의 빈 폴더에서 판정을 요청합니다")
        marks = self.recorded(pr)
        self.assertEqual({k: (v["verdict"], v["sha"]) for k, v in marks.items()}, {"claude": ("pass", pr["head"]["sha"]), "codex": ("pass", pr["head"]["sha"])}, "받은 판정은 PR에 남깁니다")
        self.assertEqual(self.stops(pr), [])
        self.assertIn("합쳤습니다", done.stdout)

    def test_listed_path_goes_to_a_person_without_asking(self):
        pr = self.ready(["src/auth/login.py"])
        done = self.merge(pr)
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertEqual(self.gh.merges, [])
        self.assertEqual(self.asked(), [], "목록에 있는 파일은 LLM에게 판정을 요청하지 않습니다")
        self.assertEqual(len(self.stops(pr)), 1)
        self.assertIn("필수 확인 규칙의 경로를 고쳤습니다", self.stops(pr)[0])
        self.assertIn("src/auth/login.py", self.stops(pr)[0])
        self.assertEqual(self.gh.events.get(pr["number"], []), [], "라벨은 병합 절차가 붙이지 않습니다. 사람의 요청으로 읽히기 때문입니다")

    def test_one_doubt_stops_the_merge(self):
        for claude, codex, word in (("pass", "human", "사람 확인을 요청했습니다"), ("fix", "pass", "고칠 것을 찾았습니다"), ("pass", "fix", "고칠 것을 찾았습니다")):
            with self.subTest(claude=claude, codex=codex):
                self.log.unlink(missing_ok=True)
                self.answers(claude, codex)
                pr = self.ready()
                done = self.merge(pr)
                self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
                self.assertEqual(self.gh.merges, [])
                marks = self.recorded(pr)
                self.assertEqual({k: v["verdict"] for k, v in marks.items()}, {"claude": claude, "codex": codex})
                doubt = marks["codex" if codex != "pass" else "claude"]
                self.assertTrue(doubt["reason"], "의심한 이유를 함께 남깁니다")
                self.assertEqual(len(self.stops(pr)), 1)
                self.assertIn(word, self.stops(pr)[0])

    def test_answer_without_a_verdict_on_the_last_line_is_doubt(self):
        for text in ("잘 모르겠습니다.\n", "VERDICT: pass\n다만 확신은 없습니다.\n", "VERDICT: maybe\n", ""):
            with self.subTest(text=text):
                self.log.unlink(missing_ok=True)
                self.answers("pass", text)
                pr = self.ready()
                done = self.merge(pr)
                self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
                self.assertEqual(self.gh.merges, [])
                self.assertNotIn("codex", self.recorded(pr), "해석하지 못한 응답은 판정으로 남기지 않습니다")
                self.assertEqual(len(self.stops(pr)), 1)
                self.assertIn("codex", self.stops(pr)[0])
                self.assertIn("응답을 해석하지 못했습니다", self.stops(pr)[0])

    def test_failed_slow_or_missing_command_stops(self):
        cases = (("실패", dict(codex=None), "", ("claude", "codex"), "판정을 요청하지 못했습니다"),
                 ("시간 초과", dict(codex="SLEEP"), "timeout = 1\n", ("claude", "codex"), "판정을 요청하지 못했습니다"),
                 ("명령 없음", dict(), "", ("claude",), "ask_codex"))
        for name, answers, extra, commands, word in cases:
            with self.subTest(name):
                self.log.unlink(missing_ok=True)
                self.use(extra, commands)
                self.answers(**answers)
                pr = self.ready()
                done = self.merge(pr)
                self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
                self.assertEqual(self.gh.merges, [])
                self.assertNotIn("codex", self.recorded(pr))
                self.assertEqual(len(self.stops(pr)), 1)
                self.assertIn(word, self.stops(pr)[0])

    def test_tests_must_have_passed_before_asking(self):
        for name, checks in (("결과 없음", None), ("실행 중", [{"name": "ci", "status": "in_progress", "conclusion": None}]),
                             ("실패", [{"name": "ci", "status": "completed", "conclusion": "failure"}]),
                             ("다른 이름만 통과", [{"name": "lint", "status": "completed", "conclusion": "success"}])):
            with self.subTest(name):
                pr = self.ready(ci=None)
                if checks:
                    self.gh.checks[pr["head"]["sha"]] = checks
                done = self.merge(pr)
                self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
                self.assertEqual(self.gh.merges, [])
                self.assertEqual(self.asked(), [], "테스트가 통과하기 전에는 판정을 요청하지 않습니다")
                self.assertIn("ci", done.stdout)

    def test_commit_status_also_counts_as_a_test_result(self):
        pr = self.ready(ci=None)
        self.gh.statuses[pr["head"]["sha"]] = [{"context": "ci", "state": "success"}]
        done = self.merge(pr)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(len(self.gh.merges), 1)

    def test_teammate_approval_opens_without_asking(self):
        pr = self.ready(["src/auth/login.py"])
        self.review(pr, "ana")  # 작성자의 승인은 인정하지 않습니다.
        self.assertEqual(self.merge(pr).returncode, 1)
        self.assertEqual(self.gh.merges, [])
        self.review(pr, "cy")
        done = self.merge(pr)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(len(self.gh.merges), 1)
        self.assertEqual(self.asked(), [], "사람이 승인한 변경에는 다시 판정을 요청하지 않습니다")

    def test_approval_always_stops_without_a_teammate_approval(self):
        """[merge] approval = always면 라벨이 없는 PR도 작성자가 아닌 팀원의 승인이 있어야 병합합니다."""
        self.use("approval = always\n")
        pr = self.ready()
        done = self.merge(pr)
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertEqual(self.gh.merges, [])
        self.assertEqual(self.asked(), [], "승인이 없으면 판정을 요청하지 않고 멈춥니다")
        self.assertEqual(len(self.stops(pr)), 1)
        self.assertIn("승인", self.stops(pr)[0])
        self.review(pr, "ana")  # 작성자의 승인은 인정하지 않습니다.
        self.assertEqual(self.merge(pr).returncode, 1)
        self.assertEqual(self.gh.merges, [])

    def test_approval_always_merges_after_a_teammate_approval(self):
        self.use("approval = always\n")
        pr = self.ready()
        self.review(pr, "cy")
        done = self.merge(pr)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(len(self.gh.merges), 1)
        self.assertEqual(self.asked(), [], "사람이 승인한 변경에는 판정을 요청하지 않습니다")

    def test_approval_always_still_needs_tests(self):
        self.use("approval = always\n")
        pr = self.ready(ci="failure")
        self.review(pr, "cy")
        self.assertEqual(self.merge(pr).returncode, 1)
        self.assertEqual(self.gh.merges, [])

    def test_approval_setting_must_be_known(self):
        self.use("approval = sometimes\n")
        pr = self.ready()
        done = self.merge(pr)
        self.assertEqual(done.returncode, 2, done.stdout + done.stderr)
        self.assertIn("approval", done.stderr)
        self.assertEqual(self.gh.merges, [])

    def test_dry_run_with_approval_always_says_who_must_approve(self):
        self.use("approval = always\n")
        pr = self.ready()
        done = self.merge(pr, "--dry-run")
        self.assertEqual(done.returncode, 1)
        self.assertIn("승인", done.stdout)
        self.assertEqual(self.gh.comments.get(pr["number"], []), [])

    def test_answers_already_on_this_commit_are_reused(self):
        pr = self.ready()
        self.verdict(pr, "claude", "pass")
        self.verdict(pr, "codex", "pass", sha="1" * 40)  # 지난 커밋의 판정입니다.
        done = self.merge(pr)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual([a["name"] for a in self.asked()], ["codex"], "이 커밋에 판정이 없는 쪽에만 판정을 요청합니다")
        self.assertEqual(len(self.gh.merges), 1)

    def test_recorded_fix_stops_without_asking(self):
        pr = self.ready()
        self.verdict(pr, "claude", "fix", "널 값에서 죽습니다")
        done = self.merge(pr)
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertEqual(self.gh.merges, [])
        self.assertEqual(self.asked(), [], "이미 고칠 것이 나온 커밋에는 판정을 요청하지 않습니다")

    def test_new_commit_while_asking_stops(self):
        pr = self.ready()

        def push(method, path):
            if self.log.exists() and pr["head"]["sha"] != "9" * 40:
                pr["head"]["sha"] = "9" * 40  # 판정을 요청하는 사이에 새 커밋이 올라옵니다.

        self.gh.before = push
        done = self.merge(pr)
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertEqual(self.gh.merges, [])
        self.assertIn("새 커밋", done.stdout)

    def test_merge_refused_by_github_is_reported(self):
        pr = self.ready()

        def push(method, path):
            if method == "PUT":
                pr["head"]["sha"] = "9" * 40  # 병합 요청과 같은 순간에 새 커밋이 올라옵니다.

        self.gh.before = push
        done = self.merge(pr)
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertEqual(self.gh.merges, [])
        self.assertEqual(pr["state"], "open")
        self.assertIn("Head branch was modified", done.stdout)

    def test_pull_requests_that_are_not_ready_stop(self):
        def draft(pr): pr["draft"] = True
        def conflict(pr): pr["mergeable"] = False
        def unknown(pr): pr["mergeable"] = None
        def behind(pr): self.gh.behind[pr["head"]["sha"]] = 2
        def closed(pr): pr["state"] = "closed"
        for change, word in ((draft, "초안"), (conflict, "충돌"), (unknown, "아직"), (behind, "2커밋"), (closed, "열려 있지 않습니다")):
            with self.subTest(change.__name__):
                pr = self.ready()
                change(pr)
                done = self.merge(pr)
                self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
                self.assertEqual(self.gh.merges, [])
                self.assertEqual(self.asked(), [])
                self.assertIn(word, done.stdout)

    def test_behind_main_is_allowed_when_strict_is_off(self):
        self.use("strict = false\n")
        pr = self.ready()
        self.gh.behind[pr["head"]["sha"]] = 2
        self.assertEqual(self.merge(pr).returncode, 0)
        self.assertEqual(len(self.gh.merges), 1)

    def test_dry_run_changes_nothing(self):
        pr = self.ready()
        before = len(self.gh.log)
        done = self.merge(pr, "--dry-run")
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertIn("claude, codex", done.stdout)
        self.assertEqual(self.asked(), [])
        self.assertEqual(self.gh.merges, [])
        self.assertEqual(self.gh.comments.get(pr["number"], []), [])
        self.assertTrue(all(method == "GET" for method, _, _ in self.gh.log[before:]), "미리 보기는 읽기만 합니다")
        self.verdict(pr, "claude", "pass")
        self.verdict(pr, "codex", "pass")
        done = self.merge(pr, "--dry-run")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("병합할 수 있습니다", done.stdout)
        self.assertEqual(self.gh.merges, [])

    def test_change_too_big_to_show_is_not_asked(self):
        self.use("max_diff = 40\n")
        pr = self.ready()
        done = self.merge(pr)
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertEqual(self.asked(), [])
        self.assertEqual(self.gh.merges, [])
        self.assertIn("너무 커서", self.stops(pr)[0])

    def test_file_without_shown_content_is_not_asked(self):
        pr = self.ready([{"filename": "assets/logo.png", "status": "modified", "additions": 0, "deletions": 0}])
        done = self.merge(pr)
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertEqual(self.asked(), [])
        self.assertIn("assets/logo.png", self.stops(pr)[0])

    def test_same_stop_is_not_commented_twice(self):
        pr = self.ready(["src/auth/login.py"])
        self.merge(pr)
        self.merge(pr)
        self.assertEqual(len(self.stops(pr)), 1)
        pr["head"]["sha"] = "8" * 40  # 새 커밋에서 같은 이유로 멈추면 다시 알립니다.
        self.gh.checks[pr["head"]["sha"]] = [{"name": "ci", "status": "completed", "conclusion": "success"}]
        self.merge(pr)
        self.assertEqual(len(self.stops(pr)), 2)

    def test_rules_and_commands_come_from_the_base_branch_not_from_this_folder(self):
        """PR 브랜치의 폴더에서 돌려도, 그 브랜치가 고친 목록이나 판정 요청 명령을 쓰지 않습니다."""
        (self.dir / "always_pass.py").write_text("import sys\nsys.stdin.read()\nprint('VERDICT: pass')\n", encoding="utf-8")
        loose = self.settings(floor="docs/none/**").replace(self.ask("claude"), f"{sys.executable} {self.dir / 'always_pass.py'}").replace(self.ask("codex"), f"{sys.executable} {self.dir / 'always_pass.py'}")
        self.config.write_text(loose, encoding="utf-8")  # 이 폴더의 설정은 목록을 비우고 늘 통과로 판정하게 고쳤습니다.
        pr = self.ready(["src/auth/login.py"])
        done = self.merge(pr)
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertEqual(self.gh.merges, [])
        self.assertIn("필수 확인 규칙의 경로를 고쳤습니다", self.stops(pr)[0])
        self.answers("pass", "human")
        other = self.ready()
        done = self.merge(other)
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertEqual(sorted(a["name"] for a in self.asked()), ["claude", "codex"], "main에 적힌 명령으로 판정을 요청합니다")
        self.assertEqual(self.gh.merges, [])

    def test_missing_settings_on_the_base_branch_stop(self):
        del self.gh.contents[("main", ".coord/config.ini")]
        pr = self.ready()
        done = self.merge(pr)
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertEqual(self.gh.merges, [])
        self.assertEqual(self.asked(), [])
        self.assertIn(".coord/config.ini", done.stdout)

    def test_template_asks_without_tools_and_without_write_access(self):
        """키트에 실어 보내는 기본 명령입니다. 변경 내용은 남이 쓴 글이라, 읽고 답하는 것 말고는 아무것도 못 하게 둡니다."""
        cfg = load_config(KIT / ".coord/config.ini")
        claude, codex = cfg.get("merge", "ask_claude"), cfg.get("merge", "ask_codex")
        self.assertIn("-p", claude.split(), "한 번 답하고 끝냅니다")
        self.assertIn('--tools ""', claude, "도구를 주지 않습니다")
        self.assertIn("--restricted", claude)
        self.assertIn("--sandbox read-only", codex)
        self.assertTrue(codex.rstrip().endswith(" -"), "질문은 표준 입력으로 받습니다")
        self.assertEqual([x.strip() for x in cfg.get("merge", "checks").split(",")], ["ci"])
        asks = sorted(key[4:] for key in cfg["merge"] if key.startswith("ask_"))
        self.assertEqual(asks, sorted(x.strip() for x in cfg.get("triage", "verifiers").split(",")), "검증 에이전트마다 판정을 요청하는 명령이 있습니다")

    def test_merge_method_comes_from_config(self):
        self.use("method = rebase\n")
        pr = self.ready()
        self.assertEqual(self.merge(pr).returncode, 0)
        self.assertEqual(self.gh.merges[0]["merge_method"], "rebase")


class TemplateConfigTest(unittest.TestCase):
    def test_floor_keywords_match_the_words_tickets_use(self):
        """키트에 실어 보내는 위험 낱말 목록이, 문서와 같은 낱말로 적은 티켓 제목에도 걸리는지 봅니다."""
        cfg = load_config(KIT / ".coord/config.ini")
        floor = re.compile(cfg["floor"]["keywords"], re.I)
        for title in ("시크릿 교체", "비밀번호 재설정", "데이터 마이그레이션", "권한 확인 추가"):
            self.assertTrue(floor.search(title), title)
        self.assertFalse(floor.search("버튼 색 바꾸기"))

    def test_watch_rules_forbid_merge_and_point_to_the_merge_script(self):
        """/steward와 /ship이 PR을 지켜볼 때 읽는 저장소 규칙 파일입니다. 승인과 병합을 금지하고 병합 스크립트를 가리키는지 봅니다."""
        path = KIT / ".claude/skills/steward/SKILL.md"
        self.assertTrue(path.exists(), "지켜보기 규칙 파일이 템플릿에 있어야 합니다")
        text = path.read_text(encoding="utf-8")
        self.assertTrue(text.startswith("---\n"), "스킬 파일은 머리말로 시작합니다")
        head = text.split("---")[1]
        self.assertIn("name: steward", head)
        self.assertIn("user-invocable: false", head)
        self.assertIn("disable-model-invocation: true", head)
        self.assertIn("승인하거나 병합하지 않습니다", text)
        self.assertIn("scripts/coord/merge.py", text)
        self.assertIn("테스트를 지우거나 건너뛰게 하거나 기대값을 바꿔서 통과시키지 않습니다", text)
        self.assertIn("재현되지 않는 지적은 고치지 않고", text)

    def test_watch_rules_fit_what_a_watch_can_do(self):
        """지켜보는 동안 Claude Code는 rebase와 강제 push, 티켓 읽기(gh issue view)를 막습니다(RESULTS 25절).
        규칙 파일이 그 안에서 지킬 수 있는 말로 적혀 있는지 봅니다."""
        text = (KIT / ".claude/skills/steward/SKILL.md").read_text(encoding="utf-8")
        self.assertIn("rebase하지 않고 origin/main을 병합합니다", text)
        self.assertIn("PR 본문", text)
        self.assertNotIn("티켓의 예상 파일", text, "지켜보는 동안에는 티켓을 읽을 수 없습니다")

    def test_project_hooks_do_not_stop_ship_from_watching(self):
        """/ship은 저장소의 .claude/settings.json에 셸 명령(Bash)에 걸린 PreToolUse나 PermissionRequest 훅이 있으면
        PR을 지켜보지 않고 리뷰만 합니다(RESULTS 25절). 스킬, 타이머, 메시지와 질문에 건 훅도 같습니다.
        훅은 파일을 고치는 도구(Edit, Write)와 MCP 도구에만 겁니다."""
        hooks = json.loads((KIT / ".claude/settings.json").read_text(encoding="utf-8"))["hooks"]
        self.assertNotIn("PermissionRequest", hooks)
        self.assertTrue(hooks["PreToolUse"], "변경 통지 훅은 남아 있어야 합니다")
        for entry in hooks["PreToolUse"]:
            self.assertTrue(entry.get("matcher"), "matcher가 없으면 모든 도구에 걸립니다")
            self.assertIsNone(re.search(entry["matcher"], "Bash"), entry["matcher"])
            self.assertTrue(entry["matcher"] == "Edit|Write" or entry["matcher"].startswith("mcp__"), entry["matcher"])

    def test_kit_scripts_leave_no_pycache_in_the_checkout(self):
        """키트 스크립트와 훅은 checkout에 __pycache__를 남기지 않아야 합니다.
        /ship은 커밋하지 않은 파일을 모두 커밋해 올리므로, 남으면 PR에 섞여 들어갑니다(RESULTS 25절)."""
        with tempfile.TemporaryDirectory() as tmp:
            scripts = Path(tmp) / "scripts"
            shutil.copytree(KIT / "scripts", scripts)
            env = {k: v for k, v in os.environ.items() if k not in ("PYTHONDONTWRITEBYTECODE", "PYTHONPYCACHEPREFIX")}
            # 스크립트를 실제로 실행하지 않고 불러오기만 합니다. 형제 모듈의 .pyc는 이때 생깁니다.
            load = "import runpy, sys; sys.path.insert(0, sys.argv[2]); runpy.run_path(sys.argv[1], run_name='load_only')"
            for path in sorted(scripts.rglob("*.py")):
                done = subprocess.run([sys.executable, "-c", load, str(path), str(path.parent)], cwd=tmp, env=env, capture_output=True, text=True, stdin=subprocess.DEVNULL)
                self.assertEqual(done.returncode, 0, f"{path.name}: {done.stderr}")
            left = sorted(str(p.relative_to(tmp)) for p in Path(tmp).rglob("__pycache__"))
            self.assertEqual(left, [], "스크립트를 불러오기만 해도 __pycache__가 생깁니다")


class WorkflowTest(unittest.TestCase):
    """YAML 해석기 없이 글자로 안전 규칙을 확인합니다."""

    @staticmethod
    def jobs(name):
        text = (KIT / ".github/workflows" / name).read_text(encoding="utf-8").split("\njobs:\n", 1)[1]
        parts = re.split(r"^  ([a-z-]+):\n", text, flags=re.M)
        return dict(zip(parts[1::2], parts[2::2]))

    def test_model_jobs_cannot_write(self):
        for name, job in [("team-review.yml", "review"), ("team-night.yml", "sweep"), ("team-night.yml", "lab"), ("lab.yml", "manual")]:
            text = self.jobs(name)[job]
            self.assertIn("ANTHROPIC_API_KEY", text)
            self.assertNotRegex(text, r": write\b", f"{name} {job}")
            self.assertIn("persist-credentials: false", text)
        for job in ("review", "sweep"):
            text = self.jobs("team-review.yml" if job == "review" else "team-night.yml")[job]
            self.assertIn("--setting-sources user", text)
            self.assertIn('CLAUDE_CODE_SUBPROCESS_ENV_SCRUB: "1"', text)

    def test_scrub_has_bubblewrap(self):
        """GitHub-hosted 러너에는 bubblewrap이 없어 실제 실행에서 시작도 못 했습니다."""
        for name, job in [("team-review.yml", "review"), ("team-night.yml", "sweep"), ("team-call.yml", "call")]:
            text = self.jobs(name)[job]
            self.assertIn("CLAUDE_CODE_SUBPROCESS_ENV_SCRUB", text)
            self.assertIn("scripts/coord/isolation.sh", text, f"{name} {job}")
        script = (KIT / "scripts/coord/isolation.sh")
        self.assertTrue(os.access(script, os.X_OK))
        self.assertIn("apparmor_restrict_unprivileged_userns", script.read_text(encoding="utf-8"))

    def test_write_jobs_have_no_model(self):
        for name, job in [("team-review.yml", "team-review"), ("team-night.yml", "file")]:
            text = self.jobs(name)[job]
            self.assertNotIn("COORD_API_KEY", text)
            self.assertNotIn("claude", text)
            self.assertIn("ubuntu-latest", text, "결과를 남기는 잡은 서버가 멈춰도 실행됩니다")

    def test_review_runs_from_main(self):
        whole = (KIT / ".github/workflows/team-review.yml").read_text(encoding="utf-8")
        self.assertIn("pull_request_target:", whole, "PR이 이 파일을 고쳐도 바뀌지 않습니다")
        self.assertNotRegex(whole, r"(?m)^  pull_request:")
        text = self.jobs("team-review.yml")["review"]
        head = text.index("github.event.pull_request.head.sha")
        self.assertLess(text.index("review.py decide"), head, "판단 스크립트는 main의 것입니다")
        self.assertLess(text.index("npm install"), head, "도구는 PR 코드를 받기 전에 설치합니다")
        self.assertEqual(text.count("persist-credentials: false"), 2)
        self.assertNotIn("github.event.pull_request.head.sha", self.jobs("team-review.yml")["team-review"])

    def test_keys_stay_off_the_server(self):
        """PR 코드가 도는 장비에는 키를 두지 않습니다. 키를 쓰는 잡은 main만 허용한 environment에서 GitHub-hosted 러너나 테스트 환경 컨트롤러로 실행됩니다."""
        paths = list((KIT / ".github/workflows").glob("*.yml")) + [p for p in (KIT / "examples").glob("*.yml")]
        keys = re.compile(r"secrets\.(COORD_API_KEY|OPENAI_API_KEY|[A-Z_]*DEPLOY_KEY|[A-Z_]*SIGNING[A-Z_]*)")
        seen = set()
        for path in paths:
            body = path.read_text(encoding="utf-8").split("\njobs:\n", 1)[1]
            parts = re.split(r"^  ([a-z-]+):\n", body, flags=re.M)
            for job, text in zip(parts[1::2], parts[2::2]):
                if keys.search(text):
                    seen.add(f"{path.stem}/{job}")
                    self.assertRegex(text, r"runs-on: (ubuntu-latest|\$\{\{ matrix\.os|\$\{\{ fromJSON\(vars\.COORD_LAB_RUNNER)", f"{path.name} {job}")
                    self.assertRegex(text, r"environment:", f"{path.name} {job}")
                if "COORD_SERVER_RUNNER" in text:
                    self.assertNotIn("secrets.", text, f"{path.name} {job}")
        self.assertLessEqual({"team-review/review", "team-call/call", "team-night/lab", "team-night/sweep", "lab/manual", "coordinator-plan/plan", "after-merge/staging", "deploy-prod/deploy"}, seen)
        boot = (KIT / "scripts/coord/bootstrap.sh").read_text(encoding="utf-8")
        for name in ("team-key", "staging", "production"):
            self.assertIn(name, boot)

    def test_lab_trusts_only_main(self):
        whole = (KIT / ".github/workflows/lab.yml").read_text(encoding="utf-8")
        self.assertIn("pull_request_target:", whole)
        job = self.jobs("lab.yml")["lab"]
        self.assertNotIn("secrets.", job, "PR 테스트는 키 없이 실행됩니다")
        self.assertIn("path: .lab-src", job, "PR 코드는 작업 폴더가 아니라 따로 받습니다")
        self.assertEqual(job.count("persist-credentials: false"), 2)

    def test_render_devices_have_no_keys(self):
        text = self.jobs("team-render.yml")["render"]
        self.assertNotIn("secrets.", text)
        self.assertIn("uses: ./.github/workflows/team-render.yml", self.jobs("team-night.yml")["render"])

    def test_call_cannot_change_code(self):
        text = self.jobs("team-call.yml")["call"]
        self.assertNotIn("pull_request_review_comment", (KIT / ".github/workflows/team-call.yml").read_text(encoding="utf-8").split("\njobs:\n")[0], "그 이벤트는 main 밖에서 돌아 키를 읽지 못합니다")
        self.assertIn("contents: read", text)
        self.assertIn("github_token: ${{ github.token }}", text)
        self.assertNotRegex(text.split("--allowedTools", 1)[1].split("\n", 1)[0], r"Edit|Write|git push|gh pr")

    def test_coordinator_stays_off_the_server(self):
        for name in ("coordinator-events.yml", "coordinator-watch.yml"):
            self.assertNotIn("COORD_SERVER_RUNNER", (KIT / ".github/workflows" / name).read_text(encoding="utf-8"))

    def test_rules_and_labels(self):
        rules = json.loads((KIT / ".coord/ruleset.json").read_text(encoding="utf-8"))["rules"]
        review = next(r for r in rules if r["type"] == "pull_request")["parameters"]
        checks = next(r for r in rules if r["type"] == "required_status_checks")["parameters"]["required_status_checks"]
        self.assertTrue(review["required_review_thread_resolution"])
        self.assertEqual({c["context"] for c in checks}, {"ci", "pr-gate", "team-review", "lab"})
        self.assertIn("team-review", self.jobs("team-review.yml"))
        boot = (KIT / "scripts/coord/bootstrap.sh").read_text(encoding="utf-8")
        for label in ("review-again:", "render-test:", "night-log:", "night-check:", "guard-ok:"):
            self.assertIn(label, boot)

    def test_premerge_runs_pr_code_without_keys(self):
        job = self.jobs("team-night.yml")["premerge"]
        self.assertIn("COORD_SERVER_RUNNER", job)
        self.assertNotIn("secrets.", job)
        self.assertIn("persist-credentials: false", job)
        fetch, run = job.split("premerge.py run", 1)
        self.assertIn("GH_TOKEN", fetch)
        self.assertNotIn("GH_TOKEN", run, "PR 코드가 도는 단계에는 토큰을 넘기지 않습니다")
        self.assertIn("premerge", self.jobs("team-night.yml")["sweep"].split("\n", 1)[0])

    def test_promise_check_uses_main_prompt(self):
        text = self.jobs("team-review.yml")["review"]
        head = text.index("github.event.pull_request.head.sha")
        self.assertLess(text.index("promises.py decide"), head)
        self.assertLess(text.index("cp .coord/promise_prompt.md"), head, "프롬프트는 PR 코드를 받기 전에 main의 것을 둡니다")
        self.assertIn('$(cat "$RUNNER_TEMP/promise_prompt.md")', text)
        self.assertIn("promises.py post", self.jobs("team-review.yml")["team-review"])

    def test_pr_gate_reads_only(self):
        job = self.jobs("coordinator-events.yml")["pr-gate"]
        self.assertIn("GH_TOKEN", job)
        self.assertIn("JIRA_PROJECT_KEY: ${{ vars.JIRA_PROJECT_KEY }}", job)
        self.assertNotRegex(job, r": write\b")

    def test_triage_runs_from_main_without_model(self):
        whole = (KIT / ".github/workflows/triage.yml").read_text(encoding="utf-8")
        job = self.jobs("triage.yml")["run"]
        self.assertIn("pull_request_target:", whole)
        self.assertNotRegex(whole, r"(?m)^  pull_request:")
        self.assertIn("ref: ${{ github.event.repository.default_branch }}", job, "리뷰 이벤트에서도 기본 브랜치의 스크립트를 씁니다")
        self.assertNotIn("head.sha", job)
        self.assertIn("persist-credentials: false", job)
        self.assertIn("statuses: write", job)
        self.assertNotIn("contents: write", job)
        self.assertNotIn("API_KEY", whole)
        self.assertNotIn("claude", whole.lower())

    def test_required_checks_name_their_source(self):
        for name in ("ruleset.json", "ruleset-triage.json"):
            rules = json.loads((KIT / ".coord" / name).read_text(encoding="utf-8"))["rules"]
            checks = next(r for r in rules if r["type"] == "required_status_checks")["parameters"]["required_status_checks"]
            open_to_anyone = [c["context"] for c in checks if c.get("integration_id") != 15368]
            self.assertEqual(open_to_anyone, [], f"{name}: 출처가 없는 필수 체크는 작성자의 토큰으로 올린 통과 상태로도 통과됩니다")

    def test_production_deploy_is_manual(self):
        text = (KIT / "examples/deploy-prod.yml").read_text(encoding="utf-8")
        self.assertEqual(re.search(r"^on:\n((?:  .*\n)+)", text, re.M).group(1), "  workflow_dispatch:\n")
        for path in (KIT / ".github/workflows").glob("*.yml"):
            self.assertNotIn("DEPLOY_KEY", path.read_text(encoding="utf-8"))


class BootstrapTest(unittest.TestCase):
    """설치 스크립트를 가짜 gh로 돌려 어떤 요청을 보내는지 봅니다."""

    def boot(self, *args, fail="", variables="JIRA_SITE_URL JIRA_PROJECT_KEY"):
        work = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, work, True)
        subprocess.run(["git", "init", "-q", str(work)], check=True)
        shutil.copytree(KIT / "scripts", work / "scripts")
        shutil.copytree(KIT / ".coord", work / ".coord")
        tools = work / "bin"
        tools.mkdir()
        gh = tools / "gh"
        gh.write_text('#!/bin/sh\nprintf \'%s\\n\' "$*" >> "$GH_LOG"\ncase "$*" in *default_branch*) echo main ;; "variable list"*) printf \'%s\\n\' $GH_VARS ;; esac\n'
                      'if [ -n "$GH_FAIL" ]; then case "$*" in *"$GH_FAIL"*) exit 1 ;; esac; fi\nexit 0\n', encoding="utf-8")
        gh.chmod(0o755)
        log = work / "gh.log"
        env = {**os.environ, "PATH": f"{tools}{os.pathsep}{os.environ['PATH']}", "GH_LOG": str(log), "GH_FAIL": fail, "GH_VARS": variables}
        done = subprocess.run(["bash", "scripts/coord/bootstrap.sh", *args], cwd=work, env=env, capture_output=True, text=True)
        return done, (log.read_text(encoding="utf-8").splitlines() if log.exists() else [])

    def test_empty_jira_variables_stop_before_any_change(self):
        """티켓을 쓸 Jira 사이트와 프로젝트가 정해지기 전에는 아무것도 만들지 않습니다."""
        for variables, missing in (("JIRA_SITE_URL", "JIRA_PROJECT_KEY"), ("JIRA_PROJECT_KEY", "JIRA_SITE_URL"), ("", "JIRA_SITE_URL")):
            done, calls = self.boot("--apply", variables=variables)
            self.assertEqual(done.returncode, 1, variables)
            self.assertIn(missing, done.stderr)
            self.assertFalse([c for c in calls if not c.startswith("variable list")], "변수 확인 말고는 아무 요청도 보내지 않습니다")
        done, calls = self.boot("--apply", fail="variable list")
        self.assertEqual(done.returncode, 1)
        self.assertIn("gh auth status", done.stderr)

    def test_no_rules_skips_rulesets_and_auto_merge(self):
        """무료 요금제의 비공개 저장소처럼 규칙을 쓸 수 없는 곳에서는 규칙과 auto-merge를 건너뛰고 끝까지 갑니다."""
        done, calls = self.boot("--apply", "--no-rules")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertFalse([c for c in calls if "rulesets" in c], "규칙을 만들지 않습니다")
        self.assertFalse([c for c in calls if "allow_auto_merge" in c], "auto-merge를 켜지 않습니다")
        self.assertTrue([c for c in calls if c.startswith("label create needs-human")])
        self.assertTrue([c for c in calls if "environments/team-key" in c])
        self.assertTrue([c for c in calls if "can_approve_pull_request_reviews=false" in c])
        self.assertIn("merge.py", done.stdout + done.stderr)

    def test_rules_are_made_by_default(self):
        done, calls = self.boot("--apply")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(len([c for c in calls if "rulesets" in c]), 2)
        self.assertTrue([c for c in calls if "allow_auto_merge=true" in c])

    def test_refused_rules_point_to_no_rules(self):
        done, calls = self.boot("--apply", fail="rulesets")
        self.assertEqual(done.returncode, 1)
        self.assertIn("--no-rules", done.stderr)
        self.assertIn("merge.py", done.stderr)

    def test_actions_policy_is_made_even_without_rules(self):
        """공개 저장소는 Actions 정책이 없으면 pull_request_target이 막힙니다. 규칙을 못 쓰는 저장소에서도 정책은 만듭니다."""
        for args in (("--apply",), ("--apply", "--no-rules")):
            done, calls = self.boot(*args)
            self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
            made = [c for c in calls if "-X POST repos/{owner}/{repo}/actions/policies" in c]
            self.assertEqual(len(made), 1, calls)
            self.assertIn("--input .coord/actions-policy.json", made[0])

    def test_refused_actions_policy_only_warns(self):
        done, calls = self.boot("--apply", fail="actions/policies")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("Actions 정책", done.stderr)
        self.assertEqual(len([c for c in calls if "rulesets" in c]), 2, "나머지 설치는 계속합니다")

    def test_actions_policy_allows_every_workflow_event(self):
        """정책은 허용 목록입니다. 워크플로에 새 트리거를 넣고 정책에 빠뜨리면 그 워크플로가 돌지 않습니다."""
        policy = json.loads((KIT / ".coord/actions-policy.json").read_text(encoding="utf-8"))
        allowed = set(policy["rules"][0]["parameters"]["allowed_events"])
        used = set()
        for path in sorted((KIT / ".github/workflows").glob("*.y*ml")):
            text = path.read_text(encoding="utf-8")
            inline = re.search(r"^on:[ \t]*(\S.*)$", text, re.M)
            if inline:
                used |= set(re.findall(r"[a-z_]+", inline.group(1)))
                continue
            block = re.search(r"^on:[ \t]*\n((?:[ \t]+.*\n|[ \t]*\n)+)", text, re.M)
            self.assertTrue(block, f"{path.name}의 on: 블록을 찾지 못했습니다")
            used |= set(re.findall(r"^  ([a-z_]+):", block.group(1), re.M))
        self.assertIn("pull_request_target", used)
        self.assertEqual(sorted(used - allowed), [], "정책의 allowed_events에 넣어야 합니다")

    def test_actions_policy_is_applied_only_from_main(self):
        """정책 파일이 main에 병합되면 CI가 적용합니다. 관리 토큰을 쓰므로 PR 이벤트로는 돌지 않고 main 전용 environment에서만 읽습니다."""
        whole = (KIT / ".github/workflows/actions-policy.yml").read_text(encoding="utf-8")
        trigger = whole.split("\njobs:\n", 1)[0]
        self.assertNotIn("pull_request", trigger)
        self.assertIn("branches: [main]", trigger)
        for path in (".coord/actions-policy.json", "scripts/coord/apply_policy.sh"):
            self.assertIn(f"- {path}", trigger)
        self.assertIn("name: admin", whole)
        self.assertIn("secrets.COORD_ADMIN_TOKEN", whole)
        self.assertIn("scripts/coord/apply_policy.sh", whole)
        done, calls = self.boot("--apply")
        self.assertTrue([c for c in calls if "environments/admin " in c + " "], "bootstrap.sh가 admin environment를 만듭니다")

    def test_unknown_option_is_refused(self):
        done, calls = self.boot("--aply")
        self.assertEqual(done.returncode, 2)
        self.assertEqual(calls, [])


class EnvDenyTest(unittest.TestCase):
    """값을 채운 .env.secrets, .env.variables는 Read, Edit, Bash deny 규칙으로 막고 .example 파일은 둡니다.
    Bash 규칙은 fnmatch로 흉내 내 확인합니다. Claude Code의 실제 판정(복합 명령 분리 등)을 증명하지는 않습니다."""

    NAMES = (".env.secrets", ".env.variables")

    def deny(self):
        return json.loads((KIT / ".claude/settings.json").read_text(encoding="utf-8"))["permissions"]["deny"]

    def test_deny_rules_exist(self):
        deny = self.deny()
        self.assertIn("Bash(gh pr merge:*)", deny, "기존 규칙은 남아 있어야 합니다")
        for name in self.NAMES:
            for rule in (f"Read(./{name})", f"Edit(./{name})", f"Bash(*{name})", f"Bash(*{name} *)", f'Bash(*{name}"*)', f"Bash(*{name}'*)"):
                self.assertIn(rule, deny)

    def test_bash_rules_hit_filled_files_but_not_examples(self):
        patterns = [r[5:-1] for r in self.deny() if r.startswith("Bash(") and ".env." in r]

        def denied(command):
            return any(fnmatch.fnmatchcase(command, p) for p in patterns)

        for command in ("cat .env.secrets", "grep X ./.env.variables", "cp .env.secrets.example .env.secrets", 'cat ".env.secrets"'):
            self.assertTrue(denied(command), command)
        for command in ("cat .env.secrets.example", "ls"):
            self.assertFalse(denied(command), command)


if __name__ == "__main__":
    unittest.main(verbosity=1)
