#!/usr/bin/env python3
"""진짜 API 키를 장비 밖에 두는 중계기입니다. VM의 에이전트는 실행마다 새로 만든 토큰만 갖습니다.
요청을 그대로 넘기고 키만 바꿉니다. 사용법: gateway.py <포트> [묶을 주소]
환경 변수: ANTHROPIC_API_KEY, OPENAI_API_KEY(진짜 키), LAB_GATEWAY_TOKEN(실행 토큰), LAB_GATEWAY_MAX_REQUESTS(기본 2000),
LAB_GATEWAY_MAX_TOKENS(기본 5천만, 캐시 포함, 넘으면 다음 요청부터 막음), LAB_GATEWAY_MAX_BODY(요청 본문 바이트, 기본 32MiB), LAB_GATEWAY_LOG"""
import hmac
import json
import os
import re
import sys
import threading
import time
import urllib.error
import urllib.request
from urllib.parse import urlsplit
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

UPSTREAM = {"anthropic": os.environ.get("LAB_ANTHROPIC_URL", "https://api.anthropic.com"), "openai": os.environ.get("LAB_OPENAI_URL", "https://api.openai.com")}
DROP = {"host", "content-length", "connection", "authorization", "x-api-key", "accept-encoding"}
LOCK = threading.Lock()
COUNT, USED = [0], [0]
USAGE = ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens", "output_tokens")
# 누가 보낸 요청인지입니다. Claude Code는 CLAUDE_CODE_GATEWAY_HINT_HEADERS=1이면 세션과 에이전트를, 추적을 켜면 traceparent를 보냅니다.
WHO = {"session": "x-claude-code-session-id", "agent": "x-claude-code-agent-id", "parent_agent": "x-claude-code-parent-agent-id"}


def real_key(name):
    return os.environ.get("ANTHROPIC_API_KEY" if name == "anthropic" else "OPENAI_API_KEY", "")


def limit(name, default):
    return int(os.environ.get(name) or default)  # 저장소 변수가 비어 있으면 기본값입니다.


def same_origin(url, base):
    """scheme과 host(포트 포함)가 상위 서버와 같아야 진짜 키를 붙여 보냅니다."""
    a, b = urlsplit(url), urlsplit(base)
    return (a.scheme, a.netloc) == (b.scheme, b.netloc)


class NoRedirect(urllib.request.HTTPRedirectHandler):
    """redirect를 따라가면 진짜 키가 다른 host로 갈 수 있습니다. 3xx는 그대로 돌려줍니다."""

    def redirect_request(self, *args):
        return None


OPENER = urllib.request.build_opener(NoRedirect)


