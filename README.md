[Thanks for linux.do](https://linux.do/)
# Binance Square Chat API

一个非官方的 Binance Square 私聊 Python 客户端和 FastAPI 包装。项目形态参考
[`escapeWu/tg2api`](https://github.com/escapeWu/tg2api)：底层客户端负责会话、连接、收发与重连，
上层提供异步 Python API、HTTP API 和 SSE 事件流。

> 重要：这不是 Binance 官方 SDK。它封装的是 2026-08-03 实测的网页私有协议，端点和字段随时可能变化。
> 仅用于你自己的账号与合规场景。项目不会执行账号密码登录、验证码绕过或风控规避；浏览器登录态过期后，
> 仍需重新登录并导入新的会话。

## 能做什么

- 用户只需在 `setup` 时提供一次浏览器扩展导出的 **Netscape cookies.txt**；之后启动、诊断和 Python API
  都自动使用它。
- Cookie 文件缺少或带有过期动态头时，可短暂启动隔离的本机 Chrome，生成请求头、验证登录态后立即关闭。
- 也支持 DevTools 的 **Copy as fetch**（与 cookies.txt 组合）或 **Copy as cURL** 导入。
- 启动时调用 `common/token` 换取短期 WebSocket token；短期 token 只存在内存中。
- 列出会话、按名称解析联系人、读取历史消息、标记已读。
- 经 WebSocket 发送文本，并用 `localId` 等待服务器确认，降低“写入 socket 但未知送达”的歧义。
- 15 秒心跳、连续 3 次漏 pong 后重连、固定 5 秒间隔、最多 5 次连续失败。
- FastAPI：`/v1/chats`、`/v1/messages`、`/v1/events`、状态与手动重启。
- 无 Cookie、空文件或登录态过期时 HTTP 服务仍保持运行；可通过受 API Key 保护的接口重新上传并恢复。
- 附带轻量开发 WebUI，用于录入 Cookie、浏览会话、读取历史以及调试实时收发消息。
- session 文件原子写入、POSIX `0600` 权限、单实例文件锁、可选 Fernet 加密。

## 安装

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -e '.[browser]'
```

开发和运行测试时再安装 dev extra：

```bash
pip install -e '.[dev,browser]'
```

也可以使用 `uv`：

```bash
uv sync --extra browser --extra dev
```

## 最简凭证流程：一个命令、只提供一次 cookies.txt

第一次构建凭证并直接启动服务：

```bash
binance-chat start /path/to/www.binance.com_cookies.txt
```

`start` 会自动完成全部凭证构建：验证 Netscape Cookie、收紧文件权限、尝试复用已有动态头；必要时短暂启动
隔离的本机 Chrome，生成 `device-info`、`fvideo-token` 等动态头并关闭。瞬时页面超时会自动重试一次，
无需用户手动重启。成功后，它把 Cookie 文件绝对路径保存到项目 `.env`，其中不包含 Cookie 或 Header 值。

以后启动只需：

```bash
binance-chat start
```

诊断和查看会话同样不再传路径：

```bash
binance-chat diagnose
binance-chat session show
```

若只想构建凭证而不启动 HTTP 服务，可使用
`binance-chat setup /path/to/www.binance.com_cookies.txt`。

完整流程：

```mermaid
sequenceDiagram
    autonumber
    actor U as 用户
    participant S as binance-chat start / setup
    participant F as cookies.txt
    participant B as 临时 Chrome
    participant A as Binance API
    participant E as .env
    participant R as 后续 serve / Python API

    U->>S: 仅一次：提供 cookies.txt 路径
    S->>F: 校验 Cookie 并读取已保存动态头
    S->>A: get-my-profile 探测
    alt 已有凭证有效
        A-->>S: success
    else 首次构建或动态头失效
        loop 最多 2 次瞬时重试
            S->>B: 注入 Cookie，打开隔离 Chat 页面
            B->>A: 浏览器生成动态头并请求 profile
            A-->>B: 已认证 profile
            B-->>S: 动态头 + 刷新 Cookie
            S->>B: 立即关闭
        end
        S->>F: 原子回写 Cookie + 动态头元数据
    end
    S->>E: 只保存 Cookie 文件绝对路径
    Note over U,E: 从此不再重复提供数据
    R->>E: 自动读取路径
    R->>F: 构建 BinanceSession
    R->>A: 获取内存中的短期 WS token
```

写入使用临时文件加原子替换，POSIX 权限会自动收紧为 `0600`。程序在普通注释行中保存白名单头元数据；
该行不含 Cookie 副本，curl 和常见 cookies.txt 工具会把它当作注释忽略。服务运行期间收到的 `Set-Cookie`
也会同步回该文件。注释元数据只是编码、不是加密，整个文件都应按登录凭据保护。

### 高级备用：Copy as fetch

`Copy as fetch` 比 cookies.txt 多出 `device-info`、`fvideo-token` 等动态头，但其中
`credentials: "include"` 不会包含 Cookie 值，所以它不能单独作为登录态。把它和 cookies.txt 合并即可：

```bash
binance-chat session import-fetch \
  --cookie-file /path/to/www.binance.com_cookies.txt
```

运行后粘贴完整 `fetch(...)`，按 `Ctrl-D`。解析器只接受 `https://www.binance.com`，使用 JSON 解析而非
执行 JavaScript，只保留白名单头；原始 fetch 文本不会保存。导入后可运行上述 `diagnose`。若动态头后来失效，
程序会自动退回临时 Chrome 引导。正常使用不需要提供 Copy as fetch。

Cookie 可以维持会话但不能保证永久登录：Binance 主动撤销、认证 Cookie 到期或触发重新验证时，仍需在浏览器
重新登录并导出一份新文件。不要把 cookies.txt 或 Copy-as-fetch 发到聊天、提交到 Git，或放进 shell 历史。

## 备选：导入 Copy as cURL

1. 在 Chrome 登录 Binance，打开 `https://www.binance.com/zh-CN/square/chat`。
2. 打开 DevTools → Network，筛选 `chat-list`，选择
   `/bapi/c2c/v3/private/binance-chat/chat-list` 请求。
3. 右键请求 → Copy → **Copy as cURL**。
4. 不要把完整 cURL 放进 shell 命令历史。运行下面命令后粘贴，再按 `Ctrl-D`：

```bash
binance-chat session import-curl --path ./data/binance-chat.session
```

命令只解析 cURL，不执行它；不会保存原始 cURL。默认仅保留 Binance Cookie 和经过白名单过滤的协议头。

查看脱敏后的 session 元数据：

```bash
binance-chat session show
```

只读诊断（不会发送消息）：

```bash
binance-chat diagnose
```

### 可选：加密 session

```bash
export BINANCE_CHAT_SESSION_ENCRYPTION_KEY="$(binance-chat session generate-key)"
pip install -e '.[crypto]'
binance-chat session import-curl
```

密钥必须放在环境变量或 secret manager，不能和 session 文件放在一起。即使加密，session 文件仍保持 `0600`。

## 运行服务

```bash
binance-chat start
```

推荐使用 `binance-chat start`。`serve` 作为传统入口保留；若未执行过一次性配置，也仍兼容旧形式：

```bash
binance-chat serve --cookie-file /path/to/www.binance.com_cookies.txt
```

默认只监听 `127.0.0.1:8102`。若绑定到非本机地址，程序强制要求 `BINANCE_CHAT_API_KEY`；生产环境还应
在反向代理启用 TLS、来源限制和速率限制。

轻量开发界面位于 `http://127.0.0.1:8102/`，OpenAPI 文档位于
`http://127.0.0.1:8102/docs`。WebUI 只是下列 REST/SSE API 的客户端，不会绕过 API Key 或创建另一套聊天逻辑。

下面的 `curl` 示例假设仅在本机监听且未配置 API key；配置后需为每个 `/v1/*` 请求加入
`-H 'X-API-Key: ...'`。公开的 `/healthz` 只返回最小存活状态，不暴露账号或文件信息。

状态：

```bash
curl http://127.0.0.1:8102/v1/status
```

重新录入 Netscape cookies.txt。该接口先在内存中校验内容，再原子写入配置的 Cookie 文件并重建客户端：

```bash
curl -X PUT http://127.0.0.1:8102/v1/session/cookies \
  -H 'X-API-Key: your-key' \
  -H 'Content-Type: text/plain' \
  --data-binary @/path/to/www.binance.com_cookies.txt
```

Cookie 内容不会出现在响应中。无文件、空文件或过期文件都不会阻止 FastAPI 启动；此时 `/healthz` 仍返回
存活状态，`/v1/status` 返回 `NO_SESSION` 或相应错误，聊天接口返回 `503`，直到上传有效 Cookie。

列会话：

```bash
curl http://127.0.0.1:8102/v1/chats
```

按联系人精确名称发送：

```bash
curl -X POST http://127.0.0.1:8102/v1/messages \
  -H 'Content-Type: application/json' \
  -d '{"target":"联系人精确名称","text":"hello"}'
```

按 `sessionId` 发送：

```bash
curl -X POST http://127.0.0.1:8102/v1/messages \
  -H 'Content-Type: application/json' \
  -d '{"session_id":"会话ID","session_type":"PRIVATE","text":"hello"}'
```

读取历史：

```bash
curl 'http://127.0.0.1:8102/v1/chats/会话ID/messages?rows=100&direction=down'
```

订阅实时事件：

```bash
curl -N http://127.0.0.1:8102/v1/events
```

查询未读会话，并在处理完成后显式标记已读：

```bash
curl 'http://127.0.0.1:8102/v1/unread?rows=100' \
  -H "X-API-Key: $BINANCE_CHAT_API_KEY"

curl -X POST 'http://127.0.0.1:8102/v1/chats/会话ID/read' \
  -H "X-API-Key: $BINANCE_CHAT_API_KEY"
```

读取历史或收到 SSE 事件不会自动标记已读。调用方应当先完成消息处理，再调用 `read`；SSE 断线重连后应重新查询 `unread`，以 Binance 服务端未读状态补偿可能漏掉的实时事件。

## Agent CLI 和 Skill

安装项目后会提供独立的 `bnchat` Agent CLI。它只调用本地 Docker 暴露的 FastAPI HTTP API；Docker 服务是唯一连接 Binance 的组件。CLI 默认输出机器可解析 JSON，`--pretty` 可用于非流式结果的人类可读格式。CLI 不读取或输出 Cookie，也没有 `--api-key` 参数。API key 只由 `Settings` 从环境或 `.env` 读取，并在配置时作为 `X-API-Key` 发送。

从项目目录外运行时，CLI 会回退读取 `~/.config/bnchat2api/agent.env`；也可以通过 `BINANCE_CHAT_AGENT_ENV_FILE` 指定配置文件。该文件应保持 `0600`，不要把 API Key 放进命令参数、日志或 Agent 提示词。

本机开发可将 CLI 和 Skill 直接链接到当前项目，避免复制配置或产生两份 Skill：

```bash
uv tool install --editable .
mkdir -p ~/.config/bnchat2api ~/.codex/skills
chmod 700 ~/.config/bnchat2api
ln -s "$PWD/.env" ~/.config/bnchat2api/agent.env
ln -s "$PWD/.agents/skills/binance-chat" ~/.codex/skills/binance-chat
```

若目标已存在，请保留原配置并使用 `BINANCE_CHAT_AGENT_ENV_FILE` 显式选择，不要直接覆盖其他环境的凭证。

默认服务 URL 优先使用 `BINANCE_CHAT_API_URL`，否则使用
`http://127.0.0.1:${BINANCE_CHAT_HOST_PORT:-8102}`。`--url` 可覆盖 URL，`--timeout` 设置 HTTP 超时和事件等待总时限：

```bash
bnchat status
bnchat --pretty status
bnchat chats --type private --limit 100
bnchat chats --type group --limit 100
bnchat unread --type all --limit 100
bnchat history SESSION_ID --type private --limit 100
bnchat read SESSION_ID
bnchat send --session-id SESSION_ID --type private --text 'hello'
bnchat send --session-id GROUP_SESSION_ID --type group --text 'hello' --no-wait
bnchat send --target '联系人精确名称' --text 'hello'
bnchat history SESSION_ID --type private --limit 100 --direction down
bnchat history GROUP_SESSION_ID --type group --before MESSAGE_ID
bnchat events
bnchat events --limit 10 --timeout 30
bnchat --url http://127.0.0.1:8111 --timeout 15 events --limit 0
```

先用 `chats` 按 `private` 或 `group` 找到准确的 `sessionId`，发送时优先使用 `--session-id` 并显式指定 `--type`。`--target` 只用于精确名称备用解析，服务端会决定实际会话类型。处理未读消息时使用 `unread -> history -> read`，只有处理成功后才执行 `read`。`history` 默认和最大返回数都是 100。`events` 将 SSE 的每个 `data:` JSON 输出为一行 NDJSON，并在达到限制、连接结束或超时时输出 summary；超时没有事件时正常返回，不会无限挂起，重连后使用 `unread` 补偿。发送确认超时后，只有对同一逻辑消息复用同一个 UUID v4 `--idempotency-key` 才可重试。

完整的命令式 Agent 操作规则见 [`.agents/skills/binance-chat/SKILL.md`](.agents/skills/binance-chat/SKILL.md)。

## Python API

运行过一次 `setup` 后，Python 代码也不再传路径：

```python
import asyncio

from binance_chat_api import configured_cookie_client


async def main():
    async with configured_cookie_client() as client:
        chats = await client.list_chats()
        print(chats.total)


asyncio.run(main())
```

传统 session 文件：

```python
import asyncio

from binance_chat_api import BinanceChatClient, SessionStore


async def main():
    store = SessionStore("./data/binance-chat.session")
    session = store.load()

    async with BinanceChatClient(session, session_store=store) as client:
        chats = await client.list_chats()
        session_id, session_type = await client.resolve_target("联系人精确名称")
        sent = await client.send_text(
            session_id,
            "hello",
            session_type=session_type,
        )
        print(sent.model_dump())


asyncio.run(main())
```

事件处理器：

```python
async def on_event(event: dict):
    if event.get("msgType") == "U_TEXT":
        print(event)


client.add_event_handler(on_event)
```

## 设计边界

```mermaid
flowchart LR
    A["本人在 Chrome 登录一次"] --> B["cookies.txt"]
    B --> C["同一文件原子回写\nCookie + 注释中的白名单 headers"]
    B --> I["必要时临时 Chrome\n生成动态 headers 后关闭"]
    I --> C
    C --> D["私有 HTTP 接口\nprofile / chat-list / history"]
    D --> E["运行时 common/token"]
    E --> F["内存中的短期 WS token"]
    F --> G["im.binance.com/binance_chat"]
    G --> H["Python Client / FastAPI / SSE"]
```

- 它像 Telethon 的地方：session 抽象、连接生命周期、事件分发、重连、异步发送。
- 它不像 Telethon 的地方：没有独立的 MTProto `auth_key`，不能自行生成长期登录态；持久凭据仍是浏览器 Cookie
  和设备指纹头。
- Cookie、CSRF、设备指纹、出口 IP 或浏览器版本变化都可能使会话提前失效。
- `Copy as fetch` 本身不包含 `credentials: include` 所引用的 Cookie，必须和 cookies.txt 配合。
- 同一 session 默认只能由一个进程持有。不要让多个副本同时连接同一账号。
- 发送超时返回“delivery unknown”，不会自动换 `localId` 重发，以避免重复消息。调用方若确认需要重试，可为同一逻辑
  消息复用原 UUID v4 `idempotency_key`。

完整的实测协议记录见 [`docs/PROTOCOL.md`](docs/PROTOCOL.md)。

## Docker

Docker 使用具名卷读写同一个 cookies.txt，并强制设置 API key。镜像内包含 Playwright Chromium，但它只在
首次构建凭证或动态头失效时临时启动，完成后立即关闭。先创建配置并修改开发 key：

```bash
cp .env.example .env
# 编辑 .env 中的 BINANCE_CHAT_API_KEY
```

无需预先准备 Cookie 即可启动：

```bash
docker compose up -d --build
```

打开 `http://127.0.0.1:8102/`（或 `.env` 中 `BINANCE_CHAT_HOST_PORT` 指定的端口），填写 `.env` 中的 API Key，然后选择或粘贴浏览器导出的
Netscape `cookies.txt`。也可以完全跳过 WebUI，直接调用恢复接口：

```bash
curl -X PUT http://127.0.0.1:8102/v1/session/cookies \
  -H "X-API-Key: $BINANCE_CHAT_API_KEY" \
  -H 'Content-Type: text/plain' \
  --data-binary @/path/to/www.binance.com_cookies.txt
```

Compose 只把端口映射到 `127.0.0.1:${BINANCE_CHAT_HOST_PORT:-8102}`。若 8102 已被占用，可在 `.env` 设置
`BINANCE_CHAT_HOST_PORT=8111`；该变量只改变宿主机端口，容器内部仍监听 8102。Cookie、浏览器生成的白名单动态头以及后续 `Set-Cookie`
都保存在 `binance-chat-data` 具名卷的 `/app/data/www.binance.com_cookies.txt`，容器重建不会丢失，且服务对其
具有读写权限。`docker compose down` 保留该卷；只有显式执行 `docker compose down -v` 才会删除登录态。

所有 `/v1/*` 请求仍须携带 `.env` 中的 `X-API-Key`。`/healthz` 保持无鉴权并只返回最小存活状态，便于
Compose 健康检查。镜像以 UID 10001 非 root 用户运行，根文件系统只读，临时浏览器数据位于 tmpfs；`.dockerignore`
排除 `.env` 和本地凭据，避免进入镜像构建上下文。

## 测试

```bash
pytest -q
ruff check .
```

测试使用虚构凭据和离线协议帧，不访问 Binance，也不会发送消息。
