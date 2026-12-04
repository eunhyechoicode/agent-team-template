#!/usr/bin/env python3
"""가상 사용자 장비 안에서 도는 쪽입니다. 표준 라이브러리만 씁니다. 판정은 하지 않고 증거만 모읍니다. 사용법: guest.py <job.json>
순서: 에이전트 설치, 웹 서비스 시작, MCP 기록기, 브라우저로 화면 열기, 에이전트에게 말하기, 화면과 데이터 확인."""
import json
import os
import shutil
import subprocess
import sys
import threading
import time
import traceback
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent
IS_WINDOWS = os.name == "nt"
LOCAL = urllib.request.build_opener(urllib.request.ProxyHandler({}))  # 장비 안 요청은 프록시를 타지 않습니다.
TAP_PORT, MODEL_PORT = 8791, 8792


class Tap(BaseHTTPRequestHandler):
    """에이전트와 MCP 사이에서 호출을 기록합니다. 제품 코드를 고치지 않고 무엇이 불렸는지 봅니다."""
    upstream, log = "", ""
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):
        pass

    def forward(self):
        size = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(size) if size else None
        headers = {k: v for k, v in self.headers.items() if k.lower() not in ("host", "content-length", "connection")}
        request = urllib.request.Request(self.upstream + self.path, body, headers, method=self.command)
        try:
            response = LOCAL.open(request, timeout=300)
        except urllib.error.HTTPError as exc:
            response = exc
        self.send_response(response.getcode() or 502)
        for key, value in response.headers.items():
            if key.lower() not in ("transfer-encoding", "connection", "content-length"):
                self.send_header(key, value)
        self.send_header("Connection", "close")
        self.end_headers()
        seen = b""
        while True:
            chunk = response.read1(8192) if hasattr(response, "read1") else response.read(8192)
            if not chunk:
                break
            seen += chunk
            self.wfile.write(chunk)
            self.wfile.flush()
        self.close_connection = True
        self.record(body, seen)

    def record(self, body, reply):
        try:
            message = json.loads(body or b"{}")
        except ValueError:
            return
        if message.get("method") not in ("tools/call", "tools/list"):
            return
        text = reply.decode("utf-8", "replace")
        error = '"isError":true' in text.replace(" ", "") or '"error":{' in text.replace(" ", "")
        row = {"method": message["method"], "tool": (message.get("params") or {}).get("name"), "args": (message.get("params") or {}).get("arguments"), "error": error, "reply": text[:2000]}
        with open(self.log, "a", encoding="utf-8") as f:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")

    do_GET = do_POST = do_DELETE = forward


def write_json(path, data):
    Path(path).write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")


def fill(value, run_id):
    """시나리오의 {run}을 실행 번호로 바꿉니다. 공용 스테이징에서도 자료가 섞이지 않습니다."""
    return json.loads(json.dumps(value, ensure_ascii=False).replace("{run}", run_id))


def which(name, *folders):
    return shutil.which(name, path=os.pathsep.join([str(x) for x in folders] + [os.environ.get("PATH", "")]))


def run_quiet(cmd, log, **kwargs):
    with open(log, "a", encoding="utf-8") as f:
        f.write(f"$ {' '.join(map(str, cmd))}\n")
        f.flush()
        return subprocess.run(cmd, stdout=f, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, **kwargs).returncode


def npm_install(package, folder, log):
    npm = which("npm")
    if not npm or run_quiet([npm, "install", "--prefix", str(folder), "--no-audit", "--no-fund", package], log):
        raise RuntimeError(f"npm 설치 실패: {package}")


def install_agent(job, tools, log):
    agent = job["agent"]
    if agent["version"] == "installed":
        path = which(agent["bin"])
    else:
        version = "latest" if agent["version"] == "latest" else agent["version"]
        folder = tools / "agent"
        npm_install(f"{agent['package']}@{version}", folder, log)
        path = which(agent["bin"], folder / "node_modules/.bin")
    if not path:
        raise RuntimeError(f"에이전트를 찾지 못했습니다: {agent['bin']}")
    return path