def read_usage(text):
    """응답의 토큰 수입니다. 스트리밍이면 입력은 앞(message_start)에, 출력은 끝(message_delta)에 있습니다."""
    return {k: int(v[-1]) for k in USAGE if (v := re.findall(rf'"{k}":\s*(\d+)', text))}


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):
        pass

    def who(self):
        found = {key: self.headers[header] for key, header in WHO.items() if self.headers.get(header)}
        parts = (self.headers.get("traceparent") or "").split("-")
        if len(parts) == 4:  # Langfuse의 추적 ID와 같습니다.
            found["trace_id"] = parts[1]
        return found

    def log(self, row):
        if os.environ.get("LAB_GATEWAY_LOG"):
            with open(os.environ["LAB_GATEWAY_LOG"], "a", encoding="utf-8") as f:
                f.write(json.dumps({**row, "path": self.path, **self.who()}, ensure_ascii=False) + "\n")

    def refuse(self, code, text):
        self.log({"code": code, "error": text})
        raw = json.dumps({"type": "error", "error": {"type": "gateway", "message": text}}).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)
        self.close_connection = True  # 읽지 않은 본문이 남아 있을 수 있어 연결을 닫습니다.

    def forward(self):
        # 본문을 읽기 전에 토큰부터 확인합니다. 토큰이 없는 쪽이 메모리나 연결을 붙잡지 못하게 합니다.
        token = self.headers.get("x-api-key") or (self.headers.get("Authorization") or "").removeprefix("Bearer ")
        expected = os.environ.get("LAB_GATEWAY_TOKEN", "")
        # 맞은 글자 수와 상관없이 같은 시간이 걸리게 비교합니다. 응답 시간으로 토큰을 알아낼 수 없습니다.
        if not expected or not hmac.compare_digest(token.encode(), expected.encode()):
            return self.refuse(401, "실행 토큰이 맞지 않습니다")
        raw_size = self.headers.get("Content-Length") or "0"
        if not re.fullmatch(r"[0-9]+", raw_size):  # 음수는 "끝날 때까지 읽기"가 되어 연결을 붙잡습니다.
            return self.refuse(400, "Content-Length가 올바르지 않습니다")
        size = int(raw_size)
        if size > limit("LAB_GATEWAY_MAX_BODY", 32 * 1024 * 1024):
            return self.refuse(413, "요청 본문이 너무 큽니다")
        body = self.rfile.read(size) if size else None
        with LOCK:
            COUNT[0] += 1
            if COUNT[0] > limit("LAB_GATEWAY_MAX_REQUESTS", 2000):
                return self.refuse(429, "이번 테스트의 요청 상한을 넘었습니다")
            if USED[0] >= limit("LAB_GATEWAY_MAX_TOKENS", 50_000_000):
                return self.refuse(429, "이번 테스트의 토큰 상한을 넘었습니다")
        name = "anthropic" if self.headers.get("anthropic-version") or self.path.startswith("/v1/messages") else "openai"
        # 경로가 "/"로 시작하는 평범한 절대 경로여야 합니다. "@evil.com/x"나 "//evil.com"은 host를 바꿉니다.
        if not re.fullmatch(r"/(?!/)[^@\\\s]*", self.path):
            return self.refuse(400, "경로가 올바르지 않습니다")
        url = UPSTREAM[name] + self.path
        if not same_origin(url, UPSTREAM[name]):
            return self.refuse(400, "상위 서버가 아닌 곳으로 가는 요청입니다")
        if not real_key(name):
            return self.refuse(503, f"{name} 키가 없습니다")
        headers = {k: v for k, v in self.headers.items() if k.lower() not in DROP}
        headers.update({"x-api-key": real_key(name)} if name == "anthropic" else {"Authorization": f"Bearer {real_key(name)}"})
        started = time.time()
        request = urllib.request.Request(url, body, headers, method=self.command)
        try:
            response = OPENER.open(request, timeout=900)
        except urllib.error.HTTPError as exc:
            response = exc
        except OSError as exc:
            return self.refuse(502, str(exc))
        self.send_response(response.getcode() or 502)
        for key, value in response.headers.items():
            if key.lower() not in ("transfer-encoding", "connection", "content-length"):
                self.send_header(key, value)
        self.send_header("Connection", "close")
        self.end_headers()
        head, tail = b"", b""
        while True:
            chunk = response.read1(8192) if hasattr(response, "read1") else response.read(8192)
            if not chunk:
                break
            if len(head) < 16384:
                head += chunk[:16384 - len(head)]
            tail = (tail + chunk)[-65536:]
            self.wfile.write(chunk)
            self.wfile.flush()
        self.close_connection = True
        usage = read_usage((head + tail).decode("utf-8", "replace"))
        with LOCK:
            USED[0] += sum(usage.values())
        self.log({"to": name, "code": response.getcode(), "seconds": round(time.time() - started, 1), **usage})

    do_GET = do_POST = forward


if __name__ == "__main__":
    ThreadingHTTPServer((sys.argv[2] if len(sys.argv) > 2 else "127.0.0.1", int(sys.argv[1])), Handler).serve_forever()
