# 配置参考

配置分三层，优先级：**运行时配置（config.json / 设置页） > 环境变量（bot/.env） > 代码默认值**。

---

## 1. 环境变量（bot/.env）

| 变量 | 默认 | 说明 |
|---|---|---|
| `BOTNAME` | `DSH` | 机器人显示名（日志/消息池里用它标识“机器人自己”） |
| `APPID` / `APPSECRET` | 必填 | QQ 开放平台凭据 |
| `OWNER_OPENID` | 空 | 主人 openid；留空则**第一条私聊自动认领** |
| `BRIDGE_URL` | `http://127.0.0.1:39061` | 插件桥地址 |
| `BRIDGE_TOKEN` | 空 | 必须与 profile 里 `qq-bridge.config.token` 一致 |
| `QQ_SANDBOX` | `0` | 1 = 走沙箱域名（需要沙箱环境） |
| `GROUP_ENABLED` / `C2C_ENABLED` | `1` | 群 / 单聊总开关（会被运行时配置覆盖） |
| `GROUP_FULL_MODE` | `1` | 群全量消息模式：能看到每条群消息（只作上下文） |
| `GROUP_CHIME_MIN` / `GROUP_CHIME_COOLDOWN` | `8` / `240` | 群里主动插话的门槛与冷却 |
| `OWNER_ROLE_CHECK` | `1` | 用平台接口校验群主身份；内邀能力未开通时置 0，改用群里 `/绑定` |
| `HTTP_TIMEOUT` | `60` | SDK HTTP 超时（秒） |
| `MAX_CHARS` | `1600` | 单条消息最大字数，超出分段 |
| `PULL_WAIT_MS` | `25000` | 长轮询等待时间（毫秒） |
| `ACK_DELAY_S` / `ACK_TEXT` | `12` / `（还在处理，请稍等…）` | 慢回合的“正在处理”提示 |
| `DEBOUNCE_MS` / `DEBOUNCE_MAX_MS` | `1800` / `6000` | 连发合并：安静 1.8s 或最长 6s |
| `PANEL_HOST` / `PANEL_PORT` | `127.0.0.1` / `39062` | 设置页监听地址 |

---

## 2. 运行时配置（`bot/config.json`，可在设置页里改，改完即时生效）

### 总开关与通道
| 键 | 默认 | 说明 |
|---|---|---|
| `enabled` | `true` | 总开关，关掉后私聊/群聊都不响应 |
| `c2c_enabled` / `group_enabled` | `true` | 单聊 / 群聊单独的开关 |
| `group_full_mode` | `true` | 群全量消息（需平台审核通过） |
| `group_at_only` | `false` | **仅接收@消息**：开 = 不带 @ 的普通发言一律丢弃（点名/别名也不算），指令不受影响 |
| `group_at_cmd_only` | 跟随 `group_at_only` | **仅接收@指令**：开 = 没 @ 就发出的 `/指令` 不再识别；普通发言不受影响。老配置只开了 `group_at_only` 时按 true 迁移，行为不变 |
| `md_auto` | `true` | 回复像 Markdown 时用 `msg_type=2` 发送 |
| `capture_enabled` | `true` | 允许 `/截图`、`/窗口` |
| `desired_running` | `true` | 守护进程是否应保持机器人运行（`--stop` 会置 false） |

### 群聊主动消息
| 键 | 默认 | 说明 |
|---|---|---|
| `group_mode` | `A` | `A`=主会话内判断（现状）；`B`=独立判断会话先筛（REPLY/SKIP），需要回复时把消息池原文+理由交给主模型 |
| `pool_ttl_s` / `pool_max` | `1800` / `100` | 消息池窗口（引用解析 / 撤回 / 插话判断共用） |

> 历史消息与消息池转写都带 `[HH:MM]` 时间戳；模型可用 `qq_history` 工具（插件注册）按关键词/会话检索最近 200 条带时间戳的历史。
>
> 发图片/文件：模型调用 `qq_send_file(path, convKey?)`（插件注册）→ 插件 POST 面板 `/api/admin {action:send_file}` → 机器人上传后写回回执。成功返回 `message_id`，失败返回 `error`/`code`/`status`/`trace_id`。老的 `[[send_file: 绝对路径]]` 标记仍然可用，但拿不到结果。

