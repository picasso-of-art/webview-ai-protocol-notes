# 案例复盘：一次完整的排查过程

> 本文记录一次真实排查，所有域名、品牌、模型名、token 均已脱敏。
> 它想说明的不是「怎么破解某个产品」，而是**当一条链路失效时，怎么判断问题出在哪一层**。

---

## 时间线总览

| 阶段 | 动作 | 得到什么 |
|---|---|---|
| 0 | 观察到异常 | 某硬件厂商的 AI 助手"看起来在跑，但答不了" |
| 1 | 找到服务入口 | 桌面软件配置里的内置页面地址 |
| 2 | 读页面源码 | 宣传文案、SDK 地址、入口 JS |
| 3 | 解析 431 KB 打包产物 | API 基址、端点、鉴权头、字段名、模型枚举 |
| 4 | 取得凭证 | 浏览器 localStorage 里的 token |
| 5 | 第一次请求失败 | 服务端校验错误 → 直接吐出字段名 |
| 6 | 修正请求体 | 错误变成 `Model not exist.` |
| 7 | 在官方页面复现 | **页面自己也报同样的错** |
| 8 | 枚举模型名（22 个） | 全部无效 → 注册表为空 |

**总耗时**：约 15 分钟（AI 辅助）；隐含结论：**不是技术问题，是 vendor 没维护**。

---

## 阶段 1：从桌面软件找到服务入口

这类「外设管理软件」通常自己不做 AI，而是内嵌一个网页。线索藏在它的模块配置里。

典型结构：

```json
{
  "ID": "gpt",
  "Version": "1.0.1",
  "StartUp": "https://assistant.example.com/",
  "Type": 4,
  "IsSilenceUpgrade": true
}
```

**两个字段值得注意：**

- `StartUp` 不是一个 `.exe` 或 `.html`，而是一个 **https URL** —— 说明它是 WebView 加载远程页面
- `Type: 4` —— 一般对应"外部网页"这种渲染类型，而不是本地静态资源（`Type: 1` 通常才是本地 `index.html`）

**这一眼就决定了后面的路**：既然是个网页，那么它的一切都可以用网页的方式分析，不需要反编译。

> 💡 顺带一说：同一目录下还有 `heatmap`、`nav`、`sell_service` 等模块，说明这是一套「外设管理 + 商城 + 服务」的通用框架，AI 只是其中一个入口。

## 阶段 2：读页面源码

```bash
curl -s https://assistant.example.com/
```

返回的 HTML 极其朴素（850 字节），但信息量很大：

```html
<title>某某 AI</title>
<meta name="keywords" content="某某-R1满血版, AI助手, 人工智能对话, AI写作助手">
<meta name="description" content="某某R1满血版——全新一代人工智能助手……">

<script src="https://sso.example.com/sdk.js?20250319"></script>
<script type="module" crossorigin src="/assets/index-C8kCF9TE.js"></script>
```

**三个发现：**

1. `keywords` 里明确写着「R1 满血版」——这就是文案的来源
2. 有一个第三方 SSO SDK（`sdk.js`），说明账号体系是外部接的，不是自研
3. 入口是一个 431 KB 的 `index-*.js`

## 阶段 3：解析打包产物

下载后在压缩代码里搜字符串常量（细节见 [01-locate-request.md](01-locate-request.md)），命中一段请求封装：

