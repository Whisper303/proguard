# ProGuard 0.3.0

ProGuard 是 Claude Code 的 pro 额度守卫，同时提供 OpenAI 兼容网关、GPT Action 和 MCP 工具适配。本地代理把主循环固定到 flash，只允许只读 advisor 和显式手动模式按预算使用 pro；插件提供 advisor、hooks、状态栏和只读状态页。

## 环境

- **Windows 10/11**：已实测。
- **macOS/Linux**：启动方式、临时目录、`proguard` 包装脚本和 Claude CLI 发现已做兼容；未在真实 macOS/Linux 上实测。
- **Claude Code 2.1.x**。
- **Python 3.10+**，运行安装脚本的解释器需要 `aiohttp`（可选 `Pillow` 用于图片缩放）。
- 不需要 LibreOffice。

## 安装

1. 把整个包解压到固定目录，安装后不要移动或删除该目录。
2. 用同一个带 `aiohttp` 的 Python 运行：

   ```bat
   python "<解压目录>/proguard/app/install.py"
   ```

   缺少 aiohttp 时可以加 `--install-deps`，脚本会尝试 `pip install aiohttp`。
3. 安装完成后重启 Claude Code 会话 / VS Code 窗口。

Windows 安装脚本会生成 `proguard.cmd`；macOS/Linux 会生成可执行的 `proguard`。安装脚本会备份 Claude settings、把主模型/Sonnet/Haiku 映射到 flash、注册本地 marketplace、安装并启用插件、写入 statusLine，并启动代理。

## 使用

```bat
proguard.cmd status        # macOS/Linux: ./proguard status
proguard.cmd pro on --minutes 30 --calls 6
proguard.cmd pro off
proguard.cmd reset session
proguard.cmd doctor
proguard.cmd token         # GPT Action/MCP 使用的本地 action token
```

打开 `http://127.0.0.1:8787/` 可以看只读状态页。`/__proguard/status` 是 JSON。只有 API 路径会转发到上游；根路径不会。

## pro 的两条通道

1. **自动只读顾问**：主 agent 在非平凡改动后调用 `proguard:advisor`。它只读、不改代码，最多 2 次 pro 请求/会话；纯文本审查通常 1 次，带一张截图审查 2 次。
2. **手动 pro 模式**：`pro on --minutes 30 --calls 6`。开启后主循环可以使用 pro，额外 6 次；到时或用完自动关闭。仍受每天 12 次、500k pro 输入 token 的限制。

超出预算时，顾问请求降级为 flash 并注入提示；主循环的 pro 请求静默改写为 flash；过大的顾问上下文直接返回 400。

## 运行兼容

- **平台**：Windows 实测；macOS/Linux 的 `pythonw`/`DETACHED_PROCESS`、`%TEMP%`、`proguard.cmd`、扩展内 `claude.exe` 发现都有对应分支，但未实测。
- **环境/依赖**：`install.py --install-deps` 可补 aiohttp；端口冲突自动选 8787-8799；代理未启动由 SessionStart 拉起；路径含空格/中文使用参数数组和引号；`proguard start` 可手动兜底。
- **客户端/网络**：同时接受 `/v1/messages` 和 `/anthropic/v1/messages`；支持 Claude Code CLI 与 VS Code；请求头缺失时依靠 advisor marker；上游代理失败自动直连。
- **Anthropic 兼容**：`/v1/messages`、`/v1/messages/count_tokens`、`/v1/messages/batches` 继续按原样转发，只有 `model` 被策略改写。

## 系统代理捕获（可选，Windows）

默认不开启。它用来捕获**愿意走 Windows 系统代理**的其他软件，而不是所有进程；适合浏览器、Electron 和遵守 `HTTP(S)_PROXY` 的 CLI。

```bat
proguard.cmd system-proxy enable --mode observe --yes --install-deps
proguard.cmd system-proxy status
proguard.cmd system-proxy mode enforce
proguard.cmd system-proxy disable --yes
```

