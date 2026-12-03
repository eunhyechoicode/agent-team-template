#!/usr/bin/env python3
"""가상 사용자 테스트를 돌리고 장비 밖에서 판정합니다. Python 3.11 이상. 설정은 lab/lab.toml, 시나리오는 lab/scenarios/*.toml입니다.
사용법: lab.py run <시나리오> --agent codex --machine docker --model scripted [--src 폴더] [--out 폴더]
       lab.py suite pr|night|release|release-os [--src 폴더] [--out 폴더]
       lab.py check <증거 폴더> <시나리오>
모델: scripted는 mock 모델의 미리 정해 둔 응답(키 없음), gateway는 LAB_GATEWAY_URL을 거치는 실제 모델, subscription은 구독 로그인입니다."""
import argparse
import json
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
import tomllib
import urllib.parse
import urllib.request
import uuid
from pathlib import Path

HERE = Path(__file__).resolve().parent


def sh(cmd, **kwargs):
    return subprocess.run(cmd, text=True, stdin=subprocess.DEVNULL, **kwargs)


class Local:
    """이 컴퓨터에서 바로 돌립니다. 격리되지 않으므로 시나리오를 만들 때만 씁니다."""

    def __init__(self, name, cfg):
        self.root = Path(tempfile.mkdtemp(prefix=f"{name}-"))
        self.python = sys.executable

    def up(self):
        pass

    def put(self, local):
        shutil.copytree(local, self.root / "job", dirs_exist_ok=True)

    def run(self, args, timeout):
        return sh([self.python if a == "{python}" else str(self.root / a) if a.startswith("job/") else a for a in args], timeout=timeout)

    def get(self, remote, local):
        shutil.copytree(self.root / remote, local, dirs_exist_ok=True)

    def down(self):
        shutil.rmtree(self.root, ignore_errors=True)


class Docker:
    """새 컨테이너에서 돌립니다. PR 테스트에 씁니다. 안에 시크릿이 없어 CI VM 위에서 돌려도 됩니다."""

    def __init__(self, name, cfg):
        self.name, self.image = name, cfg["image"]
        self.python = cfg.get("python", "python3")

    def up(self):
        sh(["docker", "run", "-d", "--name", self.name, "--add-host", "host.docker.internal:host-gateway", self.image, "sleep", "86400"], check=True, capture_output=True)
        sh(["docker", "exec", self.name, "mkdir", "-p", "/lab"], check=True)

    def put(self, local):
        sh(["docker", "exec", self.name, "mkdir", "-p", "/lab/job"], check=True)
        sh(["docker", "cp", f"{local}/.", f"{self.name}:/lab/job"], check=True, capture_output=True)

    def run(self, args, timeout):
        return sh(["docker", "exec", "-w", "/lab", self.name] + [self.python if a == "{python}" else a for a in args], timeout=timeout)

    def get(self, remote, local):
        Path(local).mkdir(parents=True, exist_ok=True)
        sh(["docker", "cp", f"{self.name}:/lab/{remote}/.", str(local)], check=False, capture_output=True)

    def down(self):
        sh(["docker", "rm", "-f", self.name], capture_output=True)


