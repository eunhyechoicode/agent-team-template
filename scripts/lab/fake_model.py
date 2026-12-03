#!/usr/bin/env python3
"""미리 정해 둔 응답을 돌려주는 mock 모델입니다. 실제 에이전트가 키 없이 정해진 순서로 MCP 도구를 호출하게 합니다.
Anthropic Messages와 OpenAI Responses를 흉내 냅니다. 사용법: fake_model.py <단계 JSON 파일> <포트> [기록 파일]
단계 예: [{"tool": "set_title", "args": {"text": "봄"}}, {"say": "끝났습니다"}]"""
import json
import os
import sys
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

STEPS, LOG = [], None
MISSING = "LAB_TOOL_MISSING"


def tool_names(tools):
    """도구 이름을 모읍니다. 에이전트에 따라 이름공간 안에 묶여 옵니다."""
    names = []
    for tool in tools or []:
        names.append(tool.get("name") or tool.get("function", {}).get("name") or "")
        names += tool_names(tool.get("tools"))
    return [x for x in names if x]


def resolve(wanted, names):
    """에이전트마다 MCP 도구 이름에 접두어를 붙입니다. mcp__studio__set_title 같은 이름을 찾습니다."""
    for name in names:
        if name == wanted or name.endswith(f"__{wanted}") or name.endswith(f"_{wanted}"):
            return name
    return None


def choose(done, names):
    """끝난 도구 호출 수로 다음 단계를 고릅니다. 상태를 두지 않아 재시도에도 같은 응답을 합니다."""
    if not names:  # 제목 만들기 같은 부수 요청입니다.
        return {"say": "ok"}
    if done >= len(STEPS):
        return {"say": "끝났습니다."}
    step = STEPS[done]
    if "say" in step:
        return step
    name = resolve(step["tool"], names)
    return {"tool": name, "args": step.get("args", {})} if name else {"say": f"{MISSING}: {step['tool']}"}


