#!/usr/bin/env python3
"""여러 저장소를 테스트할 폴더 하나로 모읍니다. 저장소가 하나면 쓰지 않습니다. 환경 변수 GH_TOKEN이 필요합니다.
사용법: assemble.py <폴더> [--self 이름=경로] [--with 조직/저장소#번호 ...] [--pr-body 파일]
lab/lab.toml의 [components]를 읽어 components/<이름>에 받습니다. 기본은 각 저장소의 main이고, PR 본문의 '함께: 조직/저장소#번호'는 그 PR의 코드를 씁니다."""
import argparse
import json
import os
import re
import shutil
import subprocess
import tomllib
import urllib.request
from pathlib import Path

TOGETHER = re.compile(r"함께:\s*([\w.-]+/[\w.-]+)#(\d+)")


def head_of(repo, number, token):
    request = urllib.request.Request(f"https://api.github.com/repos/{repo}/pulls/{number}", headers={"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json"})
    with urllib.request.urlopen(request, timeout=30) as response:
        return json.load(response)["head"]["sha"]


def fetch(repo, ref, folder, token):
    folder.mkdir(parents=True, exist_ok=True)
    url = f"https://x-access-token:{token}@github.com/{repo}.git"
    for args in (["init", "-q"], ["fetch", "-q", "--depth", "1", url, ref], ["checkout", "-q", "FETCH_HEAD"]):
        subprocess.run(["git", *args], cwd=folder, check=True, capture_output=True)
    shutil.rmtree(folder / ".git", ignore_errors=True)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("src")
    parser.add_argument("--self", dest="own", default="", help="지금 테스트하는 저장소: 이름=경로")
    parser.add_argument("--with", dest="together", action="append", default=[], help="함께 테스트할 PR: 조직/저장소#번호")
    parser.add_argument("--pr-body", default="")
    args = parser.parse_args()
    src, token = Path(args.src), os.environ.get("GH_TOKEN", "")
    components = tomllib.loads((src / "lab/lab.toml").read_text(encoding="utf-8")).get("components", {})
    pairs = [x.split("#") for x in args.together]
    if args.pr_body:
        pairs += TOGETHER.findall(Path(args.pr_body).read_text(encoding="utf-8"))
    refs = {repo: head_of(repo, int(number), token) for repo, number in pairs}
    own_name, _, own_path = args.own.partition("=")
    for name, item in components.items():
        folder = src / "components" / name
        shutil.rmtree(folder, ignore_errors=True)
        if name == own_name:
            shutil.copytree(own_path, folder, ignore=shutil.ignore_patterns(".git"))
            print(f"{name}: 이 PR의 코드")
            continue
        ref = refs.get(item["repo"], item.get("ref", "main"))
        fetch(item["repo"], ref, folder, token)
        print(f"{name}: {item['repo']} {ref}")


if __name__ == "__main__":
    main()