class Ssh:
    """새 VM을 띄우고 SSH로 돌립니다. up 명령이 user@host[:port]를 출력합니다. Tart, QEMU, Hyper-V를 같은 방법으로 씁니다."""

    def __init__(self, name, cfg):
        self.name, self.cfg, self.target, self.port, self.forward = name, cfg, None, "22", []
        self.python = cfg.get("python", "python3")
        self.options = ["-o", "StrictHostKeyChecking=no", "-o", "UserKnownHostsFile=/dev/null", "-o", "LogLevel=ERROR", "-o", "ConnectTimeout=20"] + shlex.split(cfg.get("ssh_args", ""))
        if cfg.get("key"):
            self.options += ["-i", os.path.expanduser(cfg["key"])]

    def up(self):
        out = sh(self.cfg["up"].replace("{name}", self.name), shell=True, check=True, capture_output=True, timeout=self.cfg.get("up_seconds", 600)).stdout.strip().splitlines()[-1]
        self.target, _, port = out.partition(":")
        self.port = port or "22"
        for _ in range(60):  # 주소를 받아도 SSH는 조금 뒤에 열립니다.
            if sh(["ssh", "-p", self.port] + self.options + [self.target, "true"], capture_output=True).returncode == 0:
                return
            time.sleep(3)
        raise subprocess.CalledProcessError(1, "ssh", stderr=f"SSH가 열리지 않았습니다: {self.target}")

    def put(self, local):
        sh(["scp", "-q", "-r", "-P", self.port] + self.options + [str(local), f"{self.target}:job"], check=True)

    def run(self, args, timeout):
        tunnels = ["-o", "ExitOnForwardFailure=yes"] + self.forward if self.forward else []
        return sh(["ssh", "-p", self.port] + self.options + tunnels + [self.target, " ".join(shlex.quote(self.python if a == "{python}" else a) for a in args)], timeout=timeout)

    def get(self, remote, local):
        Path(local).parent.mkdir(parents=True, exist_ok=True)
        sh(["scp", "-q", "-r", "-P", self.port] + self.options + [f"{self.target}:{remote}", str(local)], check=False)

    def down(self):
        sh(self.cfg["down"].replace("{name}", self.name), shell=True, capture_output=True)


DRIVERS = {"local": Local, "docker": Docker, "ssh": Ssh}


def load_config(src):
    """제품 설정(lab.toml)은 테스트할 코드의 것을, 장비와 일정(machines.toml)은 이 스크립트가 있는 main의 것을 씁니다.
    PR이 장비 명령을 고쳐 컨트롤러에서 실행하지 못하게 하려는 것입니다."""
    cfg = tomllib.loads((Path(src) / "lab/lab.toml").read_text(encoding="utf-8"))
    trusted = HERE.parents[1] / "lab/machines.toml"
    if not trusted.exists():
        trusted = Path(src) / "lab/machines.toml"
    return {**cfg, **tomllib.loads(trusted.read_text(encoding="utf-8"))}


def load_scenario(src, name):
    path = Path(name) if Path(name).suffix else Path(src) / "lab/scenarios" / f"{name}.toml"
    return tomllib.loads(path.read_text(encoding="utf-8")), path.stem


def suite_scenarios(src, suite, model):
    """이 일정에 돌릴 시나리오입니다. 계약만 먼저 올린 대기 중(pending) 시나리오는 구현 PR이 pending을 지울 때까지 건너뜁니다."""
    picked = []
    for path in sorted((Path(src) / "lab/scenarios").glob("*.toml")):
        scenario, name = load_scenario(src, str(path))
        if suite not in scenario.get("suites", ["pr", "night", "release"]):
            continue
        if scenario.get("pending"):
            print(f"{name}: 대기 중이라 건너뜁니다")
            continue
        if model == "scripted" and not scenario.get("script"):
            continue
        picked.append((scenario, name))
    return picked


def read_json(path, default):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def contract_problems(tools, contract):
    """MCP 도구의 계약을 비교합니다. 도구나 인자가 늘어난 것은 괜찮고, 없어지거나 필수 인자가 늘면 깨진 것입니다.
    "pending": true인 도구는 계약만 먼저 올린 것이라 구현될 때까지 비교하지 않습니다."""
    if tools is None or contract is None:
        return []
    now, problems = {t["name"]: t for t in tools}, []
    for old in contract:
        if old.get("pending"):
            continue
        tool = now.get(old["name"])
        if tool is None:
            problems.append(f"MCP 계약 깨짐: 도구가 없어짐: {old['name']}")
            continue
        schema, was = tool.get("inputSchema") or {}, old.get("inputSchema") or {}
        for arg in set(schema.get("required") or []) - set(was.get("required") or []):
            problems.append(f"MCP 계약 깨짐: {old['name']}에 필수 인자가 늘어남: {arg}")
        for arg in set(was.get("properties") or {}) - set(schema.get("properties") or {}):
            problems.append(f"MCP 계약 깨짐: {old['name']}의 인자가 없어짐: {arg}")
    return problems