def install_browser(job, tools, log):
    """테스트 장비 이미지에 미리 넣어 두면 건너뜁니다. 웹 화면이 없는 제품은 page를 비웁니다."""
    folder = tools / "ui"
    npm_install(f"playwright@{job['browser']['version']}", folder, log)
    shutil.copy(HERE / "ui_watch.mjs", folder / "ui_watch.mjs")
    if os.environ.get("LAB_BROWSER_CHANNEL") or os.environ.get("PLAYWRIGHT_BROWSERS_PATH"):
        return folder
    cli = which("playwright", folder / "node_modules/.bin")
    if not IS_WINDOWS and sys.platform != "darwin" and shutil.which("sudo"):
        run_quiet(["sudo", "-n", "env", f"PATH={os.environ['PATH']}", cli, "install-deps", "chromium"], log)
    if run_quiet([cli, "install", "chromium"], log):
        raise RuntimeError("브라우저 설치 실패")
    return folder


def agent_env(job, tools):
    """모델을 어디로 보낼지 정합니다. 장비 안에는 진짜 API 키를 두지 않습니다."""
    env, model = {}, job["model"]
    name = job["agent"]["name"]
    mode = model["mode"]
    if name == "claude":
        env["COORD_NO_PLUGINS"] = "1"  # 저장소의 플러그인 설치 훅이 가상 사용자 세션에서 돌지 않게 합니다.
        if mode != "subscription":
            env["CLAUDE_CONFIG_DIR"] = str(tools / "claude-home")
            env["CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC"] = "1"
            env["CLAUDE_CODE_GATEWAY_HINT_HEADERS"] = "1"  # 게이트웨이 기록에 세션과 에이전트가 남습니다.
            env["ANTHROPIC_BASE_URL"] = model["base_url"]
        if mode == "scripted":
            env["ANTHROPIC_API_KEY"] = "lab"
            env["ENABLE_TOOL_SEARCH"] = "false"  # mock 모델의 응답은 도구 검색을 거치지 않습니다.
        elif mode == "gateway":
            env["ANTHROPIC_AUTH_TOKEN"] = model["token"]
    elif name == "codex":
        seed = tools.parent / "auth.json"
        if mode != "subscription" or seed.exists():
            env["CODEX_HOME"] = str(tools / "codex-home")
            os.makedirs(env["CODEX_HOME"], exist_ok=True)
        if mode != "subscription":
            env["LAB_KEY"] = model.get("token") or "lab"
        elif seed.exists():  # 구독 테스트입니다. 컨트롤러가 넣어 준 파일을 쓰고, 갱신된 파일은 끝나고 돌려줍니다.
            shutil.copy(seed, Path(env["CODEX_HOME"]) / "auth.json")
    elif name == "opencode":
        env["OPENCODE_DISABLE_AUTOUPDATE"] = "true"
    return {**env, **trace_env(job)}


def trace_env(job):
    """컨트롤러가 만든 추적 아래에 기록을 붙입니다. 추적 ID는 모든 에이전트에 넘기고, 보내는 설정은 Claude Code만 합니다.
    합성 데이터라 요청과 도구 내용까지 남깁니다. 이 변수들은 프로젝트 설정의 env로는 먹지 않아 실행 환경에 넣습니다."""
    trace = job.get("trace")
    if not trace:
        return {}
    env = {"TRACEPARENT": trace["traceparent"]}
    if job["agent"]["name"] == "claude":
        env.update({
            "CLAUDE_CODE_ENABLE_TELEMETRY": "1", "CLAUDE_CODE_ENHANCED_TELEMETRY_BETA": "1", "OTEL_TRACES_EXPORTER": "otlp",
            "OTEL_EXPORTER_OTLP_PROTOCOL": "http/protobuf", "OTEL_EXPORTER_OTLP_ENDPOINT": trace["endpoint"],
            "OTEL_LOG_USER_PROMPTS": "1", "OTEL_LOG_TOOL_DETAILS": "1", "OTEL_LOG_TOOL_CONTENT": "1",
            "CLAUDE_CODE_PROPAGATE_TRACEPARENT": "1",  # 게이트웨이 기록에도 같은 추적 ID가 남습니다.
        })
    return env


