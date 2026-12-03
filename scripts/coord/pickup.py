#!/usr/bin/env python3
"""티켓 작업 시작: CI가 통과한 main에서 worktree와 브랜치를 만들고 draft PR을 바로 엽니다. 사용법: pickup.py <티켓 번호> [--force]
동시 진행 상한(wip)이나 팀의 리뷰 대기 상한(review_queue)에 닿으면 작업을 시작하지 않습니다. 리뷰가 밀리면 새 일보다 리뷰가 먼저입니다."""
import os
import re
import subprocess
import sys
import urllib.error

sys.dont_write_bytecode = True  # checkout에 __pycache__를 남기지 않습니다

from coordlib import ROOT, GitHub, git, git_ok, labels, linked_ticket, load_config, meta, status, ticket_board


def green_base(gh, cfg):
    """방금 받아 온 main에서 CI가 마지막으로 통과한 커밋입니다. CI 기록이 없으면 끝 커밋입니다."""
    main = cfg["git"]["main"]
    git("fetch", "-q", "origin", main)
    tip = git("rev-parse", f"origin/{main}")
    try:
        runs = gh.call("GET", f"actions/workflows/{cfg['git']['ci_workflow']}/runs?branch={main}&status=success&per_page=1")["workflow_runs"]
    except urllib.error.HTTPError:
        return tip
    sha = runs[0]["head_sha"] if runs else tip
    return sha if git_ok("merge-base", "--is-ancestor", sha, tip) else tip


def existing_work(gh, number):
    """이 티켓의 열린 PR이나 원격 브랜치가 있으면 (브랜치, PR)을 돌려줍니다."""
    pr = next((p for p in gh.pulls() if linked_ticket(p) == number), None)
    if pr:
        return pr["head"]["ref"], pr
    heads = git("ls-remote", "--heads", "origin", f"{number}-*").splitlines()
    return (heads[0].split("refs/heads/")[1], None) if heads else (None, None)


def run_setup(path, port):
    """빌드 캐시 연결처럼 폴더마다 필요한 준비는 저장소의 스크립트가 맡습니다. 실패해도 작업 시작은 막지 않습니다."""
    setup = path / "scripts/coord/worktree_setup.sh"
    if setup.exists():
        done = subprocess.run([str(setup)], cwd=path, env={**os.environ, "COORD_PORT_BASE": str(port)})
        if done.returncode:
            print(f"worktree_setup.sh가 실패했습니다: 종료 코드 {done.returncode}", file=sys.stderr)


def main():
    number, force = int(sys.argv[1]), "--force" in sys.argv
    gh, cfg = GitHub(), load_config()
    board = ticket_board(gh, cfg)
    issue, me = board.call("GET", f"issues/{number}"), gh.me()
    assignees = [x["login"] for x in issue["assignees"]]
    problems = []
    if not meta(issue):
        problems.append("코디네이터 티켓이 아닙니다")
    elif meta(issue).get("repo", gh.repo) != gh.repo:
        problems.append(f"이 티켓의 코드는 {meta(issue)['repo']}에 있습니다. 그 저장소 폴더에서 실행하세요")
    if status(issue) != "ready":
        problems.append(f"작업을 시작할 수 있는 상태가 아닙니다: {status(issue)}")
    if me not in assignees:
        problems.append(f"담당자가 아닙니다: {assignees}")
    mine = board.call("GET", f"issues?state=open&assignee={me}&per_page=50")
    busy = sum(1 for x in mine if labels(x) & {"status:in-progress", "status:question"} and "pull_request" not in x)
    if busy >= cfg["limits"].getint("wip"):
        problems.append(f"동시 진행 상한을 넘습니다: {busy}건 진행 중")
    waiting = len(board.issues(label="status:in-review"))
    if waiting >= cfg["limits"].getint("review_queue"):
        problems.append(f"리뷰 대기 티켓이 {waiting}건입니다. 리뷰부터 합니다")
    if problems and not force:
        sys.exit("작업을 시작할 수 없습니다.\n" + "\n".join(f"- {p}" for p in problems) + "\n그래도 진행하려면 --force")

    path = ROOT.parent / f"{ROOT.name}-{number}"
    port = 20000 + number % 1000 * 10
    created = not path.exists()
    branch, pr = existing_work(gh, number)
    if branch:
        # 인계받은 티켓입니다. 앞사람의 브랜치를 이어받고 새 PR을 만들지 않습니다.
        git("fetch", "-q", "origin", branch)
        if not path.exists():
            git("worktree", "add", "-q", "--track", "-B", branch, str(path), f"origin/{branch}")
        start = f"이어받음, 브랜치 `{branch}`"
    else:
        base = green_base(gh, cfg)
        slug = re.sub(r"[^a-z0-9]+", "-", issue["title"].lower()).strip("-")[:40] or "ticket"
        branch = f"{number}-{slug}"
        git("worktree", "add", "-q", "-b", branch, str(path), base)
        for args in (["commit", "-q", "--allow-empty", "-m", f"#{number} 작업 시작"], ["push", "-q", "-u", "origin", branch]):
            subprocess.run(["git", *args], cwd=path, check=True)
        start = f"기준 커밋 `{base[:9]}`, 브랜치 `{branch}`"
    if created:
        run_setup(path, port)
    if not pr:
        pr = gh.call("POST", "pulls", {"title": f"#{number} {issue['title']}", "head": branch, "base": cfg["git"]["main"], "body": f"Closes {board.repo if board is not gh else ''}#{number}\n\n진행 중입니다. 준비되면 Ready for review로 바꿉니다.", "draft": True})
    board.set_status(issue, "in-progress")
    board.comment(number, f"작업 시작: @{me}, {start}, PR {gh.repo if board is not gh else ''}#{pr['number']}")
    print(f"준비됐습니다.\n  cd {path}\n  claude\n포트나 DB를 나눠야 하면 COORD_PORT_BASE={port} 를 쓰세요.\nPR: {pr.get('html_url', pr['number'])}")


if __name__ == "__main__":
    main()