def check(evidence, scenario, contract=None):
    """증거만 보고 판정합니다. 장비 안에서 판정하지 않습니다. 문제 목록을 돌려줍니다."""
    evidence, problems = Path(evidence), []
    expect = scenario.get("expect", {})
    result = read_json(evidence / "result.json", None)
    if result is None:
        return ["장비에서 결과를 받지 못했습니다"]
    if result.get("error"):
        problems.append(f"장비 안에서 멈춤: {result['error']}")
    if result.get("agent_exit") != 0:
        problems.append(f"에이전트 종료 코드: {result.get('agent_exit')}")
    calls = []
    if (evidence / "mcp.jsonl").exists():
        calls = [json.loads(x) for x in (evidence / "mcp.jsonl").read_text(encoding="utf-8").splitlines() if x.strip()]
    tools = [c.get("tool") for c in calls if c.get("method") == "tools/call"]
    for name in expect.get("mcp_calls", []):
        if name not in tools:
            problems.append(f"MCP 도구가 불리지 않음: {name} (불린 도구: {tools})")
    for name in expect.get("mcp_not", []):
        if name in tools:
            problems.append(f"불리면 안 되는 MCP 도구가 불림: {name}")
    for call in calls:
        if call.get("method") == "tools/call" and call.get("error"):
            problems.append(f"MCP 도구 실패: {call.get('tool')}: {str(call.get('reply'))[:200]}")
    ui = read_json(evidence / "ui.json", None)
    if expect.get("ui_text") or expect.get("ui_not"):
        if ui is None:
            problems.append("화면 기록이 없습니다")
        else:
            for text in expect.get("ui_text", []):
                if text not in ui["text"]:
                    problems.append(f"화면에 없음: {text}")
            for text in expect.get("ui_not", []):
                if text in ui["text"]:
                    problems.append(f"화면에 있으면 안 됨: {text}")
    if ui and ui.get("errors") and not expect.get("ui_errors_allowed"):
        problems.append(f"브라우저 오류: {ui['errors'][:3]}")
    for row in read_json(evidence / "data.json", []):
        if row.get("value") != row.get("equals"):
            problems.append(f"서버 데이터가 다름: {row['url']} {row.get('path')}: 기대 {row.get('equals')!r}, 실제 {row.get('value')!r} {row.get('error') or ''}".rstrip())
    problems += contract_problems(read_json(evidence / "mcp_tools.json", None), contract)
    saw = set()
    if (evidence / "model.log").exists():
        for line in (evidence / "model.log").read_text(encoding="utf-8").splitlines():
            saw |= set(json.loads(line).get("saw") or [])
    for marker in expect.get("model_saw", []):
        if (evidence / "model.log").exists() and marker not in saw:
            problems.append(f"모델에 전달되지 않음: {marker}")
    return problems


def fill(scenario, run_id):
    return json.loads(json.dumps(scenario, ensure_ascii=False).replace("{run}", run_id))


def machine_url(url, machine_cfg, box):
    """컨트롤러에서 닿는 주소를 장비 안에서 쓸 주소로 바꿉니다. 게이트웨이와 같은 길입니다. VM은 SSH 터널, 컨테이너는 gateway_host입니다."""
    where = urllib.parse.urlsplit(url)
    port = where.port or 80
    if machine_cfg["driver"] == "ssh":
        box.forward += ["-R", f"{port}:{where.hostname}:{port}"]
        return f"http://127.0.0.1:{port}{where.path}"
    if where.hostname in ("127.0.0.1", "localhost") and machine_cfg.get("gateway_host"):
        return f"{where.scheme}://{machine_cfg['gateway_host']}:{port}{where.path}"
    return url