### 群聊节奏
| 键 | 默认 | 说明 |
|---|---|---|
| `chatter_batch` | `8` | 攒够几条群消息触发一次“要不要插话”的判断 |
| `chatter_max_s` | `120` | 最长等待多久强制判断一次 |
| `chatter_cooldown_s` | `45` | 判断后冷却，避免刷屏 |
| `bot_say_memory_s` | `300` | “我刚说过什么”的记忆窗口 |
| `quiet_hours` | 空（不静默） | 静默时段（@ 仍会回），格式 `HH:MM-HH:MM` |
| `stuck_turn_s` | `180` | 回合卡死判定，超过就把队列放开 |

### 流式（平台仅在单聊支持）
| 键 | 默认 | 说明 |
|---|---|---|
| `stream_enabled` | `true` | 私聊流式输出 |
| `stream_mode` | `api` | `api`=`stream_messages`（官方契约，需 `api.sgroup.qq.com`）；`messages` 已废弃 |
| `stream_interval_ms` | `500` | 帧间隔，官方建议 ≥400ms |
| `stream_min_chars` | `14` | 少于此长度的增量先攒着，避免碎帧 |

### 引用消息
| 键 | 默认 | 说明 |
|---|---|---|
| `quote_enabled` | `true` | 识别引用，把被引用原文/来源带给模型 |
| `quote_context_chars` | `300` | 被引用原文带给模型时的截断长度 |
| `quote_probe` | `false` | 排查用：把平台原始引用字段打进日志 |

### 其他
| 键 | 默认 | 说明 |
|---|---|---|
| `max_chars` | `1600` | 单条最大字数 |
| `image_max_mb` / `image_cache_s` | `10` / `120` | 图片大小上限 / 兼容保留（`image_cache_s` 已停用：不再把上一条消息的图片复用给下一条，避免发送者归属错乱） |
| `rate_limit_per_hour` | `0` | 每会话每小时消息上限（0=不限） |
| `group_allowlist` / `c2c_allowlist` | 空 | 白名单 openid，逗号分隔，空=全部 |
| `bot_aliases` | `蓝色大肥鱼,大肥鱼,机器人,DSH,dsh` | 群里被叫到的别名 |
| `bridge_url` / `bridge_token` | 空 | 覆盖 `.env` 里的桥地址/令牌 |
| `appid` / `appsecret` | 空 | 覆盖 `.env` 凭据（改完需重启） |
| `panel_host` / `panel_port` | `127.0.0.1` / `39062` | 设置页 |

---

> ⚠️ **改了 `runtime_config.py` 里的默认值（新增键）后，必须重启守护进程**（设置页点「重启守护进程」，或 `stop-bot.bat` 再 `run-bot.bat`）。
> 设置页由守护进程内的面板线程提供，它的 `DEFAULTS` 是进程启动时导入的；只重启机器人子进程不会刷新，
> 症状就是「设置页看不到新键 / 保存后又变回原值」。

## 3. 插件侧配置（profile 的 `cordis.patch.yml`）

| 键 | 默认 | 说明 |
|---|---|---|
| `host` / `port` | `127.0.0.1` / `39061` | 桥监听地址 |
| `token` | `''` | 请求头 `x-bridge-token`，**生产必须设置** |
| `cwd` | `process.cwd()` | 新建 Session 的工作目录 |
| `statePath` | 系统临时目录 | 会话映射持久化 |
| `approvalTimeoutMs` | `150000` | 审批超时；超时动作由 `approvalDefault`（默认 `reject`）决定 |
| `contextLines` | `12` | 群聊滚动上下文行数 |
| `modelProvider` / `model` / `reasoningEffort` | 空 | 桥接会话的兜底模型。设置页「模型路由」里没给某通道指定模型时用它；三项都留空则不钉模型，沿用 DSH 会话默认 |
| `autoStartBot` | `true` | DSH 生命周期：插件启动时用 `bot/main.py --start` 接管并拉起 supervisor；DSH 关闭时写 `stop.flag` 停掉 supervisor+child |
| `c2cAutoSuggest`（设置页持久化到 `settings.json`） | `false` | 「私聊自动建议」开关；打开后 Agent 在私聊最终回答前可调用 `qq_suggest` 提供 1~3 条建议，每条 ≤20 字；有建议的流式回合走 append + 空 `state=20` + `suggest_prompt`（正文末帧后等 0.5 秒再收尾）；关闭时行为与旧版一致 |
| `streamEnabled` / `streamIntervalMs` | `true` / `250` | 插件侧把 token 增量推给机器人 |
| `quoteContextChars` | `300` | 提示词里被引用原文的长度上限 |

