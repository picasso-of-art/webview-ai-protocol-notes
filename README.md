# WebView AI 助手的私有协议分析笔记

> 一份**方法论**，不是一个代理工具。
> 文中所有域名、品牌、字段值均为虚构；示例代码连的是本地假上游，不需要任何真实目标就能跑通。

[![selftest](https://github.com/13570701516-coder/webview-ai-protocol-notes/actions/workflows/selftest.yml/badge.svg)](https://github.com/13570701516-coder/webview-ai-protocol-notes/actions/workflows/selftest.yml)

---

## 这份笔记解决什么问题

现在大量「硬件厂商内置 AI 助手」——键盘、路由器、NAS、车机、电视盒子——本质上是**一个 WebView 套一个网页**，网页后面接一个**私有 HTTP 接口**。它们的技术栈高度同构：

```
WebView(网页, Vue/React) ──fetch──> 厂商网关 ──> 云上大模型 API
                                     │
                                     └─ 自己的鉴权 / 额度 / system prompt
```

因为同构，掌握一套分析方法，就能看懂其中大多数。这份笔记记录的就是这套方法。

## 目录

| # | 文档 | 解决什么 |
|---|---|---|
| 1 | [怎么定位请求构造点](docs/01-locate-request.md) | 在一坨压缩过的打包产物里找到 `fetch()` 在哪 |
| 2 | [让报错变成你的 schema](docs/02-schema-from-errors.md) | 服务端校验错误是免费的接口文档 |
| 3 | [识别后端类型](docs/03-backend-fingerprint.md) | 它是自建网关、套壳 OpenAI、还是自建推理 |
| 4 | [适配层怎么设计](docs/04-adapter-design.md) | 把私有格式翻译成 OpenAI 兼容，且不容易崩 |
| 5 | [验证中转站有没有偷换模型](docs/05-model-substitution.md) | 模型名只是个字符串，怎么把谎话试出来 |
| 6 | [边界：能做什么、别做什么](docs/06-boundaries.md) | 技术 / 协议 / 法律三层的分野 |
| ★ | [**完整案例复盘**](docs/case-study.md) | 一次真实排查的全过程与五条教训 |

## 离线可跑的示例

`examples/` 里是一对可以互相打通的程序，外加一个自动验证脚本：

```bash
# 一键验证（不需要任何网络、任何账号）
python examples/selftest.py
```

它会在两个端口起服务、跑 13 项断言、关掉进程，最后打印 PASS/FAIL。

想手动体验的话：

```bash
# 终端 1：假的私有接口（模拟 "event:message + data:{content}" 这种格式）
python examples/mock_upstream.py          # 127.0.0.1:8790

# 终端 2：适配层，翻译成 OpenAI 兼容
python examples/adapter_skeleton.py       # 127.0.0.1:8787

# 终端 3：用标准 OpenAI 格式访问
curl http://127.0.0.1:8787/v1/chat/completions \
  -H 'Content-Type: application/json' \
  -d '{"model":"example-r1","messages":[{"role":"user","content":"你好"}],"stream":true}'
```

全程零依赖，只用 Python 标准库，3.9+ 都能跑。

## 核心结论（如果只看一段）

这类接口真正的脆弱点不在代码，而在它背后**不受你控制**的三件事：

1. **凭证**：token 会过期、绑设备、绑手机号，风控说封就封
2. **协议**：厂商改一次字段名，你的适配层全废
3. **模型注册表**：上游模型下线，厂商忘了迁移，接口还在、模型没了——回一句 `Model not exist.` 就完事

第 3 条最容易被忽略。本笔记写于一次真实排查之后：某厂商的页面还挂着「某某满血版」的宣传文案，前端还在发旧的模型名，而后端的注册表已经空了。**页面能打开、能登录、发出去就报错。**

> **协议能逆向 ≠ 服务能长期用。** 前者是技术问题，后者是 vendor 问题，跟你写的代码质量无关。

## 适合谁读

- 想搞懂「一个 App 里的 AI 到底怎么接的」的人
- 在写协议适配层、OpenAI 兼容网关的人
- 需要判断某个中转站/接口是不是真货的人
- 对「客户端 ↔ 网关 ↔ 模型」这条链路好奇的人

## 不适合谁用

- 想拿来批量刷额度、做收费中转的人（见 [06](docs/06-boundaries.md)）
- 期望「开箱即用的某产品破解」的人——这里只有方法，没有目标

## 免责声明

- 本项目仅用于**协议理解与互操作性学习**，用于分析你自己合法拥有账号的服务。
- 不包含、也不鼓励任何绕过身份验证、批量注册、抓取他人凭证的手段。
- 不提供任何在线服务，不托管任何实例。
- 示例中的域名、品牌、字段全部虚构，与任何真实产品无关。
- 请遵守你所使用服务的用户协议；因使用本项目产生的后果由使用者自行承担。

## License

MIT