def otel_value(value):
    if isinstance(value, bool):
        return {"boolValue": value}
    if isinstance(value, list):
        return {"arrayValue": {"values": [otel_value(v) for v in value]}}
    return {"stringValue": str(value)}


def send_trace(trace, row, scenario, run_id, started):
    """판정을 추적의 맨 위 스팬(root span)으로 보냅니다. 에이전트가 장비 안에서 보낸 기록이 이 아래에 붙습니다.
    Langfuse에서 이름은 시나리오, 태그는 에이전트, 모델, 통과 여부, 입력은 사용자가 한 말, 출력은 판정입니다. 보내지 못해도 테스트 결과는 그대로입니다."""
    attrs = {
        "langfuse.trace.tags": [row["agent"], row["model"], "pass" if row["ok"] else "fail"],
        "langfuse.observation.input": json.dumps(scenario.get("say", ""), ensure_ascii=False),
        "langfuse.observation.output": json.dumps({"ok": row["ok"], "problems": row["problems"]}, ensure_ascii=False),
        "langfuse.trace.metadata.run_id": run_id,
        "langfuse.trace.metadata.machine": row["machine"],
        "langfuse.trace.metadata.agent_version": row.get("agent_version") or "",
        "langfuse.trace.metadata.evidence": row["evidence"],
    }
    if os.environ.get("GITHUB_RUN_ID"):  # 증거는 이 실행의 산출물에 있습니다. 세션은 Claude Code가 자기 세션 ID로 붙입니다.
        attrs["langfuse.trace.metadata.ci_run"] = f"{os.environ.get('GITHUB_SERVER_URL', 'https://github.com')}/{os.environ.get('GITHUB_REPOSITORY', '')}/actions/runs/{os.environ['GITHUB_RUN_ID']}"
    span = {
        "traceId": trace["id"], "spanId": trace["span"], "name": row["scenario"], "kind": 1,
        "startTimeUnixNano": str(int(started * 1e9)), "endTimeUnixNano": str(time.time_ns()),
        "attributes": [{"key": key, "value": otel_value(value)} for key, value in attrs.items()],
        "status": {"code": 1} if row["ok"] else {"code": 2, "message": row["problems"][0][:500]},
    }
    body = {"resourceSpans": [{"resource": {"attributes": [{"key": "service.name", "value": {"stringValue": "lab"}}]}, "scopeSpans": [{"scope": {"name": "lab"}, "spans": [span]}]}]}
    request = urllib.request.Request(trace["endpoint"] + "/v1/traces", json.dumps(body, ensure_ascii=False).encode(), {"Content-Type": "application/json"})
    try:
        urllib.request.urlopen(request, timeout=10).close()
    except OSError as exc:
        print(f"  기록 서버에 보내지 못했습니다: {exc}")


