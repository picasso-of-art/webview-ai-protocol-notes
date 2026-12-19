#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
mock_upstream.py —— 模拟一个 A 类私有接口（虚构，无任何真实目标）

它模仿的是这类厂商网关的典型行为：
  · 鉴权用自定义请求头 token
  · 请求体 {question, model, is_new_chat}
  · 返回 200 + 自定义 SSE 帧：event:message / data:{"is_reasoning","content","reasoning","err"}
  · 错误也是 200 + 一帧 err，而不是 HTTP 4xx

用法：
    python mock_upstream.py            # 监听 127.0.0.1:8790

配合 examples/adapter_skeleton.py 使用，可以离线跑通整条链路。
"""

import json
import os
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HOST = "127.0.0.1"
PORT = int(os.environ.get("MOCK_PORT", "8790"))
VALID_MODELS = ("example-v3", "example-r1")


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        pass  # 静音，避免刷屏

    # ---------- 工具 ----------
    def _frame(self, obj):
        line = "event:message\ndata:" + json.dumps(obj, ensure_ascii=False) + "\n\n"
        self.wfile.write(line.encode("utf-8"))
        self.wfile.flush()

    def _start(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Connection", "close")
        self.end_headers()
        self.close_connection = True

    def _fail(self, msg):
        self._start()
        self._frame({"is_reasoning": False, "content": "", "err": msg})

    # ---------- 主逻辑 ----------
    def do_POST(self):
        if self.path != "/user/chat":
            self.send_response(404)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return

        n = int(self.headers.get("Content-Length") or 0)
        try:
            body = json.loads(self.rfile.read(n) or b"{}")
        except json.JSONDecodeError:
            body = {}

        # 1) 鉴权
        if not self.headers.get("token"):
            return self._fail("[user:10000]:User is not logged in")

        # 2) 字段校验（模仿 validator 的报错格式）
        if not body.get("question"):
            return self._fail(
                "Key: 'RequestChat.Question' Error:Field validation for 'Question' "
                "failed on the 'required' tag"
            )
        if not body.get("model"):
            return self._fail(
                "Key: 'RequestChat.Model' Error:Field validation for 'Model' "
                "failed on the 'required' tag"
            )

        # 3) 模型注册表
        model = body["model"]
        if model not in VALID_MODELS:
            return self._fail("Model not exist.")

        # 4) 正常流式回答
        question = body["question"]
        self._start()

        if model == "example-r1":
            for piece in ("先理解问题……", "这是一段模拟的思考过程……"):
                self._frame({"is_reasoning": True, "content": "", "reasoning": piece})
                time.sleep(0.08)

        answer = "我收到了你的问题「%s」，这是 mock 上游返回的模拟回答。" % question
        for piece in answer:
            self._frame({"is_reasoning": False, "content": piece})
            time.sleep(0.01)


def main():
    print("mock upstream 已启动 -> http://%s:%d/user/chat" % (HOST, PORT))
    print("合法模型：%s" % ", ".join(VALID_MODELS))
    print("按 Ctrl+C 停止\n")
    srv = ThreadingHTTPServer((HOST, PORT), Handler)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\n已停止")
        srv.server_close()


if __name__ == "__main__":
    main()
