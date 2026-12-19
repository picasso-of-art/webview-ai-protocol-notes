# 01 · 怎么定位请求构造点

目标：在一坨压缩过的 JS 里，找到「哪个函数、用什么 URL、带什么头、发什么 body」。

---

## 前置：先拿到入口文件

WebView 页面和普通网页没区别，直接访问它的域名即可。

```bash
curl -s https://assistant.example.com/ | head -40
```

典型返回长这样（注意 `src` 指向的打包产物）：

```html
<script src="https://sso.example.com/sdk.js?20250319"></script>
<script type="module" crossorigin src="/assets/index-C8kCF9TE.js"></script>
<link rel="modulepreload" href="/assets/base-ChSG_Uy-.js">
```

`index-*.js` 是业务入口，`base-*.js` 一般是框架和 UI 库。**先把入口文件下下来**：

```bash
curl -sO https://assistant.example.com/assets/index-C8kCF9TE.js
```

## 关键心法：搜字符串，别搜函数名

压缩器会把 `function buildChatRequest` 改成 `function a1`，**但字符串常量不会改**——因为 URL、字段名、错误文案是运行时真正要用的数据。

所以定位顺序是：

| 优先级 | 搜什么 | 为什么有效 |
|---|---|---|
| 1 | `https://` | 直接命中所有后端的域名 |
| 2 | `httpUrl`、`baseURL`、`base_url` | 拼地址的函数通常保留这类命名（手写的，不在压缩范围内） |
| 3 | 路径片段 `/user/`、`/api/`、`/v1/` | 端点命名习惯 |
| 4 | header 名 `token`、`Authorization`、`appid` | 鉴权方式一眼看清 |
| 5 | 请求字段名 `question`、`messages`、`prompt` | 直接得到 body 结构 |

一条命令把候选全捞出来：

```bash
grep -oE 'https?://[a-zA-Z0-9._-]+[a-zA-Z0-9/_.-]*' index.js | sort -u
```

## 典型命中现场

当年实际捞到的是一段这样的封装（已脱敏）：

```js
class Http {
  static header() {
    return { "Content-Type": "application/json", token: store.state.token };
  }
  static httpUrl(path) {
    return `https://api.example-assistant.com${path}`;
  }
  static async post(path, body) {
    const res = await fetch(this.httpUrl(path), {
      method: "POST", headers: this.header(), body: JSON.stringify(body)
    });
    const json = await res.json();
    if (res.ok && json.code === 0) return json.data;
    throw new Error(json.message || "Request failed");
  }
}
```

**这一处就给出了四个关键事实：**

1. 后端域名：`api.example-assistant.com`
2. 鉴权方式：自定义请求头 `token`（不是 `Authorization: Bearer`）
3. 统一响应信封：`{code, message, data}`，`code === 0` 为成功
4. 所有请求都走 `fetch`，没有额外的签名头

再加上端点常量：

```js
const Endpoints = {};
Endpoints.getToken = "/token";
Endpoints.chat     = "/user/chat";
Endpoints.userInfo = "/user/baseInfo";
```

**到这里，接口地图已经 80% 清晰了。**

## 再往前一步：找到 body 是怎么拼的

搜端点的使用处，通常能看到对象字面量：

```js
const model = deepThink.value ? Models.R1 : Models.V3;
Http.fetch(Endpoints.chat, {
  question: input.value,
  model: model,
  is_new_chat: isNewChat.value,
});
```

以及枚举定义：

```js
const Models = { V3: "example-v3", R1: "example-r1" };
```

**body 的三个字段、模型的字面值，全在这两行里。**

## 几个坑

**① 不要读框架内部。** 有人会去 `el.__vue__` 里翻组件实例，这既不可靠（生产构建常常禁用）也容易踩到响应式代理的坑。读字符串和对象字面量就够了。

**② 生产包通常没有 sourcemap。** 别浪费时间找 `.map`，就算有也多半是 404。

**③ 别被 base.js 带偏。** 框架文件动辄几百 KB 全是 Element Plus / Vue 的内部代码，搜到 `model`、`r1` 之类的关键词基本都是误报（比如 `v3` 出现在某个 SVG 路径里）。**只在 index.js 里搜。**

**④ 中文文案很好用。** 搜 `开机`、`深度思考`、`模型` 这类中文串，往往能直接定位到 UI 逻辑，再顺着找到请求。压缩器不会动 UTF-8 中文。

## 完成标准

做到以下四条，就可以进入下一步：

- [ ] 知道后端域名和端点路径
- [ ] 知道鉴权头叫什么、值从哪来
- [ ] 知道请求 body 的字段名（哪怕值还不确定）
- [ ] 知道响应的信封格式（成功怎么判、错误怎么读）

> 下一步：[02 · 让报错变成你的 schema](02-schema-from-errors.md)
