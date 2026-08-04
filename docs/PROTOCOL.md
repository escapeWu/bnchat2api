# Binance Square Chat 协议记录

记录日期：2026-08-03（Asia/Shanghai）
页面：`https://www.binance.com/zh-CN/square/chat`
聊天 iframe：`/zh-CN/chatWidgetEntrance?showAll=1&projectType=square-web-ui`

以下内容来自当前已登录页面的网络事件、一次获账号所有者明确授权的文本测试，以及公开 CDN bundle 静态核验。
所有 Cookie、token、设备值、用户 ID、session ID 和聊天正文均在采集阶段脱敏，未写入本文。

## HTTP

| 目的 | 方法 | 路径 | 主要字段 |
|---|---|---|---|
| 当前聊天身份 | GET | `/bapi/c2c/v3/private/binance-chat/user/get-my-profile` | 返回 `chatUserId`、`encryptedChatUserId`、`scenarioProfiles` |
| 换 WS token | POST | `/bapi/c2c/v1/friendly/binance-chat/common/token` | 空 JSON；返回 `uid`、短期 `token`、`lastSeqNo2` |
| 会话列表 | POST | `/bapi/c2c/v3/private/binance-chat/chat-list` | `rows=20`、`direction=DOWN`、`isArchived=false`、`sessionListType=0`、`scenario=1`、`entry=Homepage` |
| 历史消息 | POST | `/bapi/c2c/v1/friendly/binance-chat/message/list` | `includeDeleted=true`、`rows=20`、`direction=down/up`、`sessionId`、`sessionType`、可选 `minMsgId` |
| 标记已读 | POST | `/bapi/c2c/v2/private/c2c/chat/mark-message-read` | `groupId=sessionId` |

统一响应外壳：`code`、`message`、`messageDetail`、`data`、`success`；现场成功码为 `000000`。

HTTP 请求中观察到的会话相关 header 名称：

`csrftoken`、`device-info`、`fvideo-id`、`fvideo-token`、`bnc-uuid`、`x-passthrough-token`、
`clienttype`、`c2ctype`、`lang`，以及浏览器正常的 Cookie。值均未记录。

`common/token` 对游客也可能返回 token，因此客户端必须先调用私有 `get-my-profile`，避免 Cookie 过期后静默降级成
匿名连接。

## Cookie 文件与动态请求头

对账号所有者提供的标准 Netscape Cookie Jar 做了隔离浏览器验证（未记录任何值）：仅把该文件注入一份临时
Chrome 上下文，就能在 Binance Chat 页面恢复已登录会话，说明它足以作为登录态的持久化来源。但直接用 HTTP
客户端只发送 Cookie 会被私有接口拒绝；网页运行时还会生成设备/风控相关请求头。

已确认的映射关系：

| 请求头 | cookies.txt 来源 |
|---|---|
| `bnc-uuid` | 同名 Cookie，现场值一致 |
| `fvideo-id` | `BNC_FV_KEY`，现场值一致 |
| `lang` | 同名 Cookie，现场值一致 |
| `csrftoken` | 同名 Cookie，并要求 header/cookie 一致 |
| `device-info` | 浏览器脚本生成，不能只由 Cookie 可靠重建 |
| `fvideo-token` | 浏览器脚本生成；不是 `BNC_FV_KEY_T` 的直接复制 |

因此实现采用两阶段恢复：先尝试 Cookie 文件里上次保存的白名单头；若私有 profile 校验失败或尚无元数据，启动
一份隔离的临时 Chrome，注入 Cookie，捕获本次 `get-my-profile` 的白名单请求头，确认该响应成功，回写刷新后的
Cookie 和元数据，然后关闭浏览器。不会附着或修改用户日常 Chrome profile。