def anthropic_events(step, model):
    usage = {"input_tokens": 10, "output_tokens": 1, "cache_creation_input_tokens": 0, "cache_read_input_tokens": 0}
    yield "message_start", {"type": "message_start", "message": {"id": f"msg_{uuid.uuid4().hex}", "type": "message", "role": "assistant", "model": model, "content": [], "stop_reason": None, "stop_sequence": None, "usage": usage}}
    if "tool" in step:
        yield "content_block_start", {"type": "content_block_start", "index": 0, "content_block": {"type": "tool_use", "id": f"toolu_{uuid.uuid4().hex}", "name": step["tool"], "input": {}}}
        yield "content_block_delta", {"type": "content_block_delta", "index": 0, "delta": {"type": "input_json_delta", "partial_json": json.dumps(step["args"], ensure_ascii=False)}}
    else:
        yield "content_block_start", {"type": "content_block_start", "index": 0, "content_block": {"type": "text", "text": ""}}
        yield "content_block_delta", {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": step["say"]}}
    yield "content_block_stop", {"type": "content_block_stop", "index": 0}
    yield "message_delta", {"type": "message_delta", "delta": {"stop_reason": "tool_use" if "tool" in step else "end_turn", "stop_sequence": None}, "usage": {"output_tokens": 5}}
    yield "message_stop", {"type": "message_stop"}


def anthropic_message(step, model):
    block = {"type": "tool_use", "id": f"toolu_{uuid.uuid4().hex}", "name": step["tool"], "input": step["args"]} if "tool" in step else {"type": "text", "text": step["say"]}
    return {"id": f"msg_{uuid.uuid4().hex}", "type": "message", "role": "assistant", "model": model, "content": [block], "stop_reason": "tool_use" if "tool" in step else "end_turn", "stop_sequence": None, "usage": {"input_tokens": 10, "output_tokens": 5}}


def responses_events(step, namespaces):
    rid = f"resp_{uuid.uuid4().hex}"
    yield "response.created", {"type": "response.created", "response": {"id": rid}}
    if "tool" in step:
        item = {"type": "function_call", "name": step["tool"], "arguments": json.dumps(step["args"], ensure_ascii=False), "call_id": f"call_{uuid.uuid4().hex}"}
        if step["tool"] in namespaces:  # 이름공간에 묶인 도구는 짧은 이름과 이름공간을 따로 돌려줍니다.
            item["namespace"], item["name"] = namespaces[step["tool"]]
    else:
        item = {"type": "message", "role": "assistant", "id": f"msg_{uuid.uuid4().hex}", "content": [{"type": "output_text", "text": step["say"]}]}
    yield "response.output_item.done", {"type": "response.output_item.done", "output_index": 0, "item": item}
    yield "response.completed", {"type": "response.completed", "response": {"id": rid, "usage": {"input_tokens": 10, "input_tokens_details": None, "output_tokens": 5, "output_tokens_details": None, "total_tokens": 15}}}


def namespace_map(tools):
    """이름공간 도구의 전체 이름과 (이름공간, 짧은 이름)을 잇습니다."""
    found = {}
    for tool in tools or []:
        if tool.get("type") == "namespace":
            for inner in tool.get("tools") or []:
                found[inner["name"]] = (tool["name"], inner["name"])
    return found


def seen_markers(raw):
    """Skill 설명처럼 모델에 전달돼야 할 글이 요청에 들어 있는지 봅니다. 없으면 Skill이 안 읽힌 것입니다."""
    text = raw.decode("utf-8", "replace")
    decoded = json.dumps(json.loads(raw), ensure_ascii=False) if raw else ""
    return [m for m in os.environ.get("LAB_MARKERS", "").split(",") if m and (m in text or m in decoded)]


def record(row):
    if LOG:
        with open(LOG, "a", encoding="utf-8") as f:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):
        pass

    def send_json(self, data, code=200):
        raw = json.dumps(data, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def send_events(self, events):
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Connection", "close")
        self.end_headers()
        for name, data in events:
            self.wfile.write(f"event: {name}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n".encode())
            self.wfile.flush()
        self.close_connection = True

    def do_GET(self):
        record({"get": self.path})
        self.send_json({"object": "list", "data": [], "models": []})

    def do_HEAD(self):
        self.send_response(200)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_POST(self):
        raw = self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}"
        body = json.loads(raw)
        path = self.path.split("?")[0]
        saw = seen_markers(raw)
        if path.endswith("/count_tokens"):
            self.send_json({"input_tokens": 10})
        elif path.endswith("/messages"):
            names = tool_names(body.get("tools"))
            done = sum(1 for m in body.get("messages", []) if isinstance(m.get("content"), list) for b in m["content"] if isinstance(b, dict) and b.get("type") == "tool_result")
            step = choose(done, names)
            record({"api": "anthropic", "done": done, "tools": names, "reply": step, "saw": saw})
            model = body.get("model", "lab")
            self.send_events(anthropic_events(step, model)) if body.get("stream") else self.send_json(anthropic_message(step, model))
        elif path.endswith("/responses"):
            names = tool_names(body.get("tools"))
            done = sum(1 for i in body.get("input", []) if isinstance(i, dict) and i.get("type") == "function_call_output")
            step = choose(done, names)
            record({"api": "responses", "done": done, "tools": names, "reply": step, "saw": saw})
            self.send_events(responses_events(step, namespace_map(body.get("tools"))))
        else:
            record({"unknown": path})
            self.send_json({"error": {"type": "not_found", "message": path}}, 404)


def main():
    global STEPS, LOG
    STEPS = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
    LOG = sys.argv[3] if len(sys.argv) > 3 else None
    ThreadingHTTPServer(("127.0.0.1", int(sys.argv[2])), Handler).serve_forever()


if __name__ == "__main__":
    main()
