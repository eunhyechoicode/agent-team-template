#!/usr/bin/env python3
"""테스트 환경을 보여 주는 작은 웹 서비스입니다. 실제 제품 대신 씁니다. MCP로 명령하면 화면이 바뀌고, 데이터를 읽고, 파이프라인이 실행됩니다.
사용법: server.py <포트>"""
import json
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

STATE = {"title": "새 스튜디오", "items": [], "pipelines": {}}
LOCK = threading.Lock()
PAGE = """<!doctype html><meta charset="utf-8"><title>Studio</title>
<h1 id="title"></h1><ul id="items"></ul><div id="pipelines"></div>
<script>
async function draw() {
  const s = await (await fetch('/api/state')).json();
  document.getElementById('title').textContent = s.title;
  document.getElementById('items').innerHTML = s.items.map(x => '<li>' + x + '</li>').join('');
  document.getElementById('pipelines').innerHTML = Object.entries(s.pipelines).map(([k, v]) => '<p>' + k + ': ' + v.status + '</p>').join('');
}
setInterval(draw, 300); draw();
</script>"""
TOOLS = [
    {"name": "set_title", "description": "화면의 제목을 바꿉니다.", "inputSchema": {"type": "object", "properties": {"text": {"type": "string"}}, "required": ["text"]}},
    {"name": "add_item", "description": "화면의 목록에 항목을 더합니다.", "inputSchema": {"type": "object", "properties": {"name": {"type": "string"}}, "required": ["name"]}},
    {"name": "list_items", "description": "서버에 있는 항목을 읽습니다.", "inputSchema": {"type": "object", "properties": {}}},
    {"name": "run_pipeline", "description": "파이프라인을 시작합니다.", "inputSchema": {"type": "object", "properties": {"name": {"type": "string"}}, "required": ["name"]}},
    {"name": "pipeline_status", "description": "파이프라인 상태를 읽습니다.", "inputSchema": {"type": "object", "properties": {"name": {"type": "string"}}, "required": ["name"]}},
]


def finish(name):
    time.sleep(1)
    with LOCK:
        STATE["pipelines"][name] = {"status": "done", "output": f"{name}.out"}


def call_tool(name, args):
    with LOCK:
        if name == "set_title":
            STATE["title"] = args["text"]
            return f"제목을 '{args['text']}'(으)로 바꿨습니다."
        if name == "add_item":
            STATE["items"].append(args["name"])
            return f"항목 {len(STATE['items'])}개"
        if name == "list_items":
            return json.dumps(STATE["items"], ensure_ascii=False)
        if name == "run_pipeline":
            STATE["pipelines"][args["name"]] = {"status": "running"}
            threading.Thread(target=finish, args=(args["name"],), daemon=True).start()
            return "시작했습니다."
        if name == "pipeline_status":
            return json.dumps(STATE["pipelines"].get(args["name"], {"status": "none"}), ensure_ascii=False)
    raise KeyError(name)


def rpc(message):
    method, params = message.get("method"), message.get("params") or {}
    if method == "initialize":
        return {"protocolVersion": params.get("protocolVersion", "2025-06-18"), "capabilities": {"tools": {}}, "serverInfo": {"name": "studio", "version": "0.1"}}
    if method == "tools/list":
        return {"tools": TOOLS}
    if method == "tools/call":
        return {"content": [{"type": "text", "text": call_tool(params["name"], params.get("arguments") or {})}]}
    if method == "ping":
        return {}
    return None


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def send(self, raw, kind="application/json", code=200):
        raw = raw if isinstance(raw, bytes) else json.dumps(raw, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        if self.path == "/health":
            self.send({"ok": True})
        elif self.path == "/api/state":
            with LOCK:
                self.send(STATE)
        elif self.path.startswith("/api/pipelines/"):
            with LOCK:
                self.send(STATE["pipelines"].get(self.path.rsplit("/", 1)[1], {"status": "none"}))
        elif self.path == "/":
            self.send(PAGE.encode(), "text/html; charset=utf-8")
        else:
            self.send({"error": "없음"}, code=404 if self.path != "/mcp" else 405)

    def do_POST(self):
        message = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
        if self.path != "/mcp":
            self.send({"error": "없음"}, code=404)
        elif "id" not in message:  # 알림에는 답하지 않습니다.
            self.send(b"", code=202)
        else:
            result = rpc(message)
            if result is None:
                self.send({"jsonrpc": "2.0", "id": message["id"], "error": {"code": -32601, "message": "없는 메서드"}})
            else:
                self.send({"jsonrpc": "2.0", "id": message["id"], "result": result})


if __name__ == "__main__":
    ThreadingHTTPServer(("127.0.0.1", int(sys.argv[1])), Handler).serve_forever()