对用户暴露的默认入口已收敛为首次运行 `binance-chat start <cookies.txt>`：文件路径只提交一次，成功后以绝对路径
写入项目 `.env` 并直接启动服务；该配置不复制 Cookie 或 Header 值。后续 `start`、`diagnose`、`session show` 和
`configured_cookie_client()` 自动使用同一文件。导航、认证请求捕获或 profile 响应超时会自动重试一次；明确的
Cookie 拒绝、文件格式错误或缺少 Chrome 不会重试。

DevTools 的 Copy-as-fetch 可以直接提供这些动态头，因而保留为高级备用路径；但
`credentials: "include"` 只是指示浏览器附带 Cookie，fetch 文本本身并没有 Cookie 值，仍必须与 cookies.txt
组合。解析器不会执行 JavaScript，也不会持久化原始 fetch 文本。

## WebSocket

```text
wss://im.binance.com/binance_chat
  ?token=<运行时短期 token>
  &clientType=web
  &lang=zh-CN
  &fvideo_id=<导入的设备值>
  &source=channel
  &version=v4
```

握手 `Origin` 为 `https://www.binance.com`。

文本发送帧：

```json
{
  "msgType": "U_TEXT",
  "content": "<text>",
  "localId": "<uuid-v4>",
  "self": true,
  "sessionId": "<session-id>",
  "sessionType": "PRIVATE",
  "timestamp": 0,
  "sendStatus": 0,
  "mentionUsers": null,
  "refMsgIds": null
}
```

`timestamp` 实际为 13 位 Unix 毫秒时间。服务器确认可作为带相同 `localId` 的 `U_TEXT` 返回，包含
`msgId`、`status`、`seqNo`；bundle 还定义了 `U_ACK`。实现仅以相同 `localId/uuid` 的 `U_TEXT` 或
`U_ACK` 完成等待，并在帧提供会话字段时校验 `sessionId/sessionType`；其他事件不会误当成发送确认。
所有非心跳帧仍会发布给事件订阅者。

## 心跳与重连

- 每 15 秒发送 `{"msgType":"HEART_BEAT"}`。
- 服务端返回同型 heartbeat 作为 pong。
- 连续 3 次未收到 pong 后关闭 socket 并重连。
- 前端 bundle 使用固定 5 秒重连间隔；连续连接失败最多 5 次，之后等待手动重启。
- 离线补拉也以 15 秒为周期；历史补拉默认 `rows=20`、`direction=up`、带 `minMsgId`。
- 前端队列以 UUID v4 作为本地 ID；重试次数上限为 3，超过 10 分钟的待发消息标记为错误。

本项目保留 15 秒 / 3 次 / 5 秒 / 5 次的连接策略，但不会在确认状态不明时自动创建新 UUID 重发文本，
以免产生重复消息。

## 已确认的数据模型

会话记录的主要字段：

`sessionId`、`sessionName`、`sessionType`、`sessionSource`、`lastMessageTime`、`lastUnifiedMessage`、
`unreadMessageCount`、`userDetailVo`、`isMuted`、`scenario`、`isArchived`。

本项目以服务端 `unreadMessageCount` 作为断线恢复后的未读真相。实时 WebSocket/SSE 只用于低延迟通知，不承诺持久重放。读取历史不会自动标记已读；调用方完成处理后，才通过 `mark-message-read` 显式提交已读状态。

历史消息的主要字段：

`scenario`、`localId`、`msgId`、`sessionId`、`sessionType`、`msgType`、`subMsgType`、`self`、
`status`、`content`、`timestamp`、`seqNo`、`deleted`、`sender`。

## 尚未确认

- 私有业务错误码与“会话过期”的完整映射。
- WS token 的 TTL、主动刷新机制和账号级并发连接上限。
- 哪些浏览器 header 在所有地区/账号上都不可省略，以及设备指纹与 IP/UA 的绑定强度。
- 图片、视频、转账、红包和引用消息的完整发送协议。

因此 `BINANCE_CHAT_AUTH_ERROR_CODES` 可配置，但默认不猜测未知业务码；HTTP 401/403 会直接标记
`SESSION_EXPIRED`，HTTP 429 与 5xx 不会误判成登录失效。