---

## 4. 设置页

- **DSH 左侧导航栏「QQ 机器人」** —— 开关、数字、凭据、启停按钮、实时日志（最近 200 行）；
- DSH 内：设置 → 「QQ 机器人」——同一批开关（官方样式、官方 token），与网页设置**并存**，改哪个都生效
- **私聊自动建议**：设置页「私聊」分区开关 `c2cAutoSuggest`（默认关），存插件数据目录 `settings.json`；打开后提示词会要求 Agent 在最终回答前调用 `qq_suggest` 工具（1~3 条、每条 ≤20 字），bot 通过 SDK `suggest_prompt` 把建议挂到该条私聊回复下：无建议回合保持原版 `replace` / `state=10` 流式；有建议回合全程 `input_mode=append`（正文 `state=1 append`、逐帧递增 `msg_seq`，最后一帧正文后等 0.5 秒，再发空正文 `state=20 append` + `suggest_prompt`；`state=10` 仅在 `state=20` 失败时回退）。
- **模型路由**：「模型路由」分区给群聊 / 私聊分别选 provider → model → 推理强度。下拉项来自宿主 `modelController.catalog()`，目录不可用时退回手填。值存在插件数据目录的 `settings.json` 的 `modelGroup` / `modelC2c`，不在 `bot/config.json`；留空 = 跟随 profile 的 `modelProvider/model/reasoningEffort`。改完该通道已绑定的会话在**下一条消息**重新 `selectModel`，另一通道不受影响；要彻底不钉模型就把 profile 那三项也留空。。
## 群聊 @ 人的实现与限制（对齐官方 text-chain 文档）

| 能力 | 嵌入文本 | 支持的消息类型 | 条件 |
|---|---|---|---|
| @用户 | <qqbot-at-user id="member_openid" /> | 仅 markdown | id 填被 @ 群成员的 member_openid |
| @全部成员 | <qqbot-at-everyone /> | 文本 / markdown | 机器人须为群管理员，每群每天 1 次 |

旧协议 <@userid>、@everyone 官方已标记即将弃用；频道的 <@!openid> 对群/单聊无效。

本项目做法：收到群消息时记录 conv -> {群友XXXX: member_openid}；发送前把 @群友XXXX 换成 at 标签并自动切 markdown；拿不到 openid 的成员保持文本，不发坏标签；成员接口 GET /v2/groups/{group_openid}/members 实测 40012010（应用无接口访问权限），开通后才可能补全成员表。

## 静默时段（quiet_enabled / quiet_hours）

- quiet_enabled（默认 true）：关掉后静默时段完全失效；
- quiet_hours：HH:MM-HH:MM，支持跨午夜（如 23:30-07:00），按本机时间判断；
- 只影响群里主动插话（Plan A/B 判断）；@ 与私聊不受影响；
- 设置页该行会实时显示当前是否静默与下次切换时间。

## 启动方式（重要）

- 不要用 DSH 的后台任务启动机器人：会占住 DSH 重启，任务被杀还会带走守护进程；
- 正确做法：双击 bot/run-bot.bat（内部 pythonw，无控制台、分离进程），或 Start-Process pythonw.exe -ArgumentList '-u','main.py','--supervise' -WindowStyle Hidden；
- 看日志：DSH 左侧导航栏「QQ 机器人」的运行日志，或 bot/logs/viseron_qqbotpy.log。

## 新增设置项的硬规则

任何新设置项必须同时加进 bot/runtime_config.py 的 DEFAULTS，否则 /api/config 保存时被静默丢弃（页面表现为“开了又变回关”）。插件侧对应 plugin/lib/index.js 的 DEFAULT_CONFIG。