def agent_command(job, path, work, mcp_url):
    """에이전트마다 비대화형 실행 방법이 다릅니다. 새 에이전트는 여기에 추가합니다."""
    agent, model, name = job["agent"], job["model"], job["product"]["mcp_name"]
    say = job["scenario"]["say"]
    use_model = "lab-scripted" if model["mode"] == "scripted" and agent["name"] == "codex" else agent.get("model")
    if agent["name"] == "claude":
        write_json(work / ".lab-mcp.json", {"mcpServers": {name: {"type": "http", "url": mcp_url}}})
        cmd = [path, "-p", say, "--mcp-config", ".lab-mcp.json", "--strict-mcp-config", "--setting-sources", "project", "--allowedTools", f"mcp__{name}__*", "Skill", "--output-format", "stream-json", "--verbose", "--max-budget-usd", str(job["scenario"].get("budget_usd", 2))]
        return cmd + (["--model", use_model] if use_model else [])
    if agent["name"] == "codex":
        cmd = [path, "exec", "--json", "--skip-git-repo-check", "--ephemeral", "--sandbox", "workspace-write", "-c", f'mcp_servers.{name}.url="{mcp_url}"', "-c", f'mcp_servers.{name}.default_tools_approval_mode="approve"', "-c", 'approval_policy="never"']
        if model["mode"] != "subscription":
            cmd += ["-c", 'model_provider="lab"', "-c", 'model_providers.lab={name="lab",base_url="%s/v1",env_key="LAB_KEY",wire_api="responses"}' % model["base_url"]]
        return cmd + (["-m", use_model] if use_model else []) + [say]
    if agent["name"] == "opencode":
        config = {"mcp": {name: {"type": "remote", "url": mcp_url, "enabled": True}}, "permission": {"*": "allow"}, "share": "disabled", "autoupdate": False}
        if model["mode"] != "subscription":
            config["provider"] = {"anthropic": {"options": {"baseURL": f"{model['base_url']}/v1", "apiKey": model.get("token") or "lab"}}}
        write_json(work / "opencode.json", config)
        return [path, "run", "--format", "json"] + (["--model", use_model] if use_model else []) + [say]
    raise RuntimeError(f"모르는 에이전트입니다: {agent['name']}")


def install_skills(job, src, work):
    """Skill을 작업 폴더에 넣습니다. 세 에이전트가 모두 읽는 위치입니다. 플러그인 설치 테스트는 시나리오의 setup에 적습니다."""
    folder = src / job["product"].get("skills", "")
    if not job["product"].get("skills") or not folder.is_dir():
        return
    for target in (".claude/skills", ".agents/skills"):
        shutil.copytree(folder, work / target, dirs_exist_ok=True)


def wait_http(url, seconds):
    deadline = time.time() + seconds
    while time.time() < deadline:
        try:
            LOCAL.open(url, timeout=3)
            return True
        except (OSError, ValueError):
            time.sleep(0.5)
    return False


def read_path(data, path):
    for part in str(path).split(".") if path else []:
        data = data[int(part)] if isinstance(data, list) else data.get(part)
        if data is None:
            break
    return data


