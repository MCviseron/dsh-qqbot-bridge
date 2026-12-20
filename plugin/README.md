# dsh-qq-bridge

> 改设置页（`lib/client.js`）前必读 [`docs/settings-ui-rules.md`](docs/settings-ui-rules.md)；
> 违反会被 `node test/settings-ui.test.mjs` 拦下（CI 也会跑）。

## 安装

**规则只有一条：profile 里的 `name` 永远是裸名 `dsh-qq-bridge`，profile 的
node_modules 里必须有同名包可解析。** 名字解析不到时 DSH 不会报错，而是让
`id: qq-bridge` 的配置静默落空（插件用默认配置跑：statePath / cwd / token 全丢）。

npm 上的包名是 scoped 的 `@mcviseron/dsh-qq-bridge`。**发布包里 CI 会自动把条目名与
client 注册 id 改成 scoped 名**，所以 npm 安装无需任何别名手段：

```bash
npm i dsh-qq-bridge@npm:@mcviseron/dsh-qq-bridge@<版本>
```

```yaml
# profile 的 cordis.patch.yml
- insert:
    - id: qq-bridge
      name: 'dsh-qq-bridge'
```

本地开发直接 link：

```bash
npm i dsh-qq-bridge@link:/path/to/plugin
```

DeepSeek Harness Host 插件：把 QQ 会话映射成 DSH Session。

- 每条 QQ 消息 → `ctx.sessionController.prompt()`（每个会话一个 Session，首次自动 `create()`）
- `ctx.on('session/event')` 捕获 `assistant/message`，`turn/end` 时把整轮文字推给机器人
- `ctx.on('approval/request')` 把审批转给主人，返回 `allowed-once` / `rejected` / `cancelled`
- 只监听已绑定的 Session，其它会话（例如 GUI 里自己开的）不会外泄到 QQ

设置页右上角显示当前 DSH 进程加载的插件版本（`插件 vX.Y.Z`），刷新页面即可确认是否已加载新版本。

## 配置（profile 条目 `qq-bridge` 的 config）

| 键 | 默认 | 说明 |
|---|---|---|
| `enabled` | true | 关掉即整插件不启动 |
| `host` / `port` | 127.0.0.1 / 39061 | 回环监听地址 |
| `token` | '' | `x-bridge-token` 校验；须与 `bot/.env` 的 `BRIDGE_TOKEN` 一致 |
| `cwd` | `$DSH_HOME/qq-bridge/workspace` | 新 Session 的工作目录 |
| `statePath` | `$DSH_HOME/qq-bridge/state.json` | 会话映射持久化 |
| `approvalTimeoutMs` | 180000 | 审批等待上限，超时按 `approvalDefault` |
| `approvalDefault` | reject | 超时结果 |
| `modelProvider` / `model` / `reasoningEffort` | 空 | 未在设置页给某通道指定模型时的兜底（三项都空 = 不钉模型） |
| `autoStartBot` | true | DSH 生命周期：启动接管 bot，关闭时连带停 supervisor/child |
| `botDir` / `pythonPath` | 空 | 一键安装后由 `install.json` 提供；一般不要在 profile 里硬编码 |

设置页「模型路由」可按群聊 / 私聊分别指定模型（`settings.json` 的 `modelGroup` / `modelC2c`，下拉来自宿主 `modelController.catalog()`，目录不可用退回手填）。改完对应通道的会话在下一条消息重新 `selectModel`。

设置页「私聊」分区的 **私聊自动建议** 开关持久化为 `settings.json` 的 `c2cAutoSuggest`（默认 `false`）：打开后私聊提示词会要求 Agent 在最终回答前调用 `qq_suggest` 工具提供 1~3 条、每条 ≤20 字的建议；插件把 `suggest` 随 `stream` / `reply` 事件交给 bot，bot 用 SDK 的 `suggest_prompt` 显示在回复下方：有建议的流式回合全程 `input_mode=append`（逐帧递增 `msg_seq`，末帧正文后等 0.5 秒再发空正文 `state=20 append` + `suggest_prompt`）；无建议回合保持原版 `replace` / `state=10`。关闭时无提示词、工具拒绝写入、事件不带 `suggest`。

## 一键装机器人环境

设置页「机器人环境」里的 **下载 / 配置机器人** 会在 `<DSH_HOME>/qq-bridge/` 下把机器人装好：
找系统 Python（3.10+）→ 建 `venv` → pip 装 aiohttp / Pillow / viseron-qqbotpy（直连失败自动换清华镜像）
→ 复制随包的 `bot/` 源码（跳过 state/logs/`.env`/config.json）→ 写 `bot/config.json` 的
AppID / AppSecret / 分组根目录 → 用 venv 解释器拉起 `main.py --start`（强制 `desired_running=true`）。
装完落 `install.json`，之后自动启动优先用里面的 venv 解释器；重复点会复用已有 venv。

DSH 生命周期由插件接管：DSH 启动时自动拉起 supervisor，DSH 关闭/卸载插件时写 `state/stop.flag` 并结束 supervisor 与 child。

DSH 启动时插件还会自动检查一键安装副本：版本低于当前插件，或同版本但代码与随包源码不一致时，自动跑完整一键安装流程（含按 requirements 升级 venv SDK）并重启守护进程；最新版跳过，副本版本更高时不回退。失败只记日志，仍可用「下载 / 配置机器人」或 `/install` 手动兜底。

## HTTP 路由（全部要求 `x-bridge-token`，且只接受回环来源）

| 方法与路径 | 请求 | 响应 |
|---|---|---|
| `GET /health` | — | `{ok, service: ready/waiting, conversations, pendingApprovals}` |
| `GET /status` | — | `{cwd, statePath, conversations, pendingApprovals, cursor}` |
| `POST /inbound` | `{convKey, text, senderName?, isOwner?, approvalTarget?}` | `{ok, sessionId, accepted}` |
| `GET /pull?since=<seq>&wait=<ms>` | — | `{ok, cursor, events: [{type: reply\|approval\|notice, ...}]}` |
| `POST /approval` | `{approvalId, decision: allow\|reject\|cancel}` | `{ok, approvalId, decision}` |
| `POST /reset` | `{convKey}` | `{ok, convKey}`（下次消息开新 Session） |

`convKey` 约定：`group:<group_openid>` / `c2c:<user_openid>`。

## 离线自测

```bash
node test/smoke.mjs        # HTTP 载波 + 映射存储
node test/plugin.test.mjs  # 假 Context：会话创建/提示/回合捕获/审批回传
```
