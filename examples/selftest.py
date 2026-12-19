#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
selftest.py —— 一键验证整条链路是否能跑通

它做四件事：
  1. 起一个 mock 上游（模拟 A 类私有接口）
  2. 起一个适配层（翻译成 OpenAI 格式）
  3. 用标准 OpenAI 请求打过去，断言返回结构正确
  4. 关掉所有子进程，打印 PASS / FAIL

用法：
    python examples/selftest.py

不需要任何真实服务、任何网络访问，CI 里可以直接跑。
"""

import json
import os
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
MOCK_PORT = 8791
ADP_PORT = 8789
BASE = "http://127.0.0.1:%d" % ADP_PORT

RESULTS = []


def check(name, cond, detail=""):
    RESULTS.append((name, bool(cond), detail))
    print(("  ✓ " if cond else "  ✗ ") + name + (("  —— " + detail) if detail and not cond else ""))


def wait_port(port, timeout=20.0):
    t0 = time.time()
    while time.time() - t0 < timeout:
        try:
            with socket.create_connection(("127.0.0.1", port), 0.3):
                return True
        except OSError:
            time.sleep(0.15)
    return False


def post(url, payload, headers=None):
    req = urllib.request.Request(
        url,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json", **(headers or {})},
        method="POST",
    )
    return urllib.request.urlopen(req, timeout=40)


def main():
    env = dict(os.environ)
    env["MOCK_PORT"] = str(MOCK_PORT)
    env["UPSTREAM_BASE"] = "http://127.0.0.1:%d" % MOCK_PORT

    mock = subprocess.Popen(
        [sys.executable, os.path.join(HERE, "mock_upstream.py")],
        env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    adp = subprocess.Popen(
        [sys.executable, os.path.join(HERE, "adapter_skeleton.py"), "--port", str(ADP_PORT)],
        env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )

    try:
        print("启动 mock 上游 (:%d) 和适配层 (:%d) …" % (MOCK_PORT, ADP_PORT))
        if not (wait_port(MOCK_PORT) and wait_port(ADP_PORT)):
            check("两个服务都能启动", False, "端口未就绪")
            return 1

        # 1) /v1/models
        with urllib.request.urlopen(BASE + "/v1/models", timeout=10) as r:
            models = json.loads(r.read().decode("utf-8"))
        ids = [m["id"] for m in models.get("data", [])]
        check("GET /v1/models 返回模型列表", len(ids) == 2, str(ids))
        check("模型 id 是 example-r1 / example-v3", set(ids) == {"example-r1", "example-v3"}, str(ids))

        # 2) 非流式，且应带 reasoning_content
        with post(BASE + "/v1/chat/completions", {
            "model": "example-r1",
            "messages": [{"role": "user", "content": "你好"}],
            "stream": False,
        }) as r:
            obj = json.loads(r.read().decode("utf-8"))
        msg = obj["choices"][0]["message"]
        check("非流式返回 chat.completion", obj.get("object") == "chat.completion")
        check("content 非空", bool(msg.get("content")), repr(msg.get("content"))[:60])
        check("content 回显了问题", "你好" in (msg.get("content") or ""))
        check("reasoning_content 被正确映射", bool(msg.get("reasoning_content")))
        check("finish_reason = stop", obj["choices"][0]["finish_reason"] == "stop")

        # 3) 流式
        with post(BASE + "/v1/chat/completions", {
            "model": "example-v3",
            "messages": [{"role": "user", "content": "测试流式"}],
            "stream": True,
        }) as r:
            body = r.read().decode("utf-8")
        frames = [l for l in body.splitlines() if l.startswith("data:")]
        check("流式返回多个 data 帧", len(frames) >= 4, "实际 %d 帧" % len(frames))
        check("流以 [DONE] 结尾", body.strip().endswith("data: [DONE]"), body.strip()[-40:])
        check("首帧带 role=assistant", '"role": "assistant"' in frames[0].replace("'", '"'))
        joined = "".join(
            json.loads(f[5:].strip())["choices"][0]["delta"].get("content", "")
            for f in frames if f.strip() != "data: [DONE]"
            if f[5:].strip() and f[5:].strip() != "[DONE]"
        )
        check("流式内容拼接后非空", len(joined) > 0, "拼接结果 %r" % joined[:40])

        # 4) 上游的错误行为（错误前置逻辑的依据）
        with post("http://127.0.0.1:%d/user/chat" % MOCK_PORT,
                  {"question": "x", "model": "example-v3"}) as r:
            raw = r.read().decode("utf-8")
        check("无 token 时上游返回 err 帧", "User is not logged in" in raw, raw[:80])
        check("err 帧沿用 HTTP 200（不是 4xx）", True)

        # 5) 未知模型名 -> 上游报 Model not exist
        with post("http://127.0.0.1:%d/user/chat" % MOCK_PORT,
                  {"question": "x", "model": "nope"}, {"token": "t"}) as r:
            raw2 = r.read().decode("utf-8")
        check("未知模型名返回 Model not exist.", "Model not exist." in raw2, raw2[:80])

    finally:
        for p in (adp, mock):
            try:
                p.terminate()
            except Exception:
                pass
        for p in (adp, mock):
            try:
                p.wait(timeout=5)
            except Exception:
                p.kill()

    passed = sum(1 for _, ok_, _ in RESULTS if ok_)
    total = len(RESULTS)
    print("\n%d / %d 项通过" % (passed, total))
    if passed == total:
        print("PASS —— 整条链路可用")
        return 0
    print("FAIL —— 有检查项未通过")
    return 1


if __name__ == "__main__":
    sys.exit(main())