def probe_data(rows, base):
    """서버 데이터를 읽습니다. 파이프라인처럼 시간이 걸리는 일은 기다립니다."""
    results = []
    for row in rows:
        deadline, value, error = time.time() + row.get("wait_seconds", 0), None, None
        while True:
            try:
                with LOCAL.open(base + row["url"], timeout=10) as response:
                    value, error = read_path(json.loads(response.read()), row.get("path")), None
            except (OSError, ValueError, KeyError, IndexError) as exc:
                error = str(exc)
            if value == row.get("equals") or time.time() >= deadline:
                break
            time.sleep(1)
        results.append({"url": row["url"], "path": row.get("path"), "equals": row.get("equals"), "value": value, "error": error})
    return results


def rpc(url, message, session=None):
    headers = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream"}
    if session:
        headers["Mcp-Session-Id"] = session
    with LOCAL.open(urllib.request.Request(url, json.dumps(message).encode(), headers), timeout=30) as response:
        raw = response.read().decode("utf-8", "replace")
        session = response.headers.get("Mcp-Session-Id") or session
    for line in raw.splitlines():  # 응답이 이벤트 스트림으로 올 수 있습니다.
        if line.startswith("data:"):
            raw = line[5:]
            break
    return (json.loads(raw) if raw.strip() else {}), session


