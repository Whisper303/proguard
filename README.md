# ProGuard 0.3.0

Claude Code 的 pro 额度守卫，同时提供 OpenAI 兼容网关、GPT Action、MCP 工具和可选的 Windows 系统代理捕获。本地代理把主循环固定到 flash，只允许只读 advisor 和显式手动模式按预算使用 pro。

## 环境

- Windows 10/11：已实测。
- macOS/Linux：主代理的启动方式、临时目录、proguard 包装脚本和 Claude CLI 发现已做兼容；未在真实 macOS/Linux 上实测。系统代理捕获暂仅 Windows。
- Claude Code 2.1.x、Python 3.10+、aiohttp（可选 Pillow）。

## 安装

1. 解压到固定目录，安装后不要移动或删除该目录。
2. 用同一个带 aiohttp 的 Python 运行：

   ```bat
   python "<解压目录>\proguard\app\install.py"
   ```

   缺少 aiohttp 时加 `--install-deps`。
3. 重启 Claude Code 会话 / VS Code 窗口。

Windows 会生成 `proguard.cmd`；macOS/Linux 会生成 `proguard`。

## 使用

```bat
proguard.cmd status
proguard.cmd pro on --minutes 30 --calls 6
proguard.cmd pro off
proguard.cmd reset session
proguard.cmd doctor
proguard.cmd token
```

状态页：http://127.0.0.1:8787/

## 兼容

- Claude Code：`/v1/messages` 和 `/anthropic/v1/messages` 都接受；CLI 与 VS Code；请求头缺失时用 advisor marker。
- OpenAI 兼容：`GET /v1/models`、`POST /v1/chat/completions`；模型别名 `proguard-flash`、`proguard-pro`。
- GPT Action：`GET /__proguard/openapi.json`；动作端点 `/__proguard/action/status`、`/advisor`、`/review`。
- MCP：`python "<解压目录>\proguard\app\mcp_server.py"`，提供 status、advisor、review 三个 stdio 工具。
- 系统代理捕获（可选，Windows）：`proguard.cmd system-proxy enable --mode observe --yes --install-deps`；只解密配置的 AI 域名，覆盖愿意走系统代理的应用；`observe` 只记录，`enforce` 才改写模型；需要 mitmproxy 和本地 CA；不覆盖忽略系统代理、证书固定、QUIC/HTTP3 的应用；默认不启用，`disable --yes` 恢复。
- 网络：上游代理失败自动直连；端口冲突自动选 8787-8799。

ChatGPT 网页本身不能把模型端点换成 ProGuard；Custom GPT 通过 Action 或 MCP 调工具。

## 鉴权与安全

- 默认只监听 127.0.0.1。
- 默认把客户端的上游 key 原样转发；设置 `upstream_api_key`/`PROGUARD_UPSTREAM_API_KEY` 后，Action/网关要求 Bearer 为 `proguard token`，真实 key 留在本机。
- 系统代理会在 CurrentUser Root 安装本地 CA、修改 Windows 用户代理和代理/CA 环境变量；只解密配置的 AI 域名；账本不记录 prompt、回复、base64 图片或密钥。启用前请确认影响范围，`disable --yes` 可恢复。
- 公网暴露必须使用 HTTPS 隧道/反向代理和 Bearer；不要在无鉴权的情况下暴露 Action/网关。

## 卸载

```bat
python "<解压目录>\proguard\app\uninstall.py" --dry-run
python "<解压目录>\proguard\app\uninstall.py"
```

`--dry-run` 只显示将恢复的 settings；正式卸载会停止代理、卸载插件并按安装前备份恢复配置。加 `--purge` 才会删除 `~/.proguard` 数据。系统代理请先 `proguard.cmd system-proxy disable --yes`。

## 说明

- 安装后不要移动或删除解压目录；hooks 和 statusLine 会引用其中的绝对路径。
- 详细配置、排查和限制见 `proguard/README.md`。