```js
static header() { return { "Content-Type": "application/json", token: store.state.token }; }
static httpUrl(path) { return `https://api.example-assistant.com${path}`; }
```

以及端点常量与枚举：

```js
Endpoints.chat = "/user/chat";
Models = { V3: "example-v3", R1: "example-r1" };
```

以及真正的调用处：

```js
Http.fetch(Endpoints.chat, {
  question: input.value,
  model: deepThink.value ? Models.R1 : Models.V3,
  is_new_chat: isNewChat.value,
});
```

**到这一步，接口已经全部透明**：域名、路径、鉴权头、三个字段、两个模型名。

## 阶段 4：取凭证

页面把登录态存在 `localStorage` 的 `token` 键下（从代码里的 `localStorageKey = "token"` 看得出）。浏览器登录后直接读：

```js
localStorage.getItem("token")   // "5b81…56fd"
```

**注意：这是会话 token，不是 API key。** 会过期、会随退出失效，也没有 `sk-` 前缀。

## 阶段 5：第一次请求失败 —— 但失败得很有价值

我先按最常见的假设发了：

```json
{"content": "你好"}
```

服务端回：

```
Key: 'RequestChat.Question' Error:Field validation for 'Question' failed on the 'required' tag
Key: 'RequestChat.Model' Error:Field validation for 'Model' failed on the 'required' tag
```

**这是整条链路上信息密度最高的一次响应。** 它直接告诉我：

- 结构体叫 `RequestChat`
- 字段叫 `Question`、`Model`（不是 `content`）
- 后端是 Go + validator（这套报错格式很有辨识度）

## 阶段 6：修正后，撞到模型注册表

按报错改了 body：

```json
{"question": "你好", "model": "example-r1", "is_new_chat": true}
```

校验通过，错误变成：

```
event:message
data:{"is_reasoning":false,"content":"","err":"Model not exist."}
```

**注意这个变化本身的意义**：从「字段校验失败」变成「模型不存在」，说明**格式对了，只是在查库这一步没查到**。

## 阶段 7：在官方页面上复现

这是最关键的一步。**不要去猜，去验证。**

打开官方页面，用它的输入框正常提问，页面自己返回：

```
Model not exist.
```

**这一下就把责任范围缩小了**：不是我们的请求写错了，是它的服务端真的没有这个模型。

## 阶段 8：枚举，确认不是"名字猜错"

按格式规则（小写 + 连字符）试了 22 个候选：

```
example-v3.2  example-v4  example-chat  qwen-max  doubao  glm  gpt-4o …
```

结果分两类，很有规律：

| 返回值 | 数量 | 含义 |
|---|---|---|
| `Model not exist.` | 少数 | 格式合法，库里没有 |
| `模型参数错误` | 多数 | 格式就不合法，压根没进库 |

**结论：注册表是空的。** 不是我们没猜对名字，是根本没有名字可猜。

---

## 为什么会这样：一个合理的推测

结合外部事实：

- 2026 年 5 月起，多个云平台的 R1 系列陆续下线
- 官方 API 早已把旧模型名弃用，换成了新的代际

那么最可能的经过是：

1. 厂商在 2025 年初接入了某个 R1 API，前端写好文案「R1 满血版」
2. 2026 年上游下线，后端迁移了模型，但**前端枚举没同步**
3. 后端也没有为旧名字做别名映射，直接返回 `Model not exist.`
4. 结果：页面能开、能登录、能发消息，**但每条消息都报错**

**这是一个非常典型的「静默失效」**：没有任何监控在盯着"聊天接口的成功率"，所以没人发现。

---

## 五条教训

**① 报错是最好的文档。**
故意发缺字段的请求，比读十页文档更快。一次 `Field validation failed` 能顶半天的猜测。

**② 一定要用官方客户端复现。**
如果我没在页面里问那一句，我会一直怀疑是自己的请求体不对，然后无止境地试字段。

**③ 「格式错误」和「存在性错误」必须分开看。**
前者说明你结构错了，后者说明结构对了、数据没有。混在一起看会白忙。

**④ 文案不可信，行为才可信。**
页面上写的「某某满血版」，可能是一年前写的；真正在跑的模型，只能靠延迟、字段、思维链行为去判断。

**⑤ 技术上跑通 ≠ 服务能用。**
代码可以完美，协议可以对齐，但对方数据库里没有那条记录，一切归零。**这种情况没有技术解法。**

---

## 如果换成你，会怎么做

按这个顺序，能最快排除掉"不是自己的问题"：

1. 官方客户端能不能用？→ 能，问题在你；不能，问题在厂商
2. 换一个模型名试？→ 都失败，继续
3. 看错误是格式类还是存在类？→ 存在类，说明你猜对了
4. 查厂商最近有没有换模型 / 有没有公告？→ 有，收工

**四步，十分钟，不写一行适配代码就能定性。**
