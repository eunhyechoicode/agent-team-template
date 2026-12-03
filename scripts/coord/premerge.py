#!/usr/bin/env python3
"""매일 밤 열린 PR을 모두 main 위에 임시로 병합해 테스트합니다(임시 병합 테스트). 따로는 통과하지만 함께 병합하면 깨지는 조합을 찾습니다.
사용법: premerge.py fetch <폴더>  GitHub 읽기 토큰으로 열린 PR을 받습니다. PR 코드를 실행하지 않습니다.
       premerge.py run <폴더>    토큰 없이 병합하고 테스트합니다. PR 코드가 돌기 때문에 키 없는 CI VM에서만 씁니다.
테스트 명령은 scripts/verify/premerge.sh <병합한 폴더> <기록 폴더>입니다. 없으면 텍스트 충돌만 봅니다.
결과는 <폴더>/premerge.findings.json이고, nightly 점검이 기록하고 관련 PR에 알립니다."""
import base64
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

sys.dont_write_bytecode = True  # checkout에 __pycache__를 남기지 않습니다

from coordlib import ROOT, GitHub, load_config

AUTHOR = ["-c", "user.name=premerge", "-c", "user.email=premerge@localhost"]


def sh(args, cwd, env=None):
    return subprocess.run(args, cwd=cwd, capture_output=True, text=True, env=env)


