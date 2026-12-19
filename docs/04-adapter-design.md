# 04 · 适配层怎么设计

目标：把 A 类的私有格式，翻译成 OpenAI 兼容的 `/v1/chat/completions`，让 NextChat / LobeChat / Cherry Studio / LangChain 这些客户端能直接接。

---

## 四个必须先定的决策

### 决策一：消息怎么扁平化

OpenAI 给你的是一串 `messages`，私有接口只收一个 `question` 字符串。两条路：

| 策略 | 做法 | 适用 |
|---|---|---|
| **只发最后一句** | 从后往前找第一条 `user`，只发它 | 服务端自己维护会话（有 `is_new_chat` 之类的字段时，多半是这种） |
| **自己拼历史** | 把多轮拼成 `用户：…\n助手：…` | 服务端无状态，每轮都要完整上下文 |

**判断方法**：看请求体有没有 `is_new_chat`、`sessionId`、`conversationId` 这类字段。有 → 服务端管会话；没有 → 你自己拼。

建议把它做成开关，默认走「只发最后一句」，实测不行再切。

### 决策二：错误要在开流之前拦下来

这是最容易被忽略、也最容易让客户端崩溃的一点。

OpenAI 流式协议的约定是：**HTTP 200 + 流一开始，就不能再改成错误状态了**。而私有接口很可能是「先 200，然后在第一帧里塞一个 `err`」。

所以：

```python
# 先偷看第一帧，别急着 send_response(200)
first = next(iter_events(resp), None)
if first and first.get("err"):
    resp.close()
    return self.send_error_json(502, first["err"])  # 干净地返回错误
self.start_stream()                                  # 确认无误才开流
```

**不做这一步的后果**：客户端收到 200，然后收到一段空内容，最后连接断掉——排查半天以为是网络问题。

### 决策三：解帧要兼容两种行

私有 SSE 的行格式不止一种，写解帧时把这些都兜住：

```python
for raw in resp:                       # 逐行读，天然支持 chunked
    line = raw.decode("utf-8", "replace").strip()
    if not line or line.startswith(":"):        # 心跳/注释
        continue
    if line.startswith("event:"):                # 事件名，多半用不上
        continue
    payload = line[5:].strip() if line.startswith("data:") else line
    if payload in ("", "[DONE]"):                # 结束标记
        continue
    try:
        yield json.loads(payload)
    except json.JSONDecodeError:
        continue                                  # 半包/脏行，跳过
```

三个细节：

- `line[5:]` 而不是 `split("data:")[1]`——后者在文本里本身含 `data:` 时会切错
- 一定要 `strip()` 后再判断空行，Windows 换行会带 `\r`
- `json.JSONDecodeError` 要吞掉，不能让它冒到主循环

### 决策四：字段映射要对齐 OpenAI 的两个位置

思考链在 OpenAI 生态里没有统一标准，但主流约定是：

| 私有字段 | OpenAI 字段 |
|---|---|
| `content` | `choices[0].delta.content` |
| `reasoning` | `choices[0].delta.reasoning_content` |
| `is_reasoning: true` | 只是 UI 状态，不映射 |

```python
if ev.get("reasoning"):
    send(delta={"reasoning_content": ev["reasoning"]})
if ev.get("content"):
    send(delta={"content": ev["content"]})
```

注意 `reasoning_content` 是非标准扩展：Cherry Studio、LobeChat 认它，NextChat 不认（会静默忽略，不影响主内容）。这是可接受的降级。

---

## 三个工程坑

### 坑一：HTTP/1.1 下没有 Content-Length 的流

用标准库写流式响应时，如果你既不给 `Content-Length` 也不做 chunked 编码，客户端会一直等到超时。

**最省事的解法**：显式声明 `Connection: close`，让「连接关闭」本身作为流的结束信号。

```python
self.send_header("Content-Type", "text/event-stream; charset=utf-8")
self.send_header("Connection", "close")
self.end_headers()
self.close_connection = True          # 关键：别复用这条连接
```

### 坑二：客户端随时会断开

用户点了停止、切了会话、关了窗口——都会让 `wfile.write` 抛 `BrokenPipeError`。**必须捕获，否则线程会带着异常堆栈刷屏。**

```python
try:
    self.wfile.write(chunk)
    self.wfile.flush()
except (BrokenPipeError, ConnectionResetError):
    raise UpstreamError("客户端已断开")     # 往上抛，让上层收尾关闭上游连接
```

同时记得在 `finally` 里 `resp.close()`，否则上游连接会一直挂着。

### 坑三：浏览器客户端需要 CORS

NextChat 这类是网页应用，从 `localhost:3000` 打你的 `localhost:8787` 是跨域。三个头一个都不能少，还得处理 `OPTIONS` 预检：

```
Access-Control-Allow-Origin: *
Access-Control-Allow-Headers: *
Access-Control-Allow-Methods: GET, POST, OPTIONS
```

---

## 可维护性：把易变的东西全抽出去

协议随时会变，代码里**不要出现**任何硬编码的业务常量：

```python
API_BASE     = os.environ.get("UPSTREAM_BASE", "https://api.example.com")
CHAT_PATH    = os.environ.get("UPSTREAM_PATH", "/user/chat")
DEFAULT_MODEL= os.environ.get("DEFAULT_MODEL", "example-r1")
KNOWN_MODELS = env_list("KNOWN_MODELS", ["example-r1", "example-v3"])
```

**判断标准**：如果厂商改了域名、换了字段名、下线了模型，你能不能在**不改代码**的前提下修好？不能就再抽一层。

---

## 一条反面清单

写这类东西，有几件事**不要做**，既是为了少惹麻烦，也是因为做了反而更脆：

- ❌ **不要在代码里内置 token**。走外部文件或环境变量，并把它写进 `.gitignore`。
- ❌ **不要写自动登录**。那是一道完全不同的红线，而且维护成本极高（验证码、风控、设备指纹）。
- ❌ **不要开公共实例**。你的额度、你的 token、别人的内容，三样东西混在一起，出了事说不清。
- ❌ **不要做「失败自动重试 N 次」**。对方限流时重试只会加速封禁，宁可快速失败。

---

## 小结

一个能用的适配器大约是 200~300 行，代码量不是问题。**真正决定它能活多久的，是三件你控制不了的事：**

1. token 会不会过期
2. 协议会不会变
3. 上游的模型注册表还在不在

前两个可以靠配置化和重登解决，**第三个无解**——那就是 vendor 的事了。

---

## 参考实现

`examples/` 下的两个文件是本笔记的可运行版本：

- `mock_upstream.py` —— 模拟 A 类私有接口（`event:message` + `data:{content, is_reasoning, err}`）
- `adapter_skeleton.py` —— 适配层，把它翻译成 OpenAI 格式

两个都只依赖 Python 标准库，跑起来就能看到完整链路。
