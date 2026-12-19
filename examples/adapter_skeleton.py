#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
adapter_skeleton.py —— 适配层骨架：把 A 类私有 SSE 翻译成 OpenAI 兼容接口

默认连本地 mock（examples/mock_upstream.py），所以不需要任何真实目标就能跑通。

用法：
    python adapter_skeleton.py                       # 127.0.0.1:8787
    python adapter_skeleton.py --port 8888
    set UPSTREAM_BASE=https://api.example.com   # 换目标时只改环境变量

客户端配置：
    Base URL : http://127.0.0.1:8787/v1
    API Key  : 随便填（本地不校验）
    Model    : example-r1 或 example-v3

设计要点见 docs/04-adapter-design.md：
    1. 消息扁平化（默认只发最后一句）
    2. 错误前置（先偷看第一帧，再决定开不开流）
    3. 解帧兼容 event:/data:/[DONE]
    4. reasoning -> delta.reasoning_content
"""

import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.request
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

# ---------------- 全部易变的东西放这里 ----------------
UPSTREAM_BASE = os.environ.get("UPSTREAM_BASE", "http://127.0.0.1:8790")
CHAT_PATH = os.environ.get("UPSTREAM_PATH", "/user/chat")
TOKEN = os.environ.get("UPSTREAM_TOKEN", "demo-token")
DEFAULT_MODEL = os.environ.get("DEFAULT_MODEL", "example-r1")
KNOWN_MODELS = tuple(
    m for m in os.environ.get("KNOWN_MODELS", "example-r1,example-v3").split(",") if m
)
SEND_HISTORY = os.environ.get("SEND_HISTORY") == "1"
DEBUG = os.environ.get("DEBUG") == "1"


class UpstreamError(Exception):
    pass


# ---------------- 上游调用 ----------------
def call_upstream(question, model, is_new_chat):
    body = json.dumps(
        {"question": question, "model": model, "is_new_chat": bool(is_new_chat)},
        ensure_ascii=False,
    ).encode("utf-8")
    req = urllib.request.Request(
        UPSTREAM_BASE + CHAT_PATH,
        data=body,
        headers={"Content-Type": "application/json", "token": TOKEN},
        method="POST",
    )
    try:
        return urllib.request.urlopen(req, timeout=600)
    except urllib.error.HTTPError as e:
        raise UpstreamError("HTTP %s" % e.code)
    except urllib.error.URLError as e:
        raise UpstreamError("网络错误：%s" % e.reason)


def iter_events(resp):
    """把私有 SSE 拆成 JSON 对象，脏行一律跳过。"""
    for raw in resp:
        line = raw.decode("utf-8", "replace").strip()
        if DEBUG and line:
            sys.stderr.write("[upstream] " + line + "\n")
        if not line or line.startswith(":") or line.startswith("event:"):
            continue
        payload = line[5:].strip() if line.startswith("data:") else line
        if not payload or payload == "[DONE]":
            continue
        try:
            obj = json.loads(payload)
        except json.JSONDecodeError:
            continue
        if isinstance(obj, dict):
            yield obj


def flatten(messages, send_history):
    parts = []
    for m in messages:
        c = m.get("content")
        if isinstance(c, list):
            c = "".join(x.get("text", "") for x in c if isinstance(x, dict))
        c = (c or "").strip()
        if c:
            parts.append((m.get("role", "user"), c))
    if not parts:
        return ""
    if not send_history:
        for role, c in reversed(parts):
            if role == "user":
                return c
        return parts[-1][1]
    label = {"system": "系统", "user": "用户", "assistant": "助手"}
    return "\n".join("%s：%s" % (label.get(r, r), c) for r, c in parts)


def chunk(cid, created, delta, finish=None, model=None):
    return {
        "id": cid,
        "object": "chat.completion.chunk",
        "created": created,
        "model": model or DEFAULT_MODEL,
        "choices": [{"index": 0, "delta": delta, "finish_reason": finish}],
    }


# ---------------- HTTP ----------------
class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        sys.stderr.write("[adapter] " + (fmt % args) + "\n")

    def _cors(self):
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Headers", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")

    def send_json(self, code, obj):
        raw = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self._cors()
        self.end_headers()
        self.wfile.write(raw)

    def fail(self, code, message):
        self.send_json(code, {"error": {"message": message, "type": "upstream_error", "code": code}})

    def do_OPTIONS(self):
        self.send_response(204)
        self._cors()
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_GET(self):
        p = self.path.split("?")[0]
        if p in ("/v1/models", "/models"):
            self.send_json(200, {
                "object": "list",
                "data": [{"id": m, "object": "model", "created": 0, "owned_by": "demo"} for m in KNOWN_MODELS],
            })
        elif p == "/":
            self.send_json(200, {"ok": True, "upstream": UPSTREAM_BASE + CHAT_PATH,
                                 "models": list(KNOWN_MODELS)})
        else:
            self.fail(404, "not found")

    def do_POST(self):
        if not self.path.split("?")[0].endswith("/chat/completions"):
            return self.fail(404, "not found")

        n = int(self.headers.get("Content-Length") or 0)
        try:
            payload = json.loads(self.rfile.read(n) or b"{}")
        except json.JSONDecodeError:
            return self.fail(400, "invalid JSON")

        question = flatten(payload.get("messages") or [], SEND_HISTORY)
        if not question:
            return self.fail(400, "no usable text in messages")

        req_model = payload.get("model") or ""
        model = req_model if req_model in KNOWN_MODELS else DEFAULT_MODEL
        user_turns = sum(1 for m in (payload.get("messages") or []) if m.get("role") == "user")

        cid = "chatcmpl-" + uuid.uuid4().hex[:24]
        created = int(time.time())

        try:
            resp = call_upstream(question, model, user_turns <= 1)
        except UpstreamError as e:
            return self.fail(502, str(e))

        events = iter_events(resp)

        # 决策二：先偷看第一帧，err 就干净地报错，别开流
        try:
            first = next(events, None)
        except Exception as e:  # noqa: BLE001
            resp.close()
            return self.fail(502, "读流失败：%s" % e)

        if first is not None and first.get("err"):
            resp.close()
            return self.fail(502, str(first["err"]))

        stream = bool(payload.get("stream"))
        if not stream:
            return self._collect(first, events, cid, created, model, resp)

        # 开流
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "close")
        self._cors()
        self.end_headers()
        self.close_connection = True

        self._sse(chunk(cid, created, {"role": "assistant", "content": ""}, model=model))
        try:
            for ev in ([first] if first is not None else []) + list(events):
                if ev.get("err"):
                    raise UpstreamError(str(ev["err"]))
                if ev.get("reasoning"):
                    self._sse(chunk(cid, created, {"reasoning_content": ev["reasoning"]}, model=model))
                if ev.get("content"):
                    self._sse(chunk(cid, created, {"content": ev["content"]}, model=model))
            self._sse(chunk(cid, created, {}, "stop", model=model))
            self.wfile.write(b"data: [DONE]\n\n")
            self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError):
            sys.stderr.write("[adapter] 客户端已断开\n")
        except UpstreamError as e:
            sys.stderr.write("[adapter] 上游中断：%s\n" % e)
        finally:
            resp.close()

    def _sse(self, obj):
        self.wfile.write(("data: " + json.dumps(obj, ensure_ascii=False) + "\n\n").encode("utf-8"))
        self.wfile.flush()

    def _collect(self, first, events, cid, created, model, resp):
        text, reason = [], []
        try:
            for ev in ([first] if first is not None else []) + list(events):
                if ev.get("err"):
                    raise UpstreamError(str(ev["err"]))
                if ev.get("reasoning"):
                    reason.append(ev["reasoning"])
                if ev.get("content"):
                    text.append(ev["content"])
        except UpstreamError as e:
            return self.fail(502, str(e))
        finally:
            resp.close()

        msg = {"role": "assistant", "content": "".join(text)}
        if reason:
            msg["reasoning_content"] = "".join(reason)
        self.send_json(200, {
            "id": cid, "object": "chat.completion", "created": created, "model": model,
            "choices": [{"index": 0, "message": msg, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0},
        })


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8787)
    a = ap.parse_args()

    print("=" * 52)
    print(" adapter skeleton")
    print("=" * 52)
    print(" 上游 : %s%s" % (UPSTREAM_BASE, CHAT_PATH))
    print(" 模型 : %s" % " / ".join(KNOWN_MODELS))
    print(" Base : http://%s:%d/v1" % (a.host, a.port))
    print("=" * 52)

    srv = ThreadingHTTPServer((a.host, a.port), Handler)
    print(" 已启动，Ctrl+C 停止\n")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\n已停止")
        srv.server_close()


if __name__ == "__main__":
    main()