- 只对 `config.json` 里 `system_proxy.providers` 配置的 AI 域名做 TLS 解密；其他 HTTPS 只做隧道，不解密。
- `observe` 只记录主机、模型、状态，不改写；`enforce` 才把非 flash 模型改写成配置里的 flash 模型。
- 覆盖范围：使用 WinINET/系统代理或 `HTTP(S)_PROXY` 的应用。忽略系统代理、证书固定、QUIC/HTTP3、非 HTTP/gRPC 的应用抓不到；这不是 TUN/驱动级全覆盖。
- 启用会安装 CurrentUser Root 的本地 CA、设置 Windows 用户代理和 `HTTP(S)_PROXY`/CA 环境变量，并启动 mitmdump；`disable` 会恢复代理/环境并移除 CA。
- 需要 `mitmproxy`；`--install-deps` 可尝试 `pip install mitmproxy`。系统代理是 Windows 专用，macOS/Linux 暂未实现。
- 安全：仅在你自己的机器上使用；只解密 AI 域名；账本不记录 prompt、回复、base64 图片或密钥；部分安全软件会拦截 CA 安装。启用后重启需要代理的应用。
- 捕获结果显示在状态页“最近系统代理请求”，数据来自主代理的 `/__proguard/recent?source=system_proxy`。

## OpenAI 兼容网关

新增：

- `GET /v1/models`
- `POST /v1/chat/completions`（支持流式）

模型别名：

- `proguard-flash`：主循环，强制 flash。
- `proguard-pro`：显式 pro，按 pro 预算放行。
- 直接发 `deepseek-v4-pro` 时，默认改写为 flash；只有带 `X-ProGuard-Use: advisor` 才按 pro 预算放行。
- 会话分组：`X-ProGuard-Session` 或 body 的 `user`。

鉴权：

- 默认把客户端的 `Authorization`/`x-api-key` 原样转发给上游（客户端自带 DeepSeek key）。
- 如果在 `config.json` 设置 `upstream_api_key`（或环境变量 `PROGUARD_UPSTREAM_API_KEY`），网关要求 Bearer 等于 `proguard token`，并用配置的 upstream key 转发；客户端看不到真实 key。
- 配置项 `openai.upstream` 默认 `https://api.deepseek.com/v1/chat/completions`，可替换为其他 OpenAI 兼容端点。

注意：ChatGPT 网页本身不能把模型端点换成 ProGuard；这个网关面向 OpenAI 兼容客户端、API 工具和 Custom GPT Action。

## GPT Action

- OpenAPI 规范：`GET /__proguard/openapi.json`
- 动作端点：`/__proguard/action/status`、`/__proguard/action/advisor`、`/__proguard/action/review`
- 在 Custom GPT 里创建一个 Action，导入上面的 OpenAPI；把 `servers[0].url` 改成你的公网 HTTPS 地址（`public_base_url`）。
- 公网访问需要隧道或反向代理，例如 Cloudflare Tunnel、Tailscale Funnel 或自己的 HTTPS 网关；默认代理只监听 `127.0.0.1`。
- Action 的 Bearer 有两种模式：
  - 未设置 `upstream_api_key`：Bearer 就是你的上游 key，代理原样转发。
  - 设置了 `upstream_api_key`：Bearer 是 `proguard token` 的输出，真实上游 key 留在本机配置/环境里。
- 公网暴露前请确认 Bearer 鉴权和预算；Custom GPT 的用户会消耗你的 pro 预算。

## MCP

`app/mcp_server.py` 是一个新的 stdio MCP server，提供：

- `proguard_status`
- `proguard_advisor`
- `proguard_review`

MCP 客户端配置示例：

```json
{
  "mcpServers": {
    "proguard": {
      "command": "<同一个 Python>",
      "args": ["<解压目录>/proguard/app/mcp_server.py"]
    }
  }
}
```

它调用本机代理；代理没启动时会尝试 `proguard start`。上游 key 从 `upstream_api_key`/`PROGUARD_UPSTREAM_API_KEY` 或 Claude settings 的 `ANTHROPIC_AUTH_TOKEN`/`ANTHROPIC_API_KEY` 读取。当前是 stdio MCP；ChatGPT 的远程 MCP 接入未内置，Custom GPT 请使用上面的 Action。

## 工作原理

```text
Claude Code / OpenAI client / GPT Action / MCP
        -> 127.0.0.1:8787
        -> https://api.deepseek.com/...
```