def run_one(cfg, src, scenario, name, agent, machine, model, out, version="pinned"):
    """장비를 새로 띄워 시나리오 하나를 돌립니다. 끝나면 장비를 지웁니다."""
    run_id = uuid.uuid4().hex[:8]
    machine_cfg = cfg["machines"][machine]
    box = DRIVERS[machine_cfg["driver"]](f"lab-{run_id}", machine_cfg)
    job = {
        "run_id": run_id, "scenario": scenario, "product": cfg["product"],
        "agent": {"name": agent, "bin": agent, **cfg["agents"][agent]},
        "model": {"mode": model}, "browser": cfg.get("browser", {}), "base_url": os.environ.get("LAB_BASE_URL") or None,
        "agent_env": json.loads(os.environ.get("LAB_AGENT_ENV") or "{}"),
    }
    if version != "pinned" or os.environ.get("LAB_AGENT_VERSION"):  # latest는 에이전트 새 버전을 먼저 테스트합니다.
        job["agent"]["version"] = os.environ.get("LAB_AGENT_VERSION") or version
    if model == "gateway":
        port = os.environ.get("LAB_GATEWAY_PORT", "8790")
        host = machine_cfg.get("gateway_host", "127.0.0.1")
        job["model"].update(base_url=f"http://{host}:{port}", token=os.environ.get("LAB_GATEWAY_TOKEN", ""))
        if machine_cfg["driver"] == "ssh":  # 게이트웨이는 컨트롤러 안에만 열고 SSH로 VM까지 잇습니다. VM의 네트워크 구성과 상관없이 같은 주소입니다.
            box.forward += ["-R", f"{port}:127.0.0.1:{port}"]
    trace, wanted = None, cfg.get("trace") or {}
    if wanted.get("endpoint") and model in wanted.get("models", ["gateway", "subscription"]):  # 테스트 하나를 추적 하나로 잇습니다.
        trace = {"id": os.urandom(16).hex(), "span": os.urandom(8).hex(), "endpoint": wanted["endpoint"].rstrip("/")}
        job["trace"] = {"traceparent": f"00-{trace['id']}-{trace['span']}-01", "endpoint": machine_url(trace["endpoint"], machine_cfg, box)}
    folder = Path(out) / f"{name}-{agent}-{machine}-{model}" if version == "pinned" else Path(out) / f"{name}-{agent}-{version}-{machine}-{model}"
    shutil.rmtree(folder, ignore_errors=True)
    started = time.time()
    stage = tempfile.mkdtemp(prefix="lab-stage-")
    try:
        shutil.copytree(Path(src), Path(stage) / "src", ignore=shutil.ignore_patterns(".git", "node_modules", "__pycache__", ".venv"))
        shutil.copytree(HERE, Path(stage) / "scripts/lab", ignore=shutil.ignore_patterns("__pycache__"))
        Path(stage, "job.json").write_text(json.dumps(job, ensure_ascii=False, indent=1), encoding="utf-8")
        codex_auth = os.environ.get("LAB_CODEX_AUTH") if model == "subscription" and agent == "codex" else None
        if codex_auth:
            shutil.copy(codex_auth, Path(stage, "auth.json"))
        box.up()
        box.put(stage)
        run = box.run(["{python}", "job/scripts/lab/guest.py", "job/job.json"], machine_cfg.get("timeout_seconds", 1800))
        box.get("job/evidence", folder)
        if codex_auth:  # 갱신된 로그인을 보관합니다. 파일 하나는 한 번에 한 장비만 씁니다.
            back = Path(stage, "auth-back")
            box.get("job/auth-out", back)
            if read_json(back / "auth.json", None):
                shutil.copy(back / "auth.json", codex_auth)
        contract = read_json(Path(src) / cfg["product"]["contract"], None) if cfg["product"].get("contract") else None
        problems = check(folder, fill(scenario, run_id), contract)
        if run.returncode:
            problems.insert(0, f"guest.py 종료 코드 {run.returncode}")
    except subprocess.TimeoutExpired:
        problems = ["장비 시간 초과"]
    except subprocess.CalledProcessError as exc:
        problems = [f"장비를 띄우지 못했습니다: {exc.stderr or exc}"]
    finally:
        box.down()
        shutil.rmtree(stage, ignore_errors=True)
    result = read_json(folder / "result.json", {})
    row = {"scenario": name, "title": scenario.get("name", name), "agent": agent, "agent_version": result.get("agent_version"), "machine": machine, "model": model, "ok": not problems, "problems": problems, "seconds": round(time.time() - started), "steps": result.get("steps"), "evidence": str(folder)}
    if trace:
        send_trace(trace, row, fill(scenario, run_id), run_id, started)
    return row