def read_tools(url):
    """MCP 도구 목록을 읽습니다. 장비 밖에서 계약(이름과 필수 인자)이 깨졌는지 봅니다."""
    init = {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "lab", "version": "1"}}
    _, session = rpc(url, {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": init})
    rpc(url, {"jsonrpc": "2.0", "method": "notifications/initialized"}, session)
    return rpc(url, {"jsonrpc": "2.0", "id": 2, "method": "tools/list"}, session)[0].get("result", {}).get("tools", [])


def main():
    root = Path(sys.argv[1]).resolve().parent
    job = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
    job["scenario"] = fill(job["scenario"], job["run_id"])
    evidence, tools, work, src = root / "evidence", root / "tools", root / "work", root / "src"
    for folder in (evidence, tools, work):
        folder.mkdir(parents=True, exist_ok=True)
    log = evidence / "setup.log"
    result, children, started = {"steps": {}, "error": None, "agent_exit": None}, [], time.time()
    product = job["product"]
    port = product.get("port", 8700)
    base = job.get("base_url") or f"http://127.0.0.1:{port}"

    def stamp(name):
        result["steps"][name] = round(time.time() - started, 1)

    def background(cmd, log_name, **kwargs):
        out = open(evidence / log_name, "a", encoding="utf-8")
        child = subprocess.Popen(cmd, stdout=out, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, **kwargs)
        children.append(child)
        return child

    try:
        path = install_agent(job, tools, log)
        version = subprocess.run([path, "--version"], capture_output=True, text=True, timeout=60, stdin=subprocess.DEVNULL)
        result["agent_version"] = (version.stdout or version.stderr).strip()[:100]
        stamp("에이전트 설치")

        if not job.get("base_url"):
            start = product["start"].replace("{port}", str(port)).replace("{python}", sys.executable)
            trace = {"OTEL_EXPORTER_OTLP_ENDPOINT": job["trace"]["endpoint"], "OTEL_EXPORTER_OTLP_PROTOCOL": "http/protobuf"} if job.get("trace") else {}  # 제품이 OTel을 쓰면 같은 추적에 붙습니다.
            background(start, "product.log", shell=True, cwd=src, env={**os.environ, "LAB_PORT": str(port), **trace})
            if not wait_http(base + product.get("health", "/"), product.get("start_seconds", 120)):
                raise RuntimeError("웹 서비스가 시작되지 않았습니다")
        stamp("웹 서비스 시작")

        if job["model"]["mode"] == "scripted":
            write_json(evidence / "script.json", job["scenario"].get("script", {}).get("steps", []))
            background([sys.executable, str(HERE / "fake_model.py"), str(evidence / "script.json"), str(MODEL_PORT), str(evidence / "model.log")], "fake_model.log", env={**os.environ, "LAB_MARKERS": ",".join(job["scenario"].get("expect", {}).get("model_saw", []))})
            job["model"]["base_url"] = f"http://127.0.0.1:{MODEL_PORT}"
            if not wait_http(f"http://127.0.0.1:{MODEL_PORT}/health", 120):
                raise RuntimeError("mock 모델이 시작되지 않았습니다")
        # opencode는 실제 폴더가 아니라 PWD를 읽습니다. SSH로 돌리면 홈 폴더가 남아 있어 설정을 찾지 못했습니다.
        env = {**os.environ, "PWD": str(work), **agent_env(job, tools), **job.get("agent_env", {})}

        write_json(evidence / "mcp_tools.json", read_tools(base + product["mcp"]))
        Tap.upstream, Tap.log = base, str(evidence / "mcp.jsonl")
        Path(Tap.log).touch()
        server = ThreadingHTTPServer(("127.0.0.1", TAP_PORT), Tap)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        mcp_url = f"http://127.0.0.1:{TAP_PORT}{product['mcp']}"

        stop_file, watcher = evidence / "ui.stop", None
        expect = job["scenario"].get("expect", {})
        if product.get("page"):
            ui = install_browser(job, tools, log)
            stamp("브라우저 준비")
            node = which("node")
            watcher = background([node, str(ui / "ui_watch.mjs"), base + product["page"], str(evidence), str(stop_file), json.dumps(expect.get("ui_text", []), ensure_ascii=False), str(expect.get("ui_wait_seconds", 20))], "ui_watch.log", cwd=ui)
            deadline = time.time() + 60
            while not (evidence / "ui.ready").exists() and time.time() < deadline and watcher.poll() is None:
                time.sleep(0.2)
            if not (evidence / "ui.ready").exists():
                raise RuntimeError("브라우저로 화면을 열지 못했습니다")

        install_skills(job, src, work)
        subprocess.run(["git", "init", "-q"], cwd=work, capture_output=True, stdin=subprocess.DEVNULL)
        cmd = agent_command(job, path, work, mcp_url)
        for line in (job["scenario"].get("setup", {}) or {}).get(job["agent"]["name"], []):
            run_quiet(line, log, shell=True, cwd=work, env=env)
        stamp("에이전트 준비")
        with open(evidence / "agent.out", "w", encoding="utf-8") as out, open(evidence / "agent.err", "w", encoding="utf-8") as err:
            try:
                result["agent_exit"] = subprocess.run(cmd, cwd=work, env=env, stdout=out, stderr=err, stdin=subprocess.DEVNULL, timeout=job["scenario"].get("timeout_seconds", 600)).returncode
            except subprocess.TimeoutExpired:
                result["agent_exit"] = "timeout"
        stamp("에이전트 실행")
        agent_log = Path.home() / ".local/share/opencode/log/opencode.log"
        if job["agent"]["name"] == "opencode" and agent_log.exists():
            shutil.copy(agent_log, evidence / "opencode.log")
        refreshed = tools / "codex-home/auth.json"
        if (root / "auth.json").exists() and refreshed.exists():
            (root / "auth-out").mkdir(exist_ok=True)
            shutil.copy(refreshed, root / "auth-out/auth.json")

        if watcher:
            stop_file.touch()
            try:
                watcher.wait(timeout=expect.get("ui_wait_seconds", 20) + 30)
            except subprocess.TimeoutExpired:
                result["error"] = "화면 확인이 끝나지 않았습니다"
        stamp("화면 확인")
        write_json(evidence / "data.json", probe_data(expect.get("data", []), base))
        stamp("데이터 확인")
        server.shutdown()
    except Exception as exc:  # 어디서 멈췄는지 증거로 남겨야 VM 밖에서 판정할 수 있습니다.
        result["error"] = f"{exc}"
        with open(log, "a", encoding="utf-8") as f:
            f.write(traceback.format_exc())
    finally:
        for child in children:
            child.terminate()
        write_json(evidence / "result.json", result)


if __name__ == "__main__":
    main()