def fetch(folder):
    gh, cfg = GitHub(), load_config()
    main = cfg["git"]["main"]
    limit = cfg.getint("premerge", "max_prs", fallback=10)
    pulls = [p for p in gh.pulls() if not p["draft"] and p["base"]["ref"] == main and ((p["head"].get("repo") or {}).get("full_name") or gh.repo) == gh.repo]
    pulls = sorted(pulls, key=lambda p: p["created_at"])[:limit]
    # 토큰은 이 git 명령에만 넘깁니다. 설정 파일에 남지 않아 다음 단계의 PR 코드가 읽지 못합니다.
    server = os.environ.get("GITHUB_SERVER_URL", "https://github.com")
    auth = base64.b64encode(f"x-access-token:{gh.token}".encode()).decode()
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0", "GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": f"http.{server}/.extraheader", "GIT_CONFIG_VALUE_0": f"AUTHORIZATION: basic {auth}"}
    rows = []
    for pr in pulls:
        number = pr["number"]
        got = sh(["git", "fetch", "-q", "origin", f"+pull/{number}/head:refs/premerge/{number}"], ROOT, env)
        if got.returncode:
            print(f"#{number}을 받지 못했습니다: {got.stderr.strip()}")
            continue
        rows.append({"number": number, "author": pr["user"]["login"], "title": pr["title"], "files": [f["filename"] for f in gh.files(number)]})
    Path(folder).mkdir(parents=True, exist_ok=True)
    Path(folder, "prs.json").write_text(json.dumps(rows, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"열린 PR {len(rows)}개를 받았습니다.")


def tag(prs):
    return ", ".join(f"#{p['number']}" for p in prs)


def run(folder):
    folder = Path(folder).resolve()
    prs = json.loads((folder / "prs.json").read_text(encoding="utf-8"))
    script = ROOT / "scripts/verify/premerge.sh"
    logs = folder / "logs"
    logs.mkdir(parents=True, exist_ok=True)
    rows = []
    tree = Path(tempfile.mkdtemp(prefix="premerge-")) / "tree"  # 기록 폴더 밖에 둡니다. 결과물로 올라가지 않습니다.
    sh(["git", "worktree", "add", "-q", "--detach", str(tree), "HEAD"], ROOT)
    main = sh(["git", "rev-parse", "HEAD"], tree).stdout.strip()

    def switch(commit):
        sh(["git", "clean", "-fdq"], tree)  # 무시 파일(빌드 캐시)은 남깁니다.
        sh(["git", "checkout", "-q", "--force", "--detach", commit], tree)

    def test(commit, label):
        switch(commit)
        with open(logs / f"{label}.log", "w", encoding="utf-8") as out:
            code = subprocess.run([str(script), str(tree), str(logs / label)], cwd=tree, stdout=out, stderr=subprocess.STDOUT).returncode
        print(f"{label}: {'통과' if code == 0 else '실패'}")
        return code == 0

    try:
        merged, chain = [], []
        for pr in prs:
            got = sh(["git", *AUTHOR, "merge", "--no-ff", "--no-edit", "-q", f"refs/premerge/{pr['number']}"], tree)
            if got.returncode:
                sh(["git", "merge", "--abort"], tree)
                partners = [q for q in merged if set(q["files"]) & set(pr["files"])] or merged
                shared = sorted(set(pr["files"]) & {f for q in partners for f in q["files"]})
                rows.append({"title": f"병합 충돌: #{pr['number']}와 {tag(partners)}", "detail": f"#{pr['number']}({pr['author']})를 {tag(partners)} 위에 병합하면 텍스트 충돌이 납니다. 먼저 병합될 쪽을 정하고 나머지가 rebase합니다.", "evidence": ", ".join(shared[:8]), "prs": [pr["number"]] + [q["number"] for q in partners]})
                continue
            merged.append(pr)
            chain.append(sh(["git", "rev-parse", "HEAD"], tree).stdout.strip())
        if not merged or not script.exists() or not os.access(script, os.X_OK):
            print("테스트 명령이 없거나 병합한 PR이 없어 텍스트 충돌만 봤습니다.")
        elif not test(chain[-1], "all"):
            if not test(main, "main"):
                rows.append({"title": "main 테스트 실패", "detail": "PR을 병합하기 전의 main에서 이미 테스트가 실패합니다.", "evidence": "night-premerge 결과의 logs/main.log"})
            else:
                # chain의 끝은 실패, main은 통과입니다. 처음 실패하는 곳을 반씩 좁혀 찾습니다.
                failed, low, high = {len(chain) - 1: "all"}, 0, len(chain) - 1
                while low < high:
                    middle = (low + high) // 2
                    label = f"upto-{merged[middle]['number']}"
                    if test(chain[middle], label):
                        low = middle + 1
                    else:
                        high, failed[middle] = middle, label
                culprit, before = merged[low], merged[:low]
                log, alone_ok = failed[low], False
                if before:  # 앞의 PR 없이 이것만 병합해도 깨지는지 봅니다.
                    switch(main)
                    sh(["git", *AUTHOR, "merge", "--no-ff", "--no-edit", "-q", f"refs/premerge/{culprit['number']}"], tree)
                    alone_ok = test(sh(["git", "rev-parse", "HEAD"], tree).stdout.strip(), f"alone-{culprit['number']}")
                    log = log if alone_ok else f"alone-{culprit['number']}"
                if not alone_ok:
                    rows.append({"title": f"병합하면 테스트 실패: #{culprit['number']}", "detail": f"#{culprit['number']}({culprit['author']})는 지금 main 위에서도 테스트가 실패합니다. main으로 rebase하고 다시 돌립니다.", "evidence": f"night-premerge 결과의 logs/{log}.log", "prs": [culprit["number"]]})
                else:
                    partners = [q for q in before if set(q["files"]) & set(culprit["files"])] or before
                    rows.append({"title": f"병합하면 테스트 실패: #{culprit['number']}와 {tag(partners)}", "detail": f"각각은 main 위에서 통과하지만 #{culprit['number']}({culprit['author']})를 {tag(before)} 위에 병합하면 실패합니다. 두 작성자가 어느 쪽 계약이 맞는지 정합니다.", "evidence": f"night-premerge 결과의 logs/{log}.log", "prs": [culprit["number"]] + [q["number"] for q in partners]})
    finally:
        sh(["git", "worktree", "remove", "--force", str(tree)], ROOT)
        shutil.rmtree(tree.parent, ignore_errors=True)
    (folder / "premerge.findings.json").write_text(json.dumps(rows, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"찾은 문제 {len(rows)}건")


if __name__ == "__main__":
    {"fetch": fetch, "run": run}[sys.argv[1]](sys.argv[2])