def attempts_for(scenario, model):
    return scenario.get("attempts", 1 if model == "scripted" else 2)


def run_with_retries(cfg, src, scenario, name, agent, machine, model, out, version="pinned"):
    """실제 모델은 확률적이라 실패하면 한 번 더 돌립니다. 두 번째에 통과하면 흔들림으로 표시합니다."""
    row = {}
    for attempt in range(1, attempts_for(scenario, model) + 1):
        row = run_one(cfg, src, scenario, name, agent, machine, model, out, version)
        row["attempt"] = attempt
        print(f"{'통과' if row['ok'] else '실패'} {name} {agent} {machine} {model} {row['seconds']}초 ({attempt}회차)")
        for problem in row["problems"]:
            print(f"  - {problem}")
        if row["ok"]:
            return row
    return row


def write_report(rows, out):
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    (out / "summary.json").write_text(json.dumps(rows, ensure_ascii=False, indent=1), encoding="utf-8")
    findings = [{"title": f"가상 사용자 테스트 실패: {r['scenario']} ({r['agent']}, {r['machine']})", "detail": "; ".join(r["problems"])[:1500], "evidence": r["evidence"]} for r in rows if not r["ok"]]
    (out / "lab.findings.json").write_text(json.dumps(findings, ensure_ascii=False, indent=1), encoding="utf-8")
    lines = ["| 시나리오 | 에이전트 | 장비 | 모델 | 결과 | 초 |", "|---|---|---|---|---|---|"]
    for r in rows:
        mark = "통과" if r["ok"] and r.get("attempt", 1) == 1 else "흔들림" if r["ok"] else "실패"
        lines.append(f"| {r['title']} | {r['agent']} {r.get('agent_version') or ''} | {r['machine']} | {r['model']} | {mark} | {r['seconds']} |")
    text = "\n".join(lines) + "\n"
    for r in rows:
        if not r["ok"]:
            text += f"\n**실패: {r['title']} ({r['agent']}, {r['machine']})**\n" + "".join(f"- {p}\n" for p in r["problems"])
    (out / "summary.md").write_text(text, encoding="utf-8")
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as f:
            f.write(text)
    return 0 if all(r["ok"] for r in rows) else 1


def main():
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[attr-defined]
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="command", required=True)
    one = sub.add_parser("run")
    one.add_argument("scenario")
    one.add_argument("--agent", required=True)
    one.add_argument("--machine", required=True)
    one.add_argument("--model", default="scripted", choices=["scripted", "gateway", "subscription"])
    suite = sub.add_parser("suite")
    suite.add_argument("name")
    suite.add_argument("--model", help="키가 없으면 scripted로 내려서 돌립니다")
    for item in (one, suite):
        item.add_argument("--src", default=".")
        item.add_argument("--out", default="lab-out")
    judge = sub.add_parser("check")
    judge.add_argument("evidence")
    judge.add_argument("scenario")
    judge.add_argument("--src", default=".")
    args = parser.parse_args()
    cfg = load_config(args.src)
    if args.command == "check":
        problems = check(args.evidence, load_scenario(args.src, args.scenario)[0])
        print("\n".join(problems) or "통과")
        return 1 if problems else 0
    if args.command == "run":
        scenario, name = load_scenario(args.src, args.scenario)
        rows = [run_with_retries(cfg, args.src, scenario, name, args.agent, args.machine, args.model, args.out)]
        return write_report(rows, args.out)
    plan, rows = cfg["suite"][args.name], []
    model = args.model or plan["model"]
    for scenario, name in suite_scenarios(args.src, args.name, model):
        for agent in plan["agents"]:
            for machine in plan["machines"]:
                for version in plan.get("versions", ["pinned"]):
                    rows.append(run_with_retries(cfg, args.src, scenario, name, agent, machine, model, args.out, version))
    return write_report(rows, args.out)


if __name__ == "__main__":
    sys.exit(main())