Claude Code 的插件 hooks 只能约束工具调用，约束不了发给 API 的 model，所以真正生效的是本地代理。代理根据请求头、路径和会话信息区分请求：

- Claude Code 主循环、auxiliary、compaction 固定 flash
- 只有只读 `proguard:advisor` 子代理按预算放行 pro
- OpenAI 网关的 `proguard-pro` 或 `X-ProGuard-Use: advisor` 按预算放行 pro
- GPT Action/MCP 的 advisor/review 按预算放行 pro

插件负责启动代理、注入策略、图片读取去重、截图路径限制、advisor 子代理、`/pro-review` 和状态栏。

## 配置

配置在 `~/.proguard/config.json`，新增的主要键：

```jsonc
{
  "upstream": "https://api.deepseek.com/anthropic",
  "upstream_api_key": "",
  "public_base_url": "",
  "openai": {
    "enabled": true,
    "upstream": "https://api.deepseek.com/v1/chat/completions",
    "models": { "flash": "proguard-flash", "pro": "proguard-pro" },
    "use_header": "X-ProGuard-Use",
    "advisor_values": ["advisor", "pro"],
    "session_header": "X-ProGuard-Session",
    "max_output_tokens": 4096
  },
  "action": {
    "enabled": true,
    "max_output_tokens": 2048
  },
  "pro": {
    "auto_calls_per_session": 2,
    "calls_per_day": 12,
    "input_tokens_per_day": 500000,
    "max_text_bytes_per_request": 204800,
    "max_images_per_request": 2
  },
  "manual": { "default_minutes": 30, "default_calls": 6 }
}
```

修改后运行 `proguard restart`（Windows 为 `proguard.cmd restart`）。

## 排查

- **Claude Code 报连接失败**：代理没启动，运行 `proguard start`，再 `proguard doctor`。
- **端口被占**：安装脚本会自动选 8787-8799，也可 `--port 8790`。
- **aiohttp 缺失**：用带 aiohttp 的 Python 运行，或 `install.py --install-deps`。
- **图片仍被重复读**：hooks 可能被 `disableAllHooks` 禁用；代理仍会做请求内去重。
- **pro 仍出现**：运行 `proguard status` 看最近一次决策；主循环的 pro 请求应显示 `rewrite`。若显示 `PRO` 且手动模式没开，检查是否走了 advisor。
- **token 显示 `~`**：上游未返回 usage，ProGuard 用字节和图片估算；硬限制仍以调用次数和文本字节为准。
- **状态栏不显示**：实现的是 Claude Code `statusLine`，不是 VS Code 原生底栏；用 `proguard status` 查看。
- **GPT Action 401**：检查 Bearer；设置 `upstream_api_key` 时用 `proguard token`，否则用上游 key。
- **GPT Action 429**：pro 预算用完；调高 `config.json` 的 pro 限额或 `proguard pro on`。
- **MCP 无响应**：确认客户端使用 stdio、同一个 Python，并先 `proguard start`。

## 卸载

```bat
python "<解压目录>/proguard/app/uninstall.py" --dry-run
python "<解压目录>/proguard/app/uninstall.py"
```

会停止代理、禁用/卸载插件、移除状态栏，并按安装前备份恢复 base URL 和模型映射。加 `--purge` 才会删除 `~/.proguard` 数据。

## 安全

- 默认只监听 `127.0.0.1`。
- 公网暴露必须使用 HTTPS 隧道/反向代理，并配置 Bearer；不要在无鉴权的情况下把 Action/网关暴露到公网。
- 设置 `upstream_api_key` 时，客户端只拿 action token，真实上游 key 留在本机；未设置时，客户端携带的上游 key 会被原样转发。
- 日志和账本不记录 prompt、回复、base64 图片或密钥。

## 说明

- 本包是 Claude Code 插件 + 本地代理，并提供 OpenAI 兼容网关、GPT Action 和 MCP 适配；ChatGPT 网页本身仍不能把模型端点换成 ProGuard。
- 安装后不要移动或删除解压目录，插件和状态栏会引用其中的绝对路径。
- 预算按 pro API 请求计数；一次顾问审查可能包含 1-2 次请求。
