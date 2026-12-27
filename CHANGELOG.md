# 变更日志（CHANGELOG）

> **动 `plugin/lib/client.js`（设置页）之前，先读 [`plugin/docs/settings-ui-rules.md`](plugin/docs/settings-ui-rules.md)。**
> 同一类错（开关被别的开关拆走、分区排到保存按钮之后、新键读不回）已经复发四次，
> 现在由 `plugin/test/settings-ui.test.mjs` 在 CI 里把关。

本项目的所有显著变更都记录在这里。

格式遵循 [Keep a Changelog](https://keepachangelog.com/zh-CN/1.1.0/)，版本号遵循 [语义化版本](https://semver.org/lang/zh-CN/)。
分类约定：新增 / 修复 / 性能 / 重构 / 样式 / 测试 / 文档 / CI / 维护 / 发布 / 回滚 / 改进。

发布方式：提交 git tag plugin-v<版本号> 触发 GitHub Actions，校验通过后从 plugin/package.json 取版本发布到 npm（OIDC 可信发布，无 token）。

---

## [0.8.1] - 2026-12-28

### 文档

- `AGENT.md` 不再写死 DSH / 插件基线版本：基线改为指向 `CHANGELOG.md` 最新版本段，实际环境与上游版本以当次兼容性周检结果为准。
- DSH 兼容性周检：本机 DSH `0.3.0-rc.4`、npm 最新 `0.4.0-rc.1`；对 `0.4.0-rc.1` 的 `session/event`、`approval/request`、`agent/assistant-stream`、`sessionController`、client modules/slots、`workspaceRegistry`/`webServer` 关键契约做只读核对，未发现破坏性差异，无需功能改动。

## [0.8.0] - 2026-12-21

### 新增

- **私聊自动建议（Agent 工具 + SDK `suggest_prompt`）**：依据 SDK 0.5.0 文档，在私聊消息下方显示自动建议文本。
  - SDK：`post_c2c_message(..., suggest_prompt=[{"text":"..."}])`（最多 3 条、每条 ≤20 汉字、仅文本/Markdown）；流式只有 `input_state=20` 的末片可携带 `suggest_prompt`，需要自动建议时正文发完不能发送 `input_state=10`。
  - 插件：新增 `qq_suggest` 工具与持久化开关 `c2cAutoSuggest`（设置页「私聊」分区「私聊自动建议」，存 `dataDir/settings.json`）；开关打开时私聊提示词要求 Agent 在最终回答前调用工具，`suggest` 随 `stream` / `reply` 事件发给 bot；关闭时提示词不变、工具拒绝写入、事件不带 `suggest`。
  - bot：`send_text` 最后一片 / 降级普通消息把建议转换为 `suggest_prompt`；无建议流式完全走原版 `replace` / `state=10`，有建议的流式回合按官方 append 示例全程使用 `input_mode=append`（正文 `state=1 append` 增量、空正文 `state=20 append` + `suggest_prompt`），并按官方示例逐帧递增 `msg_seq`（普通 replace 流式保持固定 `msg_seq`）。
  - 依赖：`bot/requirements.txt` 与一键安装器提升 `viseron-qqbotpy>=0.5.0`。
- **一键安装副本随 DSH 启动自动升级兜底**：插件 `ensureBot` 首次心跳检查一键安装副本——版本低于当前插件，或同版本但代码与随包源码逐文件不一致时，自动执行完整一键安装流程（查找 Python → 复用/补齐 venv → 按 requirements 升级依赖 SDK → 复制代码 → 写配置 → 启动），随后自动重启守护进程加载新副本；已是最新则跳过，副本版本更高时不回退，未一键安装时不自动安装；失败只记日志，保留设置页「一键配置」/ `/install` 手动兜底。

### 修复

- **私聊流式自动建议不打断流式 / 不丢字**：有建议的 append 流在发送最后一帧正文后先等待平台/客户端刷新（最多 0.5 秒）再发送空正文 `state=20` + `suggest_prompt`——紧随最后一帧立即发 `state=20` 会丢掉最后一段正文；`state=20` 被拒时退回原版 `state=10` 关闭。插件在建议回合的所有 `stream` 事件上标记 `append: true`，并补发无增量分段的非 final 事件，避免丢段。
- **`bridge.log` 日志时间改用本地时区**：插件日志从 `toISOString()` 的 UTC（`Z`）改为带本地偏移的 ISO 时间（如 `2026-12-21T03:00:40.123+08:00`），与 bot/QQ 的本地时间一致。

### 测试

- 新增 `bot/test_c2c_suggest.py` / `plugin/test/auto-suggest.test.mjs`：覆盖开关持久化、`qq_suggest` 校验/拒绝、事件 `suggest`、append 多帧/msg_seq 递增、最后一帧等待、无建议原版 replace 流式与 state=20 回退。
- 新增 `plugin/test/auto-upgrade.test.mjs`：旧版副本触发升级（含 pip/launch）、同版本旧代码触发升级、最新版不重复执行、更高版本不回退、未安装不动、手动 `start()` 仍可重装，以及启动心跳接线守卫。
- 新增 `plugin/test/log-time.test.mjs`：本地时区偏移格式与 UTC 转换。
- CI（`.github/workflows/publish-plugin.yml`）纳入以上新增插件测试。

## [0.7.4] - 2026-12-21

### 新增

- **设置页右上角显示当前加载的插件版本**：顶部 tab 行右侧显示 `插件 vX.Y.Z`，悬停提示“当前 DSH 进程加载的插件版本”。版本由宿主 `/settings` 的 `read` / `write` 响应回传 `pluginVersion`，刷新页面即可确认 DSH 当前加载的是哪一版，不再需要靠日志猜。
- `plugin/README.md` 补充说明：设置页右上角可查看已加载的插件版本。

### 测试

- `plugin/test/settings-ui.test.mjs` 增加守卫：设置页渲染版本徽标、客户端接收 `result.version`、宿主 `/settings` 回传 `version: pluginVersion`。

## [0.7.3] - 2026-12-20

### 修复

- **群聊插话判断标记容错**：模型偶尔把 `[[join:2]]` 写成 `[[join:2)]]` / `[[join:2)]` / 全角括号 / 少一个方括号，旧正则匹配失败导致标记原样发到 QQ 或 judge 分数丢失。
  - bot 的 `JOIN_MARK_RE` 与插件 Plan B 判断器统一放宽：接受可选括号（`)` / `）`、可重复）、全角冒号、`[[join 2]]`、单/双右方括号；`clean_marks()` 同步清理，解析失败时行首残缺 `[[join...` 兜底隐藏并记 warning。
  - 判断提示词去掉 `[[join: 0~3]]` 占位符，改为 `[[join:0]]`、`[[join:1]]`、`[[join:2]]`、`[[join:3]]` 四个可照抄示例，并明确“结尾两个 ]、不要加括号”。
- 本地一键安装副本需在设置页重新点一次「一键配置」才会带上 0.7.3 代码（版本文档同 0.7.2 规则）。

### 测试

- 新增 `bot/test_join_mark.py` / `plugin/test/join-mark.test.mjs`：标准/多右括号/中文标点/缺括号/越界分数/正常文本不误删。
- 更新 `bot/test_group_alias.py` 的提示词断言为新的完整示例格式。

## [0.7.2] - 2026-12-20

### 修复

- **面板「关闭（不拉起）」后 `/api/state`、`/health` 一起 500**：根因是 `supervise()` 的 `status()` 在 `kill_child()` 把 `state["child"]` 置为 `None` 后仍访问 `child.pid`（`AttributeError: 'NoneType' object has no attribute 'pid'`），面板的停止动作和 8 秒状态轮询都走这条路径。现在把 pid 解析抽成 `_shown_child_pid()`：`child is None` / 未运行时直接返回 0，不再解引用；bot 停止后不会被重新拉起，面板保持存活。

### 新增

- **聊天历史图片发送者归属与按出现顺序编号**：所有拼装聊天历史/消息文本的位置统一为 `[HH:MM] 发送者: [图片1]`、`[图片2]` 的格式。
  - 同一条消息内多张图片：`[HH:MM] 发送者:[图片1] [图片2]`（图片-only 多图使用紧贴冒号，单图仍用 `: [图片1]`）。
  - 编号严格按图片实际出现/送达顺序，跨行连续；多发送者防抖/排队合并时逐条保留发送者，不再把整批图片算到最后一个人名下。
  - 引用别人的图片（或跨作者图片）保留真实归属：`[图片2（主人发）]`，不会算成当前发送者。
  - 图片发送失败、类型不支持、被 4 张上限截断时不占编号；编号与模型真正收到的 image parts 一一对应。
  - 插件历史/`qq_history` 在写入时存无编号占位，渲染时按出现顺序连续编号；长文本 200 字预览截断也不会切掉尾部图片编号。
  - bot 新增 `historyLines` 协议字段，把合并消息/群聊转录的逐行归属交给插件逐行记账；Plan B 提示词本体不再污染历史。

### 改进

- **移除跨消息图片缓存复用**：`recent_images` 不再把上一条消息的图片塞给下一条消息（那会把前一位发送者的图算到后一位名下）。`image_cache_s` 配置键保留兼容，但当前不再生效；配置页标注「已停用」。

- **DSH 生命周期绑定**：插件加载后约 1.5s 接管 bot 进程。
  - DSH 启动：每个 DSH 会话首次接管时用 `--start` 重拉 supervisor（强制 `desired_running=true` 并清掉 `stop.flag`）；之后只按面板运行/停止状态管理，面板不可达或 supervisor 残留时先回收再 `--start`。这样 DSH 启动一定会把 supervisor 和 bot 拉起来，不再受上一次「关闭（不拉起）」或旧面板 500 的影响。
  - DSH 关闭/插件卸载：先写 `bot/config.json` 的 `desired_running=false` 与 `state/stop.flag`；supervisor 主循环检测到 `stop.flag` 会自己 kill child 并退出（即使 DSH 进程权限不足以直接 kill supervisor 也能停干净），同时尽最大努力结束本插件启动或接管的 pid。只清理自己接管过的进程，不碰未接管的 pid（测试里配置的假 pid 不会被误杀）。
  - 修正 `bot/.bridge-version` 仍为 0.7.0 导致的版本误判，避免按版本号每分钟循环重启。

### 测试

- 新增 `bot/test_supervisor_stop.py`：覆盖 stop 后 `child=None`、未运行、venv 存根、运行中真实 child 的 pid 解析。
- 新增 `bot/test_image_history.py`：跨行 1/2 编号、同条多图紧贴冒号、文字+图、限 4、pool transcript、chatter 纯图片、judge 提示词、chatter 被点名、防抖/排队合并逐条归属、单条透传。
- 新增 `plugin/test/image-history.test.mjs`：单条图片与 image parts 一一对应、历史跨消息连续编号、非法图不占号、引用图 owner、合并 historyLines、contextOnly、长文本尾部编号、Plan B 提示词不入历史。
- 新增 `bot/test_lifecycle.py` / `plugin/test/lifecycle.test.mjs`：`--start` 强制 desired_running、清 stop.flag，`stop.flag` 停机标记写入，生命周期接管判定。

### 文档

- `docs/CONFIG.md` / `README.md` / `bot/runtime_config.py` / `plugin/lib/client.js`：说明 `image_cache_s` 已停用、仅保留兼容。
- `AGENT.md` / `docs/WORKFLOW.md` / `docs/DESIGN.md` / `plugin/README.md`：更新为本机标准一键安装 + DSH 生命周期绑定，移除“独立构建不自动同步”等过期说明。

### 发布

- 0.7.2 为按用户明确指示发布的补丁版本，包含面板 stop 崩溃修复、聊天历史图片归属/编号、DSH 生命周期绑定与文档同步。

## [0.7.1] - 2026-12-19

### 修复

- **Windows venv 启动后立刻「停止」并刷屏 `[bot] already running as pid=xxxx; exiting`**：一键安装用 venv 的 `Scripts\python(w).exe` 是启动器存根，它会再起一个真正的解释器（两个 pid 不同）。supervisor 用 `subprocess.Popen([sys.executable, ...])` 拿到的是存根 pid，写进 `state/child.pid`；真正跑 `--run` 的 child 启动时读到存根还活着（且存的不是自己的 pid）→ 误判已有实例 → 退出。supervisor 见 code 0 每 2 秒重拉，循环往复，机器人从未真正运行。
  - supervisor `spawn()` 新增 `_launcher_child_pid()`（仅 Windows 且 `pyvenv.cfg` 存在时探测）：经 `Win32_Process` 取存根唯一的子进程 pid 作为真实 child pid，写入 `child.pid`、`state["child_pid"]` 与状态输出；探不到时宁可不写存根 pid，由 child 通过端口互斥后自写。
  - child 单实例闸门改为 `_is_foreign_instance()`：`child.pid` 指向自己或自己的父进程（存根）不算「已有实例」，不再早退；**别的活着的进程照旧挡住**，39063 端口互斥兜底不变。
  - `kill_child()` 先杀真实解释器再兜底 `taskkill` Popen 存根；`status()` / 面板 `pid` 优先用 child 自报的真实 pid，不对外暴露存根 pid。

### 测试

- `bot/test_singleton.py` 增补：venv 存根识别（`pyvenv.cfg`）、真实建一个 `--without-pip` venv 验证 Popen pid≠解释器 pid、`_launcher_child_pid` 取到真正解释器 pid、child 视角 `child.pid=父存根` 不算实例；对照组：别的活进程仍被判为已有实例。
- `bot/test_quote.py` 夹具补上 `_pending_questions`（此前缺字段导致整份测试在 `_handle_c2c` 处 AttributeError）。

## [0.7.0] - 2026-12-19

### 新增

- **模型路由面板可配，按群聊 / 私聊分开**：设置页新增「模型路由」分区，群聊（`group:*`）与私聊（`c2c:*`）各自可选 provider → model → 推理强度。
  - 选项来自宿主 `modelController.catalog()`（插件经 `ctx.inject(['modelController'])` 进程内直调，新增 `/settings` 的 `action: catalog`），不用手敲 id；目录不可用或为空时自动退回三个手填输入框。
  - 面板值存插件自己的 `<dataDir>/settings.json`（`modelGroup` / `modelC2c`），不写机器人配置；未指定（provider 为空）时跟随 profile 的 `modelProvider` / `model` / `reasoningEffort`。
  - 改完立即生效：插件事先记下每个 Session 上次钉的选择，设置变化后该通道的会话在下一条消息重新 `selectModel` 一次；另一通道不受影响。清空回到 profile 也会重新钉回 profile 的选择。
  - 只选了 provider 还没选 model 时不发 `selectModel`（继续沿用 profile），避免把半截路由钉进会话。
  - `/settings` 读写仍要求 `x-qqbridge-settings: 1` 头；`action=read/write` 回执额外带只读的 `modelProfile`（profile 兜底值），供面板显示「跟随 profile：…」。

### 测试

- 新增 `plugin/test/model-routing.test.mjs`：profile 继承、首次钉、未变不重钉、按通道覆盖与重新钉、只影响该通道、清空回落 profile、半截选择不钉、目录代理、settings.json 只存显式值、非法 patch 忽略。
- `plugin/test/settings-ui.test.mjs` 增补：`modelGroup` / `modelC2c` 必须有 `FALLBACK`、两个控件与分区存在且位于「审批与提问」之前、面板请求 `action: catalog`。

### 文档

- `README.md` / `docs/CONFIG.md` / `plugin/README.md` / `plugin/docs/settings-ui-rules.md` / `AGENT.md`：说明按通道模型路由、配置位置与生效时机。

## [0.6.24] - 2026-12-18

### 修复

- **重启/升级链路四个缺陷一起修**（详见 `AGENT.md` 与本节）：
  1. 判活：Windows 的 `process.kill(pid, 0)` 对"已退出但句柄未回收"的僵尸进程会抛 `EPERM`，旧代码把 EPERM 当成"一定活着" → 旧 supervisor 早已退出还永远 `skip spawn`。现在 Node 侧统一用 `plugin/lib/proc.js: isProcessAlive()`（EPERM 时再用 `tasklist` 确认）；Python 侧 `_alive()` 改 `OpenProcess` + `GetExitCodeProcess == 259`。
  2. `restartBot()` 找错目录：只读 `config.dataDir/bot/state/*.pid`，独立构建的机器（profile 里 `botDir` 指向仓库、没有 `install.json`）永远读不到 → 每分钟 `recycling` 空转。现在按 `install.json` → `config.botDir` → `dataDir/bot` 顺序解析，并叠加面板 `/health` 自报的 pid。
  3. 幽灵实例：`_kill_tree()` 改返回 bool，杀不掉就**保留 pid 文件**（以前 `taskkill` 失败也 `unlink`，把唯一线索删了）；`_stray_bot_processes()` 现在认识相对命令行的 `-u main.py --run`，并按单实例端口 39063 的属主兜底。
  4. `_claim_singleton()` 与 supervisor 启动对旧 pid 的等待从 0 改为**轮询最多约 10 秒 / 8 秒**：重启守护进程时新进程不会再被正在退出的旧进程挡在门外。

### 新增

- **设置页「重启」拆成两个按钮**：`重启机器人`（`/api/manage restart`，只换 child；凭据、机器人代码改动生效）与 `重启守护进程`（`restart_supervisor`，新 supervisor 拉起后旧进程 `os._exit`；面板与 `code_version` 随之更新）。后者有确认弹窗。
- **版本不符时的自动回收只对一键安装过的机器生效**：没有 `install.json` 的独立构建机器只记一行 `waiting for a manual restart`，不再每分钟回收（按用户决定：本机不接受自动同步）。

### 测试

- `bot/test_singleton.py` 增补：判活（不存在 pid/自身）、`_port_owner`、`_kill_tree` 返回值、`_claim_singleton` 等待参数。
- 新增 `bot/test_restart_supervisor.py`：面板放行 `restart_supervisor` 并转交 `control.perform`、老 `restart` 保持可用、未知 action 仍 400、按钮文案/action 成对存在。
- 新增 `plugin/test/proc.test.mjs`：EPERM/ESRCH/pid<=0 的判活分支、独立构建不自动回收。

### 文档

- `AGENT.md` §3 补充两个重启按钮与判活规则；§3.1 更新为「版本不符只记日志，不再自动回收」。
- `README.md` / `docs/CONFIG.md`：重启按钮语义、新增配置键需点「重启守护进程」。
## [0.6.23] - 2026-12-14

### 新增

- **`qq_send_file` 工具**：DSH（模型）可以直接调用它把本地图片/文件发到 QQ，返回值里带平台回执。老写法 `[[send_file: 绝对路径]]` 保留，仍可用。
  - 入参：`path`（必填，绝对路径）+ `convKey`（可选，`group:…`/`c2c:…`；不传就按 `exec.agent.session.id` 反查到当前会话）。
  - 返回：`{ ok, file, file_type, convKey, message_id }`；失败时 `{ ok:false, error, code, status, trace_id }`（SDK 的 `APIError` 字段原样带回，不再只剩一句 `str(error)`）。
  - 路径白名单沿用 `_allowed_file()`（目录越界、目录本身、`.env`/`config.json` 一律拒）。

### 改动

| 文件 | 逻辑 |
|---|---|
| `bot/main.py` | `_send_file_report()`：上传并返回结构化回执（成功带 `message_id`，失败带 `code/status/trace_id`）；`_send_file()` 变薄，只返回 bool（老标记路径不变）。`_tool_send_file()`：工具执行体（convKey 校验 → `_allowed_file` → 先封口流 → 上传）。`_admin_loop` 认得 `action=send_file`，**丢后台任务**跑（不占队列，不卡禁言/踢人），`running` 超时放宽到 300s。 |
| `bot/panel.py` | `/api/admin` 的 action 白名单加 `send_file`；等待上限改成读 `send_file_timeout_s`（默认 60s，之前这个配置键没人用），其余动作仍是 15s。 |
| `plugin/lib/index.js` | 注册 `qq_send_file`（在 `adminTools` 里，走现成的 `adminCall` → 39062）；提示词改成优先用工具。 |
| `bot/test_send_file_tool.py`（新） | 成功回执 / 群与私聊分流 / 平台拒绝带 code/status/trace_id / 目录白名单 / 非法参数 / 老路径回归。 |
| `plugin/test/send-file-tool.test.mjs`（新） | 工具已注册、参数要求 path、会话反查、显式 convKey 覆盖、失败回执透传、无会话上下文时明确报错。 |
| `docs/CONFIG.md` | 补 `qq_send_file` 的说明。 |

### 已知行为

- 发文件前会先把该会话进行中的流**封口**（平台同一会话只允许一个开放流），之后模型继续输出的文字会开一个新气泡。
## [0.6.22] - 2026-12-14

### 修复

- **supervisor 死了、child 还活着时永远不重启**：`botAlreadyRunning()` 先看 `supervisor.pid` 再看 `child.pid`，只要 child 活着就 `return pid` 放弃 spawn。实测现场就是「面板已经没了（supervisor 被强杀），孤儿 child 还在连 AppID」，于是新 supervisor 永远拉不起来。改为：supervisor 活着才算在跑；只剩 child 时判定为孤儿，先 `kill` 再拉起。
## [0.6.21] - 2026-12-14

### 修复（补强）

- 0.6.20 的孤儿兜底依赖 pid 文件，但**跨权限级**的旧实例连 pid 文件都看不到它。补一条按命令行扫描：supervisor 启动时把「本目录 `main.py --run`」的其它进程全部 `_kill_tree`（`_stray_bot_processes()`），彻底清掉幽灵实例。
- 这也是实测现场的收尾手段：`15268`（22:01 起，进程权限比当前 DSH 高）一直连 AppID，杀不掉就会让每条群消息被回两遍。
## [0.6.20] - 2026-12-14

### 修复

- **同一条消息被回两遍（真的起了两个机器人进程）**：`botAlreadyRunning()`/`_alive()` 判定实例存活时，一旦遇到 **EPERM**（进程在、但当前权限发不了信号——跨权限级启动的旧实例）就当成「已经死了」，于是又 spawn 了一个 supervisor。实测现场：`supervisor 13488 + child 15268`（22:01 起）还活着时，22:18 又起了 `32440 + 44696`，两个 child 各连一次 AppID。
- **修法（三层）**：
  1. 插件 `botAlreadyRunning()`：`process.kill(pid,0)` 抛 `EPERM` 时**当作在跑**，不再重复拉起；`restartBot()` 遇到 EPERM 只记日志（交给孤儿护栏收尾）。
  2. 机器人子进程 / supervisor 各占一个**回环端口互斥**（`39063` / `39064`，`SO_EXCLUSIVEADDRUSE`）：抢不到直接退出。pid 文件因权限看不准时，这条也能兜住。
  3. 子进程加**孤儿 watchdog**：每 15s 检查 `state/child.pid` 是否还是自己，不是就退出；新 supervisor 启动时先 `_kill_tree` 掉登记在案的旧 child。

### 测试

- 新增 `bot/test_singleton.py`：端口互斥（第二个实例抢不到）、端口常量、pid 工具存在。
## [0.6.19] - 2026-12-14

### 修复

- **「仅接收@指令」保存不成功、且开关跟着「仅接收@消息」跳**：面板跑在**守护进程（supervisor）**里，而守护进程是旧代码起的——它的 `DEFAULTS` 里没有 `group_at_cmd_only`。于是 `POST /api/config` 把它算进 `unknown` 直接丢掉（`panel.py:176-180`），面板读回来的 `config` 也没有这个键 → 前端落到 `FALLBACK`（当时写的是「跟随 `group_at_only`」），表现就是「保存不成功 + 跟着另一个开关」。
- **修法一（不再丢）**：`RuntimeConfig.force_update()` 把「本进程还不认识」的键照样写进 `config.json`，`panel.py` 对 `unknown` 键改用它并回 `pending`；面板提示改为「部分未生效…需要重启机器人进程」。等新代码接管后值就已经在文件里，不会白点一次。
- **修法二（面板读回真值）**：`RuntimeConfig.reload()` 对 `group_at_cmd_only is None` 做迁移归一化，面板显示的开关 == 实际生效值，不会再出现「看着关着其实开着」。

### 运维提示

- 新增设置键需要**守护进程**也重启（只重启子进程不够）。本机已按 `ensureFresh` 的版本标记路径完成回收：`supervisor 13488 → 32440`，`/api/state` 现在能读到 `group_at_cmd_only`。

### 测试

- `bot/test_at_filters.py` 增加：未知键（旧进程）也能落盘、不动已有配置；迁移后面板值 == 生效值。
## [0.6.18] - 2026-12-14

### 新增

- **群聊过滤拆成两个独立开关**：
  - `group_at_only`「**仅接收@消息**」：只管**普通发言**——不开 @ 也不点名的一律丢弃；@ 的消息照常。指令不受它影响。
  - `group_at_cmd_only`「**仅接收@指令**」：只管**指令**——没有 @ 就发出的 `/指令` 不再识别；@ 指令照常。普通发言不受它影响。
  两者独立持久化、独立判断，四种组合都成立。判断函数收敛为 `bot/main.py:group_filter_decision()`，群聊分发只按它的四种返回值（command / addressed / chatter / drop）走，别再散在 if 里。

### 兼容 / 迁移

- 老配置只写了 `group_at_only` 时，新键按它迁移（`effective_cmd_only()` + `RuntimeConfig.reload()` 归一化），**行为与旧版一致，不会静默放行未 @ 的指令**；面板读回的值也等于真实生效值。

### 设置页

- `plugin/lib/client.js`：`group_at_only` 文案改为「仅接收@消息」，新增「仅接收@指令」开关（同一分区、可独立切换），并给旧机器人进程加了 `FALLBACK` 兜底。`settings-ui.test.mjs` 增加 3 条守卫。

### 测试

- 新增 `bot/test_at_filters.py`：4 种开关组合 × @消息 / 普通消息 / @指令 / 未@指令 / 仅点名 全矩阵（20 条）+ 5 条迁移断言。
## [0.6.17] - 2026-12-14

### 修复

- **`[[join: N]]` 标记被原样发到 QQ**：这个标记是「要不要接话」的打分（0~3，见 `bot/main.py:107`）。耐久回复那条路会先 `JOIN_MARK_RE.sub()` 再发送（`main.py:3003-3006`），但**流式那条路没有**：`_stream_post()` 只去掉了 `[[send_file]]`/`[[sticker]]`，于是模型第一行写的 `[[join: 3]]` 被当成正文流进了气泡；回合结束时耐久回复又被「已经流式送出」抑制（`main.py:2999-3002`），那句清洗过的正文永远不会补发——所以标记就那么留在聊天里。
- **修法**：新增 `clean_marks()`（去掉 `[[join:N]]` / `[NO_REPLY]` / `[[send_file:…]]` / `[[sticker:…]]`，并先把**末尾没写完的标记**如 `[[join:` 藏起来）。`_stream_post()`、流式降级/回落、resume 重放、以及流式的「空文本」判定全部改用它。整条回复只有标记（判定不说话）时不再弹气泡。

### 测试

- `bot/test_streaming.py` 新增：流式与耐久都不出现 `[[join:N]]`、去标记后正文照常送达、半个标记（`[[jo`）也不漏、只有标记时不发气泡。
## [0.6.16] - 2026-12-14

### 修复

- **原来的会话真的没了时会卡死，不会自愈**：0.6.15 改成「搬家失败保留原会话」后，如果那个会话在 DSH 里被删掉/归档，绑定还在 `state.json` 里，机器人会一直往一个不存在的会话投递 → 你只会看到「哎呀，本鱼似乎出了一点问题」，永远恢复不了。
- **修法（两层）**：① 投递前先看绑定会话是否还在（`sessionPersistence.stat/list`，cold 会话也算；读存储失败不判死）——不在就解绑并新建一个；② 兜底：投递报 `unknown session / not found` 这类错误时，解绑 → 新建 → **把这条消息重投一次**（只重试一次）。

### 测试

- 新增 `plugin/test/autogroup-recover.test.mjs`：会话已消失 → 新建且落在分组目录；存储在但投递被拒 → 换新会话重投一次；会话健康 → 复用、不新建。
## [0.6.15] - 2026-12-14

### 修复

- **「时不时自己冒出一个新会话」**：`plugin/state/bridge.log` 里每一段 `listening on …:39061`（宿主机重启）之后，第一条 QQ 消息几乎必然紧跟一条 `auto-group move failed (…): HTTP 401; recreating in …` + `session created: …`。原因：自动分组只在内存的 `workspaceEnsured` 里记账，宿主机一重启就清空；于是下一个消息又去试「保留上下文搬家」，而 0.3.0-rc.1 上这条回环路由恒 401 → 兜底逻辑**把这个会话丢掉、在分组目录里重建一个新的**（上下文全丢）。每次重启、每个会话都可能触发一次。
- **修法（自动路径）**：搬家失败**不再重建会话**——原会话原样保留，只记一条 `auto-group move skipped (…): …; keeping <id> (context preserved)`，并标记本轮不再重试。另外新增前置判断：若该会话已挂在目标分组工作区（`workspaceRegistry` 里查到），只补一次 attach，连搬家都不尝试。
- **修法（`/分组`）**：对已经在目标目录的会话同样只补 attach 并回报「已在该分组」，不再无谓地重建；真正需要换目录且搬家不可用时，仍按原逻辑新建会话，并在消息里明确写「新建会话（上下文不继承）」。

### 测试

- 新增 `plugin/test/autogroup-keep.test.mjs`：已在分组目录 → 复用原会话、不新建；搬家 401 → 保留原会话、不新建；`/rebind` 已在分组 → 回报 `already` 且不新建。

### 说明

- 会话一旦被旧逻辑重建过，旧那份上下文不会自动回来（可以在 DSH 里从归档里找回）。本条只保证**今后不再自动丢**。
## [0.6.14] - 2026-12-14

> 本版针对 **DSH 0.3.0-rc.1** 的适配性检查（检查结论见文末「兼容性核对」）。

### 修复

- **升级 DSH 0.3.0-rc.1 后，自动分组又把会话丢回「未分组」**：`create({cwd})` 只设工作目录、不写 workspace 成员关系，所以建完还要再 attach 一次；而 attach 走的是回环 HTTP 的 `/api/dsh-edit-file-workspace/move`。0.3.0-rc.1 起 `WebRoute.auth` 缺省为 `required`，宿主 authorize 链路**没有回环例外**，该请求一律 401 —— attach 静默失败，侧栏就永远显示「未分组」。证据：`plugin/state/bridge.log` 当天 3 条 `auto-group move failed … HTTP 401` / `auto-group attach failed … HTTP 401`；对 57457 直连 `GET /api/dsh-edit-file-workspace/describe` 也是 401。
- **修法**：新增 `attachWorkspace(sessionId, path)`，直接进程内用 `ctx.get('workspaceRegistry')` 的 `resolveByPath / create / attachSession`（顺带 `detachSession` 摘掉旧 workspace），完全不碰 HTTP 鉴权。自动分组的两处 attach（新会话、`/分组` 重建兜底）都改走它。失败的仍只记日志，不阻塞消息。

### 测试

- `plugin/test/autogroup.test.mjs`：改为 stub `workspaceRegistry`，新增断言「新会话走进程内 attach」「attach 不再走需要鉴权的回环路由」，并保留「开关关不掉任何 attach」。

### 文档

- 新增 `AGENT.md`（接手手册：项目地图、硬约束、关键机制、测试命令、踩过的坑）与 `docs/WORKFLOW.md`（九步流程、发布分级、产物核对、定时任务迁移）。

### 兼容性核对（DSH 0.3.0-rc.1）

- 成立：`session/event` 四事件与字段、`approval/request`（allowed-once / rejected / cancelled 仍在词表）、`agent/assistant-stream`（`agent` 由宿主注入，frame/chunk 形状未变）、`sessionController.create/selectModel/prompt` 参数、客户端 `__ModuleLoader__.load` 与 `dsh.client.inject` 两个包名、`webServer.port/register`、`workspaceRegistry.*`。
- 未采纳建议：**不要**再给 `session/event` / `agent/assistant-stream` 补 `{ global: true }` —— 0.6.10 就是因此让 DSH 直接不加载插件，已回滚（0.6.11）。
- 已知降级：`/分组` 的「保留上下文搬家」仍走那条 401 路由，失败后才回落到「在目标目录重建会话」（丢上下文）。要恢复上下文保留，需要把整段搬家（`sessionPersistence` + `indexHeader` + attach/detach）也搬进进程内，另行安排。
## [0.6.13] - 2026-12-14

### 修复

- **禁言被执行 26 次（群管理请求重复执行）**：`state/admin/*.json` 队列没有幂等保护。`panel.py` 每次提交都用请求 id **无条件重写** `status: pending`，`_admin_loop` 读到 pending 就执行——同一 id 被重复提交（面板重试 / 模型连发）时，一条已 `done` 的请求会被改回 pending 再执行一遍；进程在 `running` 中途崩溃时也会留下可重扫的状态。表现为群里刷出大量「被管理员禁言 59 分钟」，仪表盘禁言计数 26。
- **修法**：① 面板写队列前先判 `exists()`，已存在就不再重写（同一 id 天然幂等）；② 机器人执行前先把条目原子地标成 `running` 并记 `_claimed_at`，写不进去就跳过本轮；③ `running` 超过 120 秒才回收为失败，杜绝卡死与无限重试。

### 测试

- 新增 `bot/test_admin_idempotent.py`：已存在请求不被改回 pending、`running` 超 120s 可回收、刚领取的不回收。

## [0.6.12] - 2026-12-12

### 修复

- **`/截图` 会把自己弹出的 pwsh 控制台拍进去**：`_capture_run()` 调 `powershell.exe` 跑 `window-capture.ps1` 时没传 `creationflags`，Windows 上每次都会弹一个控制台窗口（标题 `c:\windows\system32\windowspowershell…`），全屏/前台截图就把它截进画面。现补 `creationflags=_NO_WINDOW`（`CREATE_NO_WINDOW`），与 bot 其它子进程调用一致。`/窗口` 列表里那个 pwsh 条目也随之消失。

### 测试

- 新增 `bot/test_capture_nowindow.py`：断言截图子进程带 `CREATE_NO_WINDOW` 且仍能解析 `CAPTURED <path>`。

## [0.6.11] - 2026-12-12

> **本版是 0.6.10 的回滚修正版。0.6.10 已标记为失败版本，请勿使用。**

### 回滚

- **撤回 0.6.10 的 `global: true` 改动**：该版给 `session/event` 与 `agent/assistant-stream` 补 `{ global: true }` 后，DSH 重启**不再加载本插件**——39061 未监听、`plugin_manager` 插件列表里没有 `qq-bridge` 条目，机器人面板（39062）仍在跑但桥彻底断开。回退后重启即恢复监听。
- **根因判定**：该写法照搬自 `@tencent-connect/dsh-qqbot` 的源码注释，但**未在本机 DSH 版本上做端到端加载验证**就发版；实际该 DSH 版本不接受此注册形态，导致插件被剔除。这是验证不足导致的发版事故，不是契约事实。
- **现状**：`plugin/lib/index.js` 已恢复到 0.6.9 内容（保留 `user-questions/request` 与 `approval/request` 原有的 `global`+`prepend`，那两处一直正常）。

### 后续要求

- 若将来 `session/event` / `agent/assistant-stream` 确实收不到事件，**先确认已安装 DSH 版本**，再单独验证该注册形态能否加载（加载失败会很安静：只有端口不监听），确认可用后再合入。
- 发版前必须做一次真机加载验证（看到 `listening on http://127.0.0.1:39061`），不能只凭单测与源码对照。
## [0.6.10] - 2026-12-12 · ⚠️ 失败版本（已撤回）

> **此版本会导致 DSH 无法加载本插件（39061 不监听），请勿使用。请升级到 0.6.11。**
> npm 上该版本内容保持不变以留存记录；`latest` 已指向 0.6.11。

### 修复（DSH 契约兼容）

- **`session/event` 与 `agent/assistant-stream` 缺少 `{ global: true }`**：DSH 的 `session/event` 按会话作用域派发，`agent/assistant-stream` 按 agent 作用域派发，根作用域监听器**不带 `global` 会被过滤**。对照官方同类实现 `@tencent-connect/dsh-qqbot`（`lib/gateway/bootstrap.js:122-136`，注释明确写「根作用域监听不带 global 收不到」「同 approval/request」）确认，本插件此前两处注册均未带该选项，属潜在丢事件风险（尤其桌面恢复出来的会话、主动回合的 `user/message`）。两处已补 `{ global: true }`；`approval/request` 原本已带 `global+prepend`，未变。

### 测试

- 全套 21 个套件复跑全绿（bot 14 + check_await、plugin 7）。

## [0.6.9] - 2026-12-11

### 安全

按只读审计报告修复主链路安全缺口（设计项不动：回环免 token、CORS、首条私聊认领主人、fap 预发布框架）。

- **H-02 面板请求 ID 路径穿越**：`state/questions/{id}.json`、`state/admin/{id}.json` 的 id 现做 `[A-Za-z0-9_-]+` 全匹配校验，非法即 400，无法再用 `../` 覆盖 `config.json`。
- **H-03 打开文件夹可执行任意文件**：`/api/open-folder` 仅接受目录（`is_dir()`），Windows 改走 `explorer.exe` 打开目录，不再对 `.bat/.py` 等关联文件调用 `os.startfile`。
- **H-01 令牌泄露与面板路由漏鉴权**：`bridge_token` 加入 `SECRET_KEYS`，`/api/state` 快照中已脱敏；`/api/stickers` 补上 `authorised()` 校验。
- **H-08 敏感文件可被外发**：`_allowed_file()` 在根目录校验前先拒绝 `.env`、`.env.*`、`config.json`、`state.json`、`*.pid`。
- **H-07 群友可改共享会话**：`/分组`、`/pr` 增加主人门槛（原先在 owner 校验之前执行）。
- **M-01/M-04 审批点击者校验与提问误拦**：clicker 为空不再放行；「选择」提问分支前移到主人校验之前，群成员可正常点选项。

### 修复

- **H-11 默认配置下 NameError 自锁**：`bot/main.py` 补 `import random`（自动表情用到 `random.random()`），避免第二次触发时异常中断队列排空。
- **H-05 审批 ID 无效时改批最新项**：显式 ID 不在待审批列表时回复「该审批已失效或不存在。」，不再回退到最新一条，杜绝误批。
- **H-10 方案 B 判断会话永远超时**：judge 的文本收集分支移到 `store.convOf()` 早退之前，未绑定 store 的判断会话也能在 `turn/end` 结算。
- **H-12 流式跨会话串流**：未映射 agent 不再 `pop()` 猜测最新流，改用既有约定 `agent.id == session.id` 的权威映射，其余直接跳过。
- **H-13 `/switch` 双重绑定**：`store.switchTo()` 写入新映射前清除目标 Session 原有的反向映射。
- **H-14 游标先落盘后处理导致丢事件**：改为整批处理完再推进游标；插件序号重置时不再丢弃响应内事件。
- **M-10 群 @ 入口无去重**：补消息 ID 去重，网关重投不再重复执行。
- **M-18/M-09 错误处理**：桥接 200 非法 JSON 与非 `ClientError` 超时统一包装为 `BridgeError`；`/api/state` 等内部错误不再静默。
- **M-21 已取消审批仍发卡片**：入口检查 `signal.aborted`，取消直接 `cancelled` 且不推卡片；超时按 `approvalDefault` 决策。
- **M-23 `tools/kill-bot.ps1` 双重缺陷**：循环变量改名（原 `$pid` 是只读自动变量，赋值静默失败），并改为按本仓库 `bot/main.py` 精确匹配，不再误杀无关进程。
- **L-01 去抖配置不生效**：`_flush()` 改读运行时 `debounce_ms`/`debounce_max_ms`。
- **L-02 失败被记已处理**：`selectModel`/`persona` 失败不再加入已处理集合，下条消息重试。
- **L-03 仪表盘死代码**：删除未调用的 `bucketPlan`/`buildSeries`。
- **M-19 端口硬编码**：客户端从 `/api/state` 读取 `panel_port`/`bridge_url` 校准端点，保留默认值。
- **M-20 乐观态不回滚/轮询一次错误永久停**：设置保存失败回滚；安装轮询在错误后继续。
- **L-05 `run-bot.bat`**：修正 `pythonw.exe` 探测（原查 bot 目录恒 false），conda 路径不再硬编码。
- **L-07 一键安装可能装旧代码**：`resolveSourceDir()` 优先主源码 `bot/`，回退发布副本。
- **M-08 图片先全量读入再限长**：改为流式累计，超限即中止。
- **流式被媒体打断**：发文件/表情/审批前先闭合本会话开放流（`_seal_stream_before_send`），避免平台「同一用户仅一个开放流」把帧卡在旧内容。

### 仓库

- `git rm --cached` 移除 `fap/legacy/bot/state.json`（含真实 openid）与 `dsh-qqbot-main.zip`；`.gitignore` 补 `fap/**/state.json`、`*.zip`。

### 测试

- 新增 `bot/test_audit_main.py`、`bot/test_audit_panel.py`、`plugin/test/audit-plugin.test.mjs`，并在 CI 挂载 `test/refresh.test.mjs`、`test/autogroup.test.mjs`。
- 全套 21 个套件（bot 14 + plugin 7）全绿。


## [0.6.8] - 2026-12-10

### 修复

- **自动分组路径对、侧栏仍显示「未分组」**：DSH 侧栏的分组依据是 `workspace.json` 里 workspace 的 `sessionIds`，不是会话 cwd。`/分组` 有效是因为 `dsh-edit-file-workspace` 的 move 最后会 `attachSession()` 把会话挂进 workspace；而自动分组只 `create({cwd})` 设了目录、从未 attach。现在新建与已存在会话都复用同一套 move：新建后立即 attach，旧会话首条消息时搬家并 attach（每会话一次），`rebind` 的新建兜底同样 attach。cwd 与 workspace 成员关系一致，侧栏才会显示为已分组。

## [0.6.7] - 2026-12-09

### 修复

- **自动分组不生效/目录被换**：面板写的是 bot 的 `auto_group`/`auto_group_root`（snake），但插件入站读 camel `autoGroup`/`autoGroupRoot`、`/分组` 的 rebind 只发 convKey——两条路径都拿不到面板设置，退回插件自身 config，导致开关开却不分组、或落到默认 auto-group 目录。现统一：rebind 携带 `auto_group`/`auto_group_root`；插件三处创建/重绑同时接受 snake+camel；自动与手动共用 `workspaceFor`。
- **目录语义对齐目标**：开关开+已填根目录→会话创建即在该根目录下按会话建子目录；开关开+未填根目录→落默认目录；开关关→不分组（默认目录）。不再事后迁移打补丁。

### 测试

- 新增 `plugin/test/autogroup.test.mjs`：开+已填目录→根下子目录、开+未填→默认、关→默认；已挂 CI。

## [0.6.6] - 2026-12-09

### 修复

- **自动重抄/重启不生效的残留坑**：`ensureFresh` 只比磁盘 marker，若历史上某次刷新只重启了 child（0.6.3 前的 bug），marker 已等于新版本而 supervisor 进程仍跑旧代码，此后自动刷新永不触发，只能手动重启。现 panel 在**启动时冻结** `code_version` 并经 `/health` 上报；`ensureBot` 即使 marker 相等，只要进程自报版本≠插件版本就回收 supervisor，自愈无需手动。

### 测试

- 新增 `plugin/test/refresh.test.mjs`（ensureFresh 版本不一致→重抄+改 marker、相等→不刷新、未安装→不刷新），已挂 CI。
- 新增 `bot/test_code_version.py`（CODE_VERSION 启动时冻结、进程不随磁盘 marker 变化）。

## [0.6.5] - 2026-12-09

### 修复

- **仪表盘曲线断点/单点/连线错误**：服务端原来只返回「有活动的分钟桶」，无活动时段缺失 → 没有 0 线、图上只剩一个点（1h/1天看起来没图）、相邻两点跨越大段空白被直线连起来。现 `_range_stats()` 从 start 到 now **逐桶补 0** 返回密集序列（并保证 `c2c_msgs/group_msgs/judge_calls/judge_spoke/streams` 字段存在），时间轴与桶对齐、缺口显式为 0。

### 测试

- `test_dashboard_range.py` 增补：七个范围都返回密集零填充序列（点数=窗口/步长+1，基字段齐全）。

## [0.6.4] - 2026-12-09

### 修复

- **「今天」改为「1天」=滚动 24h**：原来从零點算起，现改为 1 天前到现在（`1d`，步长 60s），`today` 作为别名映射到 `1d`；客户端按钮/图表标题同步为「1天」。
- **选中唯一群后开口率消失**：分群 `judge_groups` 原来用 `group:<openid>` 作键，而下拉/`group_names` 用裸 openid，查不到 → 0。现 panel 把群键归一为裸 openid，与下拉一致，选群即有数据。

### 测试

- `test_dashboard_range.py` 增补：分群键为裸 openid、1天滚动 24h 排除 2 天前、today→1d 别名。

## [0.6.3] - 2026-12-09

### 修复

- **虚拟机升级后只有「今天/一周」有数据（旧 panel 残留）**：根因是代码刷新时 `restartBot()` 只要面板可达就走 `/api/manage restart`，它只重启 **child**，而 `panel.py` 跑在 **supervisor** 里不重启 → 永远加载旧 panel（旧版只处理 today/7d）。现 `restartBot()` 一律结束 supervisor+child，下一轮 `ensureBot` 用新代码重新拉起，仪表盘各范围随之生效。

## [0.6.2] - 2026-12-09

### 修复

- **「今天」数据漏算/重复**：已完成分钟同时存在于逐天归档和 metrics.json 的 live series，聚合时被重复计入；且 idle 时 live series 不刷新导致最近分钟漏算。现 `_range_stats()` 合并 live 时跳过已归档分钟（去重），pull 循环定期 `_write_metrics()` 刷新 live，今天/各范围=归档+未落盘且不重不漏。
- **开口率仍为 0**：全部群开口率原来只读单独的分群归档（滞后/为空）。现改为直接用全局归档的 `judge_calls/judge_spoke`（与仪表盘其余口径一致），分群路径仍用分群归档；即使分群归档为空，全部群开口率也随全局判断数真实显示。

### 测试

- `test_dashboard_range.py` 增补：归档+live 同分钟不重复、全部群开口率=图表 judge_calls 之和（分群归档为空时仍非 0）、今天包含归档+live。

## [0.6.1] - 2026-12-08

### 修复

- **开口率始终为 0**：分群判断的逐分钟归档原来只在「有判断 bump」时才落盘，安静时段当前分钟永不刷新，仪表盘求和恒 0。现把 `_archive_complete_minutes`/`_archive_judge` 放进 pull 循环定期执行，归档随时间推进，开口率分子分母恢复真实。
- **部分时间段无数据**：把范围聚合抽成可测试的 `_range_stats()`，统一「归档分钟 + 未落盘 live」按步长聚合，并兼容旧 range key（hour/60/60m→1h、1w/week→7d），避免新旧面板/客户端键不一致导致空数据；「全部」严格受 `metrics_keep_days` 边界。
- **群下拉改用与仪表盘一致的令牌化下拉控件**：替换原生 `<select>` 为按钮+悬浮菜单，使用 `--dsw-alias-*` 设计令牌，与时间段 tab 同一视觉语言。

### 测试

- 新增 `bot/test_dashboard_range.py`（14 项）：七个范围均有数据、1h/3h 分群分子分母正确、群间隔离、旧键别名、全部受保留期约束。

## [0.6.0] - 2026-12-07

### 新增

- **仪表盘时间段扩充**：1小时 / 3小时 / 12小时 / 今天 / 3天 / 1周 / 全部。"全部"受 `metrics_keep_days` 数据保留上限约束；长区间在服务端按步长聚合（≤~720 点），不再截断。
- **判断/开口随所选时间范围统计**：原来 KPI/开口率用全局累计，现在按所选范围从逐分钟归档求和，名实相符。
- **分群查看判断**：新增群下拉（全部群/各群）。bot 侧新增 `state/metrics/judge/<day>.jsonl` 按群按分钟归档（独立子目录，随保留期清理），panel 在所选范围内按群求和；选中某群时 KPI/开口率只算该群。
- **仪表盘其余指标保持全局**累计口径不变。

### 测试

- 新增 `bot/test_judge_series.py`：按群按分钟归档落盘、群间独立、不写 metrics.json。

## [0.5.5] - 2026-12-07

### 修复

- **提示词「今天你在这个群：判断 N 次…」口径错误**：原来读的是全局累计 `_metrics`（所有群、跨重启累加），却标成「今天/这个群」。现新增独立的 `state/judge_daily.json` 按群按天计数，`_judge_stats_line(conv_key)` 只读它，文案与数字一致；零点自动归零、同日重启保留。
- **仪表盘不受影响**：判断/开口等仪表盘计数仍走 `metrics.json` 全局口径（`panel.py` 读它），新计数不写 `metrics.json`。注意仪表盘本身是全局（所有群）口径，并非单群。

### 测试

- 新增 `bot/test_judge_daily.py`（7 项）：本群今日 4/1=25%、他群独立、不写 metrics.json、judge_daily 落盘、同日重启保留、跨天归零。

## [0.5.4] - 2026-12-07

### 改进

- **桥接失败不再把内部报错甩给用户**：`bot/main.py` 入站失败时原来发 `DSH 桥接不可用：POST /inbound -> 400 …RemoteError: Unknown agent preset…`，现在改成人设口吻的软提示「哎呀，本鱼似乎出了一点问题。」；完整错误仍写 `log.error("inbound failed: …")`，排查不受影响。

## [0.5.3] - 2026-12-07

### 修复

- **`/截图 <序号>` 必现失败（"没有第 N 个窗口"）**：根因是列表与截图共用了一个错误的成功契约。`window-capture.ps1 -List` 只输出 `pid<TAB>标题`、**从不打印 `CAPTURED`**，而 `_run_capture()` 只在解析到 `CAPTURED ` 行时才返回 `ok=True`（`bot/main.py`），于是 `_window_title_by_index()` 里的 `if not ok: return None` 恒成立 → 任何数字序号都被判"不存在"。关键词/全屏/前台走独立分支不受影响（与实测一致）。该缺陷自 2026-11-21 的 `78661c2` 引入，**与 0.5.2 的流式改动无关**。
- **修法**：拆出 `_capture_run()`（返回原始完整 stdout，不截断）与 `_list_windows()`（按 `pid<TAB>标题` 解析、不走 `CAPTURED` 契约）；`/窗口` 与 `_window_title_by_index()` 改用它；`_run_capture()` 保留截图的 `CAPTURED` 契约。顺带修掉列表被 `[:300]` 静默截断的潜伏坑（窗口多/标题长时列表会缺行）。

### 测试

- 新增 `bot/test_capture_index.py`（9 项）：列表返回全部完整标题、序号 2 解析到完整标题、越界(0/12/-1)返回 None、超长列表(>300 字符)不截断、`capture_shot("2")` 以完整标题走 `-Title`。

## [0.5.2] - 2026-12-07

### 修复

- **流式消息卡在中途段落上不推进（要等整个任务跑完才继续）**：根因是「封口」只绑定在 `turn/end`。插件里唯一发 `final: true` 的地方是 `turn/end` 分支（`plugin/lib/index.js`），`agent/assistant-stream` 只发 `final: false` 增量；机器人侧 `_handle_stream()` 也只在 `final` 为真时才调 `_close_stream()`（`input_state: 10`）。于是一段正文说完后，气泡保持「生成中」直到该回合结束——而回合里往往还有几分钟的工具执行，看起来就是卡死。
- **改为按段落边界封口**：每条 `assistant/message`（= 一段完整正文）立刻发 `final: true` 单独成一条，后续正文另起一个气泡；`turn/end` 只兜底封掉尚未封口的残余增量，不再把整回合文本重发一遍（否则同一段话会重复出现）。
- **去重记账改按基准回合 id**：分段事件 id 形如 `<turnId>#<n>`，机器人按 `#` 前的基准 id 记入 `_streamed_turns`，因此 `turn/end` 的耐久回复会被正确判定为「已流式送出」而不再重发——不重复、也不漏发。

### 测试

- `bot/test_streaming.py` 新增 6 项断言：中途段落立即封口单独成一条、封口后状态释放（不卡「生成中」）、后续段落另起一条、段落之间内容不串、最终答复不重复发、同一段重复 `final` 不重发。

## [0.5.1] - 2026-12-07

### 修复

- **多题提问只解析了第一题（第二题被静默跳过）**：`user-questions/request` 一次可能带多道题（`ask_user_question` 的 `questions` 是数组），旧实现只取 `questions[0]` 且只回一条 `answers`，其余题目被宿主当作未答复跳过。现在**一题一问按序投递**：每题各自 pending + 卡片，逐题作答，全部答完按题序返回 `{ answers: [...] }`（按 `id` 对题）。任一题超时/中止/投递失败仍整体失败，与旧单题语义一致。
- **自由问答（无选项）不再投递失败**：选项为空的题目过去会被机器人面板 400 拒收；现在作为纯文字提示卡投递（`需要你回答`，无按钮），用户直接回复文本即作为 `custom` 答案。

### 测试

- `plugin/test/takeover.test.mjs` 新增多题用例：先只投递第一题 → 答完才投第二题 → 两题答案按 `id` 一起返回（含一题选项、一题 custom）。

## [0.5.0] - 2026-12-07

### 新增

- **接管所有会话的审批（开关 `takeoverAllSessions`，默认 false）**：关着就是原来的逻辑——只有映射到 QQ 的会话才走机器人，其它会话 `next()` 交回 GUI；开着时未映射会话（GUI 会话、子代理）的审批也投到**主人私聊**，条目上带来源标签 `gui:<session 前 8 位>`，超时沿用 `approvalTimeoutMs` 并按拒绝处理。没有主人私聊（还没 `/绑定`）时记一行 `takeover skipped: no owner c2c bound yet` 并回落 GUI，绝不吞掉审批。
- **提问不再单开一个开关**：面板上只有「接管所有会话的审批与提问」一个开关，开着时审批与提问都投到主人私聊（原「提问也走 QQ」开关撤掉，避免两个开关语义重叠）；`questionChannel` 降级成内部默认值，接管关闭时仍按它决定 QQ 会话的提问是否走 QQ。
- **面板新增「审批与提问」分区**（过滤与目录之后、表情包之前）：接管开关、审批/提问超时（毫秒）。
- **提问支持「其他」自定义答案**：待答的提问还在时，在私聊里直接发一条文本就作为自定义答案（`custom` 填消息内容、`selected` 留空），不再走普通对话；点按钮仍走选项。
- **审批/提问卡片的来源显示会话标题**：用官方 `ctx.sessionTitle.get(session)` 取标题，取不到回落 `gui:<短 id>`；投递只认 `c2c:`/`group:`，标题或 gui 标签一律回落到主人私聊（标题不再被当成会话地址）。
- **这三个开关走插件自己的设置通道**：它们不属于机器人配置（写进 `bot/config.json` 只会得到 `unknown`，所以第一版"开关打不开"）。现在宿主插件新增 `POST /settings`（带 `x-qqbridge-settings: 1` 头免 token，端口仅回环），值落在 `<插件数据目录>/settings.json`，启动时叠加到插件配置；面板这三个控件直接读写它，改完即时生效、不需要点保存。
  > 新增宿主侧路由，**升级后必须重启一次 DSH** 才会出现。
- **未映射会话的提问也要投得出去**：`gui:xxx` 这类标签没有真实 QQ 会话，原来会被机器人拒收（"cannot answer unknown conversation"）。现在插件把 `target`（主人私聊）一并传给机器人面板，`/api/question` 透传到文件队列，`_question_loop` 用 `target` 投递、`convKey` 只作展示标签。`plugin/test/settings-ui.test.mjs` 把分区顺序与 FALLBACK 覆盖率一起纳入 CI 守卫。

### 测试

- 新增 `plugin/test/takeover.test.mjs`：未映射会话的审批在开关开启时投到 `c2c:owner`、`convKey` 为 `gui:<id>`、期间不调用 `next()`、回答后 `allowed-once` 回到 agent；已登记进 CI。

## [0.4.10] - 2026-12-06

### 修复

- **同一张表情连发（群里 6 连「对的对的」）**：选图有三处叠加缺陷——① `rank()` 先按情绪筛池再打分，「赞同」只剩 2 张；② `pick()` 又用 `score > 0` 过滤，命中单字「对」就只剩 1 张；③ 去重时池子空了就把原池还回来，等于没去重。现在改为**全量打分**（情绪命中作为 +3 加权项，不硬筛），top_n 后按分数加权随机；去重兜底升级为**全局回退**（候选排空就从整份清单排除最近用过的）。
- **无情绪时只在前 6 张打转**：不再按清单顺序取前 N，全程按分数排序；实测无情绪时覆盖 ≥8 张。
- **去重记忆重启即清空**：最近用过的表情落盘 `state/sticker_recent.json`（每会话最多 20 个名字）。
- **默认值太吵**：`sticker_probability` 1.0 → **0.35**、`sticker_min_gap` 1 → **2**。

### 测试

- `bot/test_stickers.py` 重写：情绪排序第一、最近一张 30 次抽样不重复、全部 recent 仍出图、recent 排除有效、无情绪覆盖 ≥8 张、空池、清单 17 条。

## [0.4.9] - 2026-12-06

### 修复

- **机器人活着就永远刷不到新代码**：0.4.4 的版本比对写在 `/health` 之后，面板一健康就提前 `return`，于是“旧代码在跑”这种最坑的状态永远修不掉（表现就是旧 bug 全在：同一条消息回 3 条、表情老是同一张、面板只有 5 条）。现在**先比版本、再谈存活**：版本不一致就重抄 + 重启，健康检查只负责“没在跑就拉起来”。
- **表情连续发同一张**：`_maybe_decorate()` 增加硬约束——挑中的正是上一张时换一张；换不出来（该情绪只有这一张）就这轮索性不发，日志记 `sticker skipped … only candidate was just used`。

## [0.4.8] - 2026-12-06

### 修复

- **面板条目不再标 `only_admin`**：群里还有别的成员用同一套插件，被标成管理员项会让他们的机器人看不见本该看见的命令。现在 17 条一律 `only_admin: false`（c2c 与群聊各一个面板、都全挂）；权限仍由执行处的 owner gate 兜底——非主人发 `/会话`、`/截图` 这类命令会收到「该指令只能由主人使用」，不会因为看不见而在面板上消失。
- `bot/test_panels.py` 的断言随之改成「任何条目都不得是管理员项」。

## [0.4.7] - 2026-12-06

### 修复

- **面板同步失败的真正原因：字段超长**（不是条数）。查官方 `/v2/panels` 文档（PUT/POST）：`items` 最多 **20** 个；`name` 最多 **14 字符**；`desc` 最多 **30 字符**；`remark` 最多 **255 字符**。我们原来的 `切到指定 DSH 会话（/切会话 <session-id>）` 超过 30 字符 → 平台整个请求拒绝，面板停在旧版本。
- 现在 `build_panels_doc()` 里统一按官方上限截断（`_clip`），`name` 改用**首个别名**（如 `/帮助`，点击后正是要填进输入框的指令），`desc` 最长 20 字符；`切会话` 的描述缩到「切到指定会话（带 session id）」。
- 新增 `bot/test_panels.py`：断言 items ≤20、name ≤14、desc ≤30、remark ≤255，主人专属命令带 `only_admin`，且 17 条命令全在面板里（c2c 与群聊各一个面板）。

## [0.4.6] - 2026-12-06

### 修复

- **面板上限搞错了：是单面板 20 条，不是 5 条**。0.4.5 按错误的 5 条去分页，把 17 条命令拆成了 4 个面板；现在改回 `PANEL_LIMIT = 20`，**c2c 与群聊各一个面板、直接挂全部 17 条**（其中 12 条带 `only_admin: true`）。代码注释也一并改正，避免又按错的数字分页。

## [0.4.5] - 2026-12-06

### 修复

- **指令面板只挂 5 条（语义错误）**：原来是 `build_panels_doc(limit=5)` 直接截断，17 条命令里只有前 5 条进面板，群里更只剩 5 条「非主人」命令，看起来像指令丢了。现在**全部命令都挂**：按平台上限（单面板 5 条）拆成多页，c2c 与群聊各 4 页（5+5+5+2）；每页带序号备注 `DSH 指令面板（1/4）`。
- **管理员指令**：主人专属命令（`状态 / 会话 / 新会话 / 花费 / 截图 / 窗口 / 消息池 / 链接 / 切会话 / 切回 / 分组`）在面板条目上带 `only_admin: true`，SDK 会把它写进 `/v2/panels` 的 `only_admin` 字段——非主人看不到也点不动；即使被直接发送，owner gate 仍会回「该指令只能由主人使用」。

## [0.4.4] - 2026-12-06

### 修复

- **表情包分区放到保存按钮上方**（原来排在保存条之后、运行日志之前，滚到最底部才看得到）。现在顺序是 … 过滤与目录 → 表情包 → 保存设置 → 运行日志。
- **表情设置读不回来（开关关闭、数字空白）**：根因是面板的值来自**运行中的机器人进程**的 `/api/config`，而那个进程还是旧代码——`/api/state` 里 61 个键、一个 `sticker_*` 都没有。两处修：① 面板对这些键加 `FALLBACK` 兜底（旧进程也不会显示空白）；② 插件升级、代码重抄之后**自动重启机器人**（先 POST `/api/manage restart`，面板不可达就按 pid 结束 supervisor 让下一轮重建），新键才会真正生效。
- 新增 `plugin/docs/settings-ui-rules.md`：把“新键要读得回、开关要贴着输入框、表情包要贴着保存按钮、改完要在真面板看一眼”写成硬清单，并注明发版前必须走的四步验证。

## [0.4.3] - 2026-12-06

### 修复

- **又把人设区块拆开了**：0.4.2 把 `quote_probe` 追加进 `SWITCHES`，而所有开关都在人设输入框之前渲染，于是「启用人设」被人设之外的开关隔开。这次从结构上解决：`persona_enabled` 从 `SWITCHES` 里移除，改成**人设分区自己的一行开关**，紧挨两个输入框。以后往 `SWITCHES` 里加任何东西都不会再碰到人设区块。

## [0.4.2] - 2026-12-06

### 修复

- **表情开关放错位置**：0.4.1 把「自动配表情」塞进 `SWITCHES`，渲染出来夹在「启用人设」和人设输入框之间，打断人设区块。现在改成独立分区「表情包（正文发完再补一张；本地按情绪挑图）」，里面是开关 + 概率 + 间隔 + 防重复窗口 + 会话黑名单；面板顺序变成 … 过滤与目录 → 表情包 → 运行日志。
- **一批配置键此前在面板上根本看不到**：补出 `judge_target_ratio`（闲聊目标开口占比）、`admin_owner_window_s`（管理指令主人免确认窗口）、`debounce_max_ms`（连发合并上限）、`image_cache_s`（图片缓存）、`stream_min_chars`（流式最少字数）、`stream_max_chunks`（流式最多帧数），并把 `quote_probe` 做成开关（调试用）。

### 说明

- 审计口径：`bot/runtime_config.py` 里共 **66** 个键，面板现在可改 **58** 个。剩下 8 个是有意不暴露或不适合手改的：`persona_group` / `persona_c2c` / `group_mode` / `quiet_hours` / `quiet_enabled`（都有专门控件，只是不走通用表格）、`panel_host` / `panel_port` / `desired_running`（面板自身与进程状态，改了会把自己锁死）。

## [0.4.1] - 2026-12-06

### 修复

- **设置页缺少表情开关（0.4.0 只加了 config 键）**：现在补上 UI——开关「自动配表情」，数值「配表情概率（0~1，步进 0.05）/ 隔几条回复配一张 / 防重复窗口（张）」，文本「不配表情的会话（convKey 或末尾片段，逗号分隔）」。数值输入统一支持 `step`（概率用 0.05 而不是 1）。
- `auto_group_root` 的占位说明同步为「留空=插件数据目录下的 auto-group」。

## [0.4.0] - 2026-12-06

### 新增

- **表情包语义选图（借鉴 astrbot_plugin_nekowhale_stickers）**：新增 `bot/stickers.py` 与 `bot/assets/stickers/stickers.json`。每张表情带 `emotion / tags / use / meme`；选图流程照参照插件：先用口语别名给情绪打分（最长命中优先、用户那句权重 1.3 高于机器人回复的 1.0），在该情绪内按标签贴合度排序（名称 6 分、标签 2 分、单字标签 1 分、画面描述 3 分、用法 2 分），取 top6 短名单后排除最近用过的再随机挑一张。全程本地打分，零 token、不联网。
- **发送礼仪**：正文先发完，再单独补一条表情；这一轮已经发过图/文件就不补；支持最小间隔（`sticker_min_gap`）、概率（`sticker_probability`）、防重复窗口（`sticker_recent`）、会话黑名单（`sticker_blacklist`），开关是 `sticker_auto`。
- **表情随包发布**：素材与清单放进 `bot/assets/stickers/`（npm 包只带 `bot/`），机器人启动时优先用随包目录，开发仓库里回落到 `assets/stickers`。
- **提示词瘦身**：不再把几十个文件名塞进提示词（原来是 60 个名的长列表），只说明「表情会按语境自动补一张，确需指定写 `[[sticker: 名字]]`」。

### 测试

- 新增 `bot/test_stickers.py`：情绪命中、防重复、单条目情绪回落、无情绪兜底、空池、清单加载。

## [0.3.15] - 2026-12-06

### 修复

- **面板「群资料」卡片永远显示「还没取到群资料」**：卡片读 `state/groups.json`，而这份缓存只有 `_group_name()`（命名/`/群资料` 命令）才会写；普通群消息从不触发，所以群里有消息也一直是空的。现在群消息（全量模式与 @ 两条路径）都会调 `_warm_group_profile()`，冷缓存时 `asyncio.create_task` 后台拉一次群资料写进缓存，不阻塞消息处理。

## [0.3.14] - 2026-12-06

### 修复

- **群聊怎么都不回（根因）**：`bot/main.py` 的群消息入口用 `self.config.group_full_mode`，它来自 `.env` 的 `GROUP_FULL_MODE`（默认 `false`），而设置面板的「群消息全量模式 / 群响应」写的是 `config.json → RuntimeConfig`；`run_bot()` 只回填了 appid/appsecret/bridge_url/bridge_token，于是面板开关**完全不生效**，普通群消息在入口处被静默 return（不打日志、不计入统计、不进桥接）。现在把 `group_full_mode` 与 `group_enabled` 也一并回填。
- **`auto_group_root` 写死盘符导致会话目录建不出来**：默认值从 `D:\dsh-qqbot-temp` 改为空，插件回落顺序改为「配置的根 → `<数据目录>/auto-group` → cwd」，并在换根时记一行日志。
- **升级后跑的仍是旧机器人代码**：`<数据目录>/bot` 是安装时的副本，只有点一次「安装」才会重抄。现在安装器写 `.bridge-version` 标记，插件每次自动拉起前比对版本，不一致就静默重抄（跳过 state/.env/凭据），日志记 `bot code refreshed: A → B`。
- 面板 `/health` 探测超时 1.5s → 4s，减少误判导致的重复拉起。

## [0.3.13] - 2026-12-05

### 修复

- **一条消息被回多条（实测 6 条）**：多份机器人进程同时连同一个 AppID，各自把同一条消息答了一遍。两侧都加了单实例闸门：① `bot/main.py` 的 `--run` 启动时读 `state/child.pid`，那个 pid 还活着就直接退出（此前只有 supervisor 有闸门，child 可以被两个 supervisor / 遗留孤儿各拉一份）；② 插件 `spawnSupervisor` 先看 `<botDir>/state/{supervisor,child}.pid`，还活着就记 `bot already running (pid N); skip spawn` 直接复用，不再凭空再造一个。

## [0.3.12] - 2026-12-05

### 修复

- **Windows 上机器人本体仍弹控制台窗口（关窗即断）**：`child_process.spawn` 的 `creationflags` 选项并不存在（0.3.10/0.3.11 那两处等于没生效），而 `detached: true` 时 libuv 会忽略 `CREATE_NO_WINDOW`。现在改为用 **`pythonw.exe`**（GUI 子系统，物理上没有控制台可弹）拉起 supervisor，并把它的 stdout/stderr 指向 `<数据目录>/supervisor.log` 的文件句柄——句柄有效，`print` 不会因 `sys.stdout` 为 `None` 崩，父进程退出也不会留下断掉的管道。
- **人设不生效**：插件只在「本条消息新建了会话」时注入人设，而 `/新会话`、`/分组` 是通过 `rebind` 先建会话、下一条消息复用，`freshSession` 已是 false → 人设永远不发。现在改为按 Session 记录「是否已注入人设」，凡是该 Session 的第一条消息都会带上，无论会话是谁建的。
- `bot/main.py` 增加 `_ensure_std_streams()`：用 `pythonw` 或重定向启动时 `sys.stdout/stderr` 为 None 时指向 `state/stdout.log`，避免 `print` 抛错。

## [0.3.11] - 2026-12-05

### 修复

- **0.3.10 之后仍会弹窗**：这次是机器人自己拉的 `tasklist` / `taskkill`（`bot/main.py` 的 `_alive` / `_kill_tree`）没带 `CREATE_NO_WINDOW`。机器人本身无窗运行，它再开一个无标志的控制台进程时，Windows 会给它**新建一个控制台**（Win11 上就是弹出的 Windows Terminal 窗口，标题是机器人目录），关掉它等于把面板/守护链路打断。现在两处调用都带 `creationflags=_NO_WINDOW`，并把原 supervisor 里的局部变量统一到模块级常量。

## [0.3.10] - 2026-12-05

### 修复

- **Windows 上弹出黑色控制台窗口，关掉它机器人就断**：`spawn(..., { detached: true, windowsHide: true })` 在 Windows 上仍会给子进程一个新控制台（`windowsHide` 压不住 detached 的新建控制台），那个窗口就是机器人 supervisor；关闭窗口等于发 CTRL_CLOSE，进程跟着退出。现在三处 spawn（`ensureBot` 两处 + 安装器 `runCommand`）都补上 `creationflags: CREATE_NO_WINDOW (0x08000000)`（仅 win32），机器人照旧后台常驻但完全没有窗口。

## [0.3.9] - 2026-12-05

### 修复

- **npm 安装的机器上插件启不来（`Cannot find package 'dsh-qq-bridge'`）**：仓库里的条目名是裸名（本机 link 安装用），而 npm 装出来的是 scoped 包名，两者对不上 → DSH 报 `1 entry did not activate qq-bridge` / `ERR_MODULE_NOT_FOUND`，侧栏也没有面板。现在**发布时自动把条目名与 client 注册 id 一起改成 scoped 名**（`scripts/scope-publish.mjs`，CI 里跑，并带 grep 断言），仓库内仍保持裸名给本机 link 用。README 同步说明：npm 安装走官方名即可，无需别名。

## [0.3.8] - 2026-12-05

### 修复

- **全新机器上装完插件进不去一键安装（鸡生蛋死循环）**：设置页首屏会 `GET /api/state`，面板（39062）还不存在时直接渲染成「机器人的设置服务没有运行 + 重试」，而「下载 / 配置机器人」卡片只写在在线分支里——新机器永远看不到那个按钮。现在**离线分支同样渲染一键安装**（APPID / APPSECRET 两个输入 + 安装按钮 + 步骤/日志/错误），并改掉误导性的「用 bot\run-bot.bat 启动一次」文案。安装请求走宿主插件 39061 的 `/install`，本来就不依赖机器人面板。

## [0.3.7] - 2026-12-05

### 变更

- **命名定案：profile 条目名恒为裸名 `dsh-qq-bridge`**。npm 包名仍是 scoped 的 `@mcviseron/dsh-qq-bridge`，从 npm 安装时用别名提供裸名：`npm i dsh-qq-bridge@npm:@mcviseron/dsh-qq-bridge@<版本>`。README 安装段同步改写，写清「名字解析不到时配置会静默落空」。

## [0.3.6] - 2026-11-27

### 修复

- **包名统一为 npm 上的 scoped 名**（@mcviseron/dsh-qq-bridge）：DSH 按 roster 条目的 name 去 profile 的 node_modules 里 import，名字解析不到时不会报错，而是让 profile 里 id: qq-bridge 的配置**静默落空**，插件退化成默认配置（statePath / cwd / token 全丢 → 会话按默认目录重建、审批不回 QQ）。现在 bundle patch 与浏览器半身的注册 id 都用 scoped 名；本地 link 也挂在 scoped 名下（"@mcviseron/dsh-qq-bridge": "link:<path>"）。规则只有一条：条目名 = 包名。
- 撤销 0.3.3 / 0.3.4 里「把 patch 名改成 scoped、又改回裸名」的来回，并删除 scripts/scope-client-id.mjs（发布时只改 npm 包名，不再改源码里的名字）。

## [0.3.5] - 2026-11-27

### 修复

- **装了插件后宿主进程直接崩溃**：`ensureBot()` 用默认的 `pythonPath`（开发机的 `C:/Users/.../\.conda/...`）去 `spawn`，`ENOENT` 是异步 `error` 事件、抛不进 `try/catch`，整个 DSH 进程被 uncaught exception 带走（systemd 于是每 5 秒重启一次）。现在 `botDir`/`pythonPath` 默认留空，启动前先 `existsSync` 校验 `main.py` 与解释器，缺失就记一行 `bot autostart skipped: …` 并跳过；`spawn` 一律挂 `error` 监听（安装器的 launch 同样）
- 默认路径全部改成与机器无关：`autoGroupRoot` 留空时用 `<数据目录>/auto-group`（原来是 `D:\\dsh-qqbot-temp`），成员索引读 `install.json` 装出来的 bot 目录

## [0.3.4] - 2026-11-27

### 修复

- 浏览器半身加载失败（`client-modules: loaded without registering "@mcviseron/dsh-qq-bridge"`）：bundle 里 `__ModuleLoader__.load({ id })` 写的是裸名，而宿主按 scoped 包名去 import，id 对不上就不注册。发布流程新增 `scripts/scope-client-id.mjs`，publish 前把 id 改成 `package.json` 的 name，并 grep 断言；本地 link 开发仍用裸名

## [0.3.3] - 2026-11-27

### 修复

- 装到别的机器上报 `Cannot find package 'dsh-qq-bridge'`：`cordis.patch.yml` 里插入的条目名写的是裸名，而 npm 上发布的包名是 scoped 的 `@mcviseron/dsh-qq-bridge`（CI 发布时会改名），两者对不上就解析不到；现在 patch 用 scoped 名，README 补了安装说明（含本地 link 的写法）

## [0.3.2] - 2026-11-27

### 修复

- 悬浮工具条样式：改用主题表面色（`color-mix(bg-base 96%)` + 描边 + 圆角 + 投影）而不是写死的深色渐变——浅色主题下原来是一块黑板；设置页去掉外层上下内边距，顶栏贴到视口顶部、底栏贴到底部，不再从内边距缝隙里透出滚动内容；卡片底色 72% → 94%，滚动内容不再透过卡片

## [0.3.1] - 2026-11-27

### 改进

- 设置页：凭据（APPID / APPSECRET）挪到最前面；顶栏（进程/在线/桥接状态 + 启动·重启·关闭·开放平台·打开分组文件夹）与底栏（保存设置·重新读取 + 未保存项数）改成悬浮，滚到任何位置都能存
- 命令改成单一来源：`COMMAND_SPECS` 一张表同时生成按钮键盘、QQ 指令面板（`bot/panels/panels.json`，启动时按表重写）和 `/帮助`，不再三处各写一份

### 修复

- 面板命令与实际命令不一致：手写的 panels.json 少了一半命令，且和键盘、/帮助 三套说法（例如 /指令 既在菜单别名里又是 DSH 指令列表）。现在统一别名、/指令 与 /commands 只表示 DSH 指令列表，/菜单 只表示按钮面板
- 面板条数：平台对面板条目有上限（实测 c2c+group 共 10 条通过、11 条报「超出数量限制」），按 COMMAND_SPECS 的优先级取前 5 条，其余仍在 /帮助 里

## [0.3.0] - 2026-11-27

自 plugin-v0.2.1 起的改动，按分类列出。

### 新增

- 设置页新增「机器人环境 · 下载 / 配置机器人」一键装环境：找系统 Python（3.10+，py 启动器优先）→ 建 venv → pip 装 aiohttp / Pillow / viseron-qqbotpy（直连 PyPI 失败自动换清华镜像）→ 复制随包的 bot/ 源码（跳过 state/logs/`.env`/config.json）→ 写 bot/config.json 的 AppID·AppSecret·分组根目录 → 拉起守护进程；面板内轮询进度与日志；插件启动时优先用 install.json 里的 venv 解释器；npm 包用 prepack 暂存 plugin/bot，requirements 改指 PyPI 的 viseron-qqbotpy>=0.4.4 (2026-11-26)
- 人设系统：设置页新增「启用人设」开关 + 群聊/私聊两个大输入框（persona_enabled / persona_group / persona_c2c）；只在**新会话的第一条消息**里把「人设：」追加到提示词末尾，会话已有历史就不再重复（开关关着的新会话跟以前一样） (2026-11-26)
- fap GUI 换成应用套壳：系统 Edge/Chrome 以 --app 模式开无地址栏窗口（独立 user-data-dir，关窗即 app.stop），界面重做为现代控制台（深色侧栏/卡片/KPI/收发柱状图/检查项/插件主从与子页/设置表单/事件流/日志）；新增 /api/settings、/api/traffic、/api/plugins/{id}、/api/issues 与 SettingSpec；修侧栏跟随内容滚动的布局问题 (2026-11-26)
- fap GUI 重做：应用式布局（深色侧栏 + 卡片概览 + 状态栏）、设置页自动生成表单（AppID/AppSecret/白名单…，密钥掩码）、插件主从视图与「命令·设置·页面」三个子页、事件过滤/暂停、日志跟随、插件页面渲染；新增 SettingSpec/SettingsRegistry 与 --gui-shot 截屏验收 (2026-11-26)
- fap：GUI 改成应用套壳（tkinter 原生窗口：概览/插件/命令/事件/插件页面/日志），新增 --gui-selftest 与 start-*.bat 双击启动；修 aiohttp 访问日志刷屏（access_log=None） (2026-11-26)
- fap：把主人从框架搬进 owner_guard 插件——框架只保留 PermissionRegistry 角色注册表，命令用 requires=owner 声明，默认拒绝 (2026-11-26)
- fap GUI：控制台做成应用形态——概览（连接状态/KPI/定时任务）、插件热重载与启停、命令表搜索、实时事件流、配置快照与日志尾部；新增 docs/gui.md 与 --no-connect (2026-11-26)
- fap：新建「框架 + 插件」工程——framework 核心（命令表 / 事件总线 / 插件契约 / 配置热加载 / 存储 / 定时器 / 可选 GUI 面板 / SDK 封装）+ 两个插件（dsh_bridge 托管现有 QQ⇄DSH 机器人、pet_game 群内养成游戏）+ 三份文档 + 21 项离线自测；旧项目原样复制到 fap/legacy (2026-11-26)
- 点名消息去掉开头那次自@（@我 = 显然在跟我说话，不必再写进正文），闲聊转录保留全部 @；判断提示新增「群友对照（短号=昵称）」，让 @群友XXXX 也能对上人 (2026-11-25, 1586dd6)
- 插话判断改为默认参与 + 打分制——提示词由 opt-in 改 opt-out（三种情况才沉默）、模型首行输出 [[join:0~3]] 并按 judge_join_threshold 决定发不发、连续沉默/整小时没开口时自动降一档；方案 B 的判断器同样改造并通过 bridge 传入阈值与当日成绩；设置页新增 5 个相关开关/数值 (2026-11-25, 4e01352)
- 新增 qq_group/qq_muted/qq_member/qq_stats 四个查询工具；面板透传全部结果字段；测试改用独立 state 目录，杜绝再污染 members.json (2026-11-24, 25699ad)
- 群资料卡（群名/简介/分类/标签/成员数）进仪表盘；启动时预热群资料缓存；禁言/解禁回执带 group_name、member_name、still_muted (2026-11-24, e549266)
- 接入群信息接口——踢人确认卡显示群名（Oriformc）而不是群号尾号；群名缓存 5 分钟并落盘 state/groups.json；仪表盘群成员卡片显示群名 (2026-11-24, fd0caae)
- 主人标签带上昵称——主人（𝒟𝒶𝒾𝓈𝓎），昵称未知时仍是「主人」；群聊与私聊两条路径都改 (2026-11-24, 01ad62d)
- 点名插话/批量判断的 sender_name 改用最后发言人昵称（未知才回落群友+短号） (2026-11-24, 9b7969a)
- 机器人侧改用昵称——群聊转录、插话判断、sender_name 都显示真实昵称（未知回落群友+短号），头像与昵称一并入库 (2026-11-24, 90fe500)
- 记录群成员昵称（author.username/群名片）与头像地址；qq_members 与仪表盘展示头像+昵称；禁言/踢人可按昵称找人 (2026-11-24, a847a07)
- 仪表盘数据保留天数做成设置项（metrics_keep_days，1-365，默认 30）；到点清理 state/metrics/*.jsonl 与旧轮转日志 (2026-11-24, baba8c7)
- 仪表盘数据落盘留档——每分钟结束后追加一行到 state/metrics/YYYY-MM-DD.jsonl（去重、跨重启保留）；面板支持 近60分钟/今天/近7天 三档并列出历史天数 (2026-11-24, 757921e)
- 面板新增“表情包”子页——上传/预览/改名/删除/复制 [[sticker: 名字]] 语法，走 assets/stickers 目录 (2026-11-24, e96a6f9)
- 扩充数据项——文件按类型、审批允许/拒绝、提问回答/超时、群图片与引用、内存占用、日志错误数、待处理队列、最近事件时间线、分群成员索引 (2026-11-24, 1af61fc)
- 仪表盘改为可视化——KPI 大数字、近 60 分钟折线/面积图、开口率与流式成功率环形图、动作分布条形图；后端按分钟聚合时序 (2026-11-24, bbcbe77)
- 插话调优（8 条/120s 批量、冷却 45s、钩子预筛省钱）+ 面板新增“数据仪表盘”子页（运行/消息/插话/流式/媒体/交互/群管理/资源） (2026-11-24, dbf7283)
- 流式改为严格状态机——index 只在成功后递增、每回合单会话、按会话加锁、回合结束强制闭合、重启后先关掉上个进程遗留的流、被拒则降级为普通消息且不吞回答 (2026-11-24, a20096c)
- 设置页新增“踢人二次审批”开关（kick_confirm，默认开）；关闭后踢人直接执行 (2026-11-23, 4eada8b)
- 群管理仅主人可用（按最近发言者判定，默认 300s 窗口）；踢人在主人私聊加二次确认卡片，确认后才执行 (2026-11-23, a730510)

### 修复

- @ 到机器人自己时显示成它的名字——之前统一回落「群友AFF7F1」，模型认不出这是叫它；现在 group_bot_state 记住自己在群里的 openid，命中就写 botname (2026-11-25, fac0e9e)
- 群聊转录不再吞掉 @ 提及——clean_content 原来把开头的 <@openid> 直接删掉，判断/转录只看到「呵呵」，看不出在跟谁说话；现在保留为 @群友TAIL 并补成真实昵称（<@id>、<@!id>、<qqbot-at-user/> 三种写法都覆盖） (2026-11-25, 2d89266)
- 「你最近说过什么」恒为空——_last_bot_say 从来没有写入方（只读不写），判断提示永远说「没看到你在群里说过话」；现在每次发送都记账，并在内存缺失时回看消息池里的出站消息兜底 (2026-11-25, 82be5fa)
- 群聊指令里去掉「别用标题/列表/表格」——与下一行「QQ 侧支持 Markdown」自相矛盾，改为只保留口语化与别复述过程 (2026-11-25, 3b88dbb)
- 群成员卡可见高度收到 172px（约 6 行），超出靠滚动——之前 240px 刚好等于全部 8 行，看起来像没有滑动条；提示阈值同步改成 >5 人 (2026-11-25, b18e0bd)
- 群成员/最近事件的滚动条改为常驻可见——overflow-y:scroll + 注入 ::-webkit-scrollbar 样式（内联样式写不了伪元素）；成员多于 7 人时补一行「共 N 人 · 上下滚动查看全部」 (2026-11-25, 1ff0247)
- 三档区间各用自己的时间窗——buildSeries 原来把窗口写死成最近 60 分钟，今天/近7天的数据全被丢在窗外，图表永远只有一小时；今天按分钟、近7天按30分钟聚合 (2026-11-25, ed03995)
- 折线图按真实时间排布（原来按数组索引等距，7 天数据被压成一条直线）并补上横轴时间刻度与纵轴数值；上万分钟点抽稀到 1000 (2026-11-25, 2acc4e7)
- 提示词里表情包列表不再截断到 12 个（新增的全被藏起来，模型只能反复发旧的）；[sticker: 名字.jpg] 这种带扩展名写法也能解析 (2026-11-24, 893e87b)
- 成员索引跨重启保留——启动时从 members.json 复水，写盘时合并所有会话（原来只写当前会话的索引，重启后第一个发言者就把历史覆盖掉） (2026-11-24, 5b380d8)
- live_uptime 取值位置错在 state_doc 载入之前（上一版改动插错行），导致永远回落到 metrics 里的旧 started_at——运行时长看起来不清零；现在先载入监督进程状态再取 uptime (2026-11-24, cc9cb00)
- 只让动作分布的标签不换行（标签列 42px→minmax(64px,auto) + nowrap），布局与列宽维持原样 (2026-11-24, fbd0dfc)
- 动作分布独占一行（grid-column 1/-1），标签不换行——之前 span 2 只拿到 336px，把两个仪表卡撑成大片空白 (2026-11-24, ccf7362)
- 最近事件列表加内部滚动容器（max-height 200 + overflow-y auto），事件多了不再把仪表盘撑长 (2026-11-24, 06b63f0)
- 私聊重复回复——入站按 message.id 去重（原来只有群聊去重）；流式 final 帧带整段文本时改为替换而非叠加，重复 final 按 turnId 丢弃 (2026-11-24, d895273)
- 运行时长改读监督进程的子进程启动时间，不再依赖 metrics.json 里被节流的 started_at；机器人启动即落盘一次，空转时也不会显示旧时长 (2026-11-24, 6b501a1)
- 群成员列表加内部滚动容器（max-height 240 + overflow-y auto）并显示人数；顺带把底部说明改成与跨重启语义一致 (2026-11-24, 202359d)
- 重启只清运行时长——逐分钟序列与计数都从 state/metrics/*.jsonl 复水，计数取 metrics.json 与归档总和的较大值；已归档分钟不再重复追加 (2026-11-24, 357ba25)
- 所有工具返回值过 jsonSafe——undefined/NaN 会让 DSH 拒收为非无损 JSON（qq_group/qq_muted/qq_stats 直接报错）；改在注册处统一净化，不再逐个工具补 (2026-11-24, a1ad4b1)
- 踢人确认按钮回调真正生效（之前分支误插到私聊处理里，点按钮走的是普通审批解析→操作失败）；确认卡与结果消息改用昵称；kick 工具在等待确认时返回 pending 而不是假成功 (2026-11-24, 3404e9f)
- 解禁失效——`int(seconds or 600)` 把 0 变成 600，del 变成了再禁 10 分钟；改为显式判 None，并在禁言/解禁后回读真实状态（still_muted） (2026-11-24, 26a4eb4)
- 补 admin_owner_window_s（群管理主人窗口，之前没登记导致禁言直接报 KeyError）；数值读取兜底未登记键，不再把内部键名抛给用户 (2026-11-24, a1c96ed)
- 补齐从未埋点的计数器——A 模式插话判断/开口/沉默、引用、提问/作答、禁言/解禁/踢人、错误；之前 judge_calls 只在方案 B 里打点，方案 A 永远显示 0 (2026-11-24, a3b28fc)
- 改名改为卡片内联输入（Electron 不支持 window.prompt，之前点了没反应）；删除改为两步点击确认，同样不依赖 confirm (2026-11-24, 658b33e)
- 计数跨重启累计（启动时从 metrics.json 恢复）；KPI 拆成本区间/累计两行；流式无数据时不再显示 100% (2026-11-24, f5d7f63)
- 只接受 32 位十六进制 openid 才写 members.json（测试桩曾把它写成 MEMBER1）；成员行不再重复显示同一个名字 (2026-11-24, 5c33fbf)
- supervisor 与 bot 分开写日志（supervisor.log / viseron_qqbotpy.log），修复同文件抢锁导致的 WinError 32 与日志永不轮转 (2026-11-24, eadb6f1)
- 流式被平台拒绝时退回普通消息，保证回答一定送达（之前会整段丢失） (2026-11-24, 7cb3893)
- 不再因 [[send_file]] 中断流式（会留下“抱歉/如果”碎片+后面再发一遍完整消息）；帧内容剥掉标记，收尾后再发文件 (2026-11-23, 5656551)
- 发文件前重新关闭流式（重构时误删）——流仍打开时插入媒体会被客户端显示为“该消息类型暂不支持查看” (2026-11-23, d64c1b0)
- 收尾内容为空时改用占位符（QQ 显示“该消息类型暂不支持查看”的成因）；纯文件回合不再补一句“没有文字输出” (2026-11-23, 6d29827)
- 恢复被误删的 _finish_stream——它缺失时任何带 [[send_file]] 的回合都会抛 AttributeError 打死 pull loop，表现为流式卡住、文件发不出；文件派发改到后台任务并加 60s 上传超时 (2026-11-23, 738c6fe)
- 目录不再被当文件上传（Errno 13 根因）；失败原因区分 不存在/是目录/不在允许目录/平台拒绝 (2026-11-23, 2c44d68)
- 文件/表情包发不出去时明确回一句原因（不存在/不允许/平台拒绝），不再静默；去掉重复提示 (2026-11-23, f886df3)
- 发送文件白名单纳入 auto_group_root——自动分区工作区在其它盘时会被 outside SEND_FILE_ROOTS 挡掉；另修面板缺 logging 导致的 /api/config 500 与 members 动作 (2026-11-23, b413aa8)
- 提问加超时兜底（ASK_ABORTED）；审批裁决任务包异常日志并持有引用，避免静默失败 (2026-11-23, 895b82d)
- 解除卡死不再依赖 ack_enabled（占位提示可关，死区释放不可关）；桥接连续 3 次拉取失败时强制解锁所有会话并排空队列 (2026-11-23, 620a3bb)

### 测试

- 补上 rt_int 桩，test_stream_strict 不再因缺少 rt 报错 (2026-11-24, 821c7f5)

### 维护

- 纳入面板新上传的表情包（smile.png 已改名/删除） (2026-11-24, e25c7ae)

### 其他

- 动作分布独占一行（grid-column 1/-1），标签不换行——之前 span 2 只拿到 336px，把两个仪表卡撑成大片空白" (2026-11-24, e31d4bb)

---

## [0.2.1] — 2026-11-22

标签：plugin-v0.2.1。首个公开版本：QQ ⇄ DSH 桥接插件（会话注入、回复捕获、C2C 流式、审批转发、设置页），以及配套的 Python 机器人（群聊插话判断、消息池、文件/图片发送、群管理）。

### 新增

- 新增 qq_unmute（op=del）与 qq_mute_state（读平台禁言状态）两个工具 (2026-11-22, 4b171e6)
- 群管理交给 agent——注册 qq_members / qq_mute / qq_kick 工具；机器人侧 admin 队列执行禁言/踢人并回传平台结果 (2026-11-21, 5745947)
- 日志区加跟随（默认贴底，手动上翻自动暂停，回底恢复），按钮显示当前跟随状态 (2026-11-21, be10c67)
- /分组 回复透出 move 的沙箱预授权结果（granted=failed 时在 QQ 里直接报原因） (2026-11-21, 0672593)
- 按官方契约重写——{global:true,prepend:true} + 返回 Promise<UserQuestionResult> + next() 兜底 + ASK_ABORTED；默认启用 (2026-11-21, 36dea2a)
- 子进程消费者上线——文件队列→QQ 提问卡片（每项一按钮、click_limit=1、visited_label=✓ 已选），自检已送达 (2026-11-21, 30ecf60)
- 提问桥接骨架——插件注册 user-questions/request，/answer 回传；机器人侧问题键盘与写队列（子进程消费待实现） (2026-11-21, addb52d)
- 设置改为 approval_inline_redraw（就地重绘），关闭时才发结论文字+卡片 (2026-11-21, a502a08)
- 按钮用 visited_label 就地变“✓ 已允许/✓ 已拒绝”（官方同款）；额外“已处理”卡片默认关闭 (2026-11-21, 2bf04d8)
- 新增 group_at_only 开关——本端只处理 @/点名/命令，其余群消息丢弃 (2026-11-21, ed27bfe)
- /pr 首行显示该会话当前权限（permissionPresets.current，取不到则 agents.get 兜底） (2026-11-21, 1c6c6a1)
- 决定后重发“已处理”卡片（按钮失效、只回 toast），新增 approval_card_after_decide 开关可切回纯文字 (2026-11-21, 674763a)
- /指令 实时列出 DSH 命令，未识别的 /xxx 透传官方 CommandRuntime.execute（agent 即 sessionId） (2026-11-20, 6fc1b77)
- /分组 优先调用 dsh-edit-file-workspace 的 /move（上下不丢），失败才回退新建会话 (2026-11-20, b1952ec)
- 群聊主动消息模式改为方案 A/B 二选一按钮，并显示所选方案的作用说明 (2026-11-20, 6fa84f3)
- 按官方文本交互文档实现群聊 @人——<qqbot-at-user id=member_openid/>，仅 markdown 消息；@全体 用 <qqbot-at-everyone />；维护 group→member_openid 索引 (2026-11-20, ddcf258)
- 静默时段行改为 开始/结束 时间选择 + 最右侧开关，并显示当前是否静默与下次切换时间 (2026-11-20, 709a0cb)
- /pr 列出并切换 DSH 权限预设（转发官方 /permission）；新增 quiet_enabled 开关 (2026-11-20, c9c5484)
- 每个 QQ 会话自动建独立工作区（默认 D:\dsh-qqbot-temp，可配/可关）+ 面板新增打开文件夹端点与按钮 (2026-11-19, 41a0d8a)
- 设置页迁到左侧导航栏（sidebar.panellist + main），日志并入；删除网页版设置页与其路由 (2026-11-19, ca13cb1)
- 发送前把 openid/短 id 渲染成 @群友XXXX；@全体 换成平台 at-everyone 令牌（平台未开放单人 @） (2026-11-19, 8fa9c87)
- 点击去重——同一 approval 重复点击回'已处理'，裁决后回一条 ✅/⛔ 结论 (2026-11-19, 748cf56)
- 默认关闭「还在处理，请稍等…」占位提示（ack_enabled=false），避免打断流式 (2026-11-19, e7af69f)
- 引用图片带出 URL 并真正下载给模型看图（文本引用不变） (2026-11-19, c8f6d4a)
- 消息池/历史消息带 [HH:MM] 时间戳；插件新增 qq_history 检索工具（按会话+关键词，最近 200 条） (2026-11-19, cfd8f5a)
- 独立判断会话先筛（REPLY/SKIP），需要回复时把消息池原文+理由交给主模型；group_mode 切换 A/B，A 保持原样 (2026-11-18, ec05111)
- 消息池窗口（默认 30 分钟/100 条）改为可配置；插话判断按窗口描述'有没有说过话' (2026-11-18, f75477f)
- 插话判断先辨说话对象——两人对话时只做旁观点评，禁止把自己当被邀请者 (2026-11-18, 2763b92)
- 仓库改为整项目（plugin + bot + docs）；补 LICENSE、安装/配置文档、requirements (2026-11-18, c3fb345)
- 引用识别开关 + 引用排查日志开关 (2026-11-18, bfbd0e1)
- 区分引用来源（机器人/主人/群友）+ 图片与文件引用标注 + 群聊历史标 ↩ (2026-11-18, 2a54836)
- 识别 QQ 引用消息（message_scene → 本地消息池解析 → 提示词带上被引用原文） (2026-11-18, 1509fac)
- dsh-qq-bridge — QQ ⇄ DSH 桥接插件（会话注入、回复捕获、C2C 流式、审批转发、设置页） (2026-11-18, 4d11d1c)

### 修复

- 包名恢复为 dsh-qq-bridge——DSH 客户端按包名匹配 __ModuleLoader__.load 的 id，改名会让侧栏入口加载失败；发布时在 CI 内改用 scoped 名 (2026-11-22, 677be4f)
- tag 前缀 plugin-v 是 8 个字符，slice(9) 会把版本切成 .2.1 导致校验永远失败 (2026-11-22, 06cfa6f)
- qq_mute 的 minutes=0 表示解禁（之前 \|\| 10 把 0 吞成 10 分钟，反而又禁了一次）；结果回传实际 op 与分钟数 (2026-11-22, 96b0608)
- 禁言按官方字段 op=add/del + mute_expire_at(RFC3339) 提交（之前用 mute_seconds 报“请求参数op无效”） (2026-11-22, 1c69057)
- 插件侧历史缓冲也过滤提示词形状文本（真正的污染源：bot 把拼好的 prompt 当 inbound text 发来，被 remember 记录） (2026-11-21, 5ca3a5d)
- /截图 <序号> 按 /窗口 列表取第 N 个窗口的完整标题（之前把序号当标题传，必然 no visible window matched） (2026-11-21, 78661c2)
- 聊天记录过滤提示词形状的文本；发言人去时间戳后再解析（之前被 [14:11] 里的冒号截成 "[14"） (2026-11-21, 440acbf)
- 会话反查改用 store.convOf（持久化 + 重启不丢），并记录路由日志 (2026-11-21, e53199c)
- 提问通道默认关闭（瀑布事件处理不当会让宿主 abort 崩溃）+ 监听体全包 try/catch 交还 next() (2026-11-21, 129936f)
- 选择按钮在审批解析之前拦截——否则会落到 decision=None 回 code=1，QQ 显示“操作失败” (2026-11-21, 020e3a3)
- 点击者与主人 openid 大小写归一比较，不匹配时记录两者短号便于定位 (2026-11-21, 3e53e40)
- at-only 只放行真 @（别名与斜杠指令都拦）；测试夹具显式关掉 at-only 与静默时段 (2026-11-21, 4557b4e)
- 审批按钮 action.type 由 2(指令) 改为 1(回调)——之前点击会把 data 当消息发到群里 (2026-11-21, cb2375c)
- 先回执交互再执行（超时会让客户端把按钮 data 当文本发出）；已处理卡片改灰色短标签 (2026-11-21, 4c01d33)
- /api/config 回报未识别的键并在页面提示，避免新增设置项静默丢弃；已重启机器人使 approval_card_after_decide 生效 (2026-11-21, 07c2876)
- 判断段改为汇总最近发言者（不再硬判两人对话）；消息池与 chatter 丢弃提示词形状的文本，避免污染上下文 (2026-11-20, 67ef79d)
- 改用官方 permissionPresets.set(session,name)，不再把 /permission 当文本发进会话；列表显示会话当前值 (2026-11-20, 30aae3d)
- 静默时段挪到「群聊节奏与发送」分区首位（原来挂在数字项末尾，像个孤立行） (2026-11-20, 4cd819c)
- Plan B 路径也遵守静默时段（此前只拦了 Plan A 的 judge）；新增 /分组 与 /rebind 路由 (2026-11-20, 7757b51)
- /pr 在该会话还没有 DSH 会话时按需创建（自动工作区开启则自带独立目录），不再直接报错 (2026-11-20, 02523ac)
- 上次补丁因脚本语法错误整体未生效——真正补上 /permission 路由与处理器 (2026-11-20, 8389d58)
- 只有插话判断允许 [NO_REPLY]；@ 与私聊出现该标记时按正文回答（修'@了不回'） (2026-11-20, 5f42359)
- auto_group / auto_group_root 迁到机器人运行时配置并随入站下发，页面改用这对键名（原键不在 DEFAULTS，保存即被丢弃） (2026-11-20, b5b324f)
- 整页改为内联样式（不再依赖注入样式表，开关/输入一定可见）；移除网页版设置按钮 (2026-11-19, fa29cbb)
- 开关渲染回退为自绘（官方原语在当前宿主渲染空白）；页面宽度 100% + 内容 720px 居中 (2026-11-19, 957c974)
- 页面改为官方布局（height:100% + overflow:auto + max-width:680 居中），开关改用官方 Switch 原语 (2026-11-19, 6f96705)
- 发图/发文件前先关闭流式消息（不再留下截断的 **），流式回合收尾后执行 [[send_file]]，文件类型不支持时回退为路径提示 (2026-11-19, e6e1d7d)
- 恢复'两人对话不许抢话'这条规则（只改这一行） (2026-11-18, 156f63c)
- 正文里叫名字也算点名；插话判断遇到点名直接作答；判断提示词加'必须回答'硬规则 (2026-11-18, 31cd242)
- 引用块用对称引号并在截断处补省略号；文档记录默认值改动需重启守护进程 (2026-11-18, de2d351)
- 优先用平台 msg_elements 的正文，池只补作者；出站序号取 ext_info.ref_idx；上下文剥掉表情提示 (2026-11-18, c9ebb54)

### 重构

- 插话提示词从下命令改为给事实，风格与长度交给模型；闲聊不再限制工具与长度 (2026-11-18, f5de2bc)

### 样式

- 开关改用官方语义色（state-business-primary / border-l3），设置内容加磨砂玻璃面板提升可读性 (2026-11-21, b6bab32)

### 测试

- 断言跟着'两人对话不许抢话'更新 (2026-11-18, 81b404e)

### 文档

- 补 @ 人规则与限制、静默时段语义、启动方式（勿用 DSH 后台任务）、新增设置项必须进 DEFAULTS (2026-11-20, fc9d311)

### CI

- 改用 OIDC Trusted Publisher 发布（不再需要 NPM_TOKEN secret），并升级 npm 以满足 OIDC 要求 (2026-11-22, ebada41)
- 新增 publish-plugin 工作流——打 plugin-v* tag 后自动 npm publish（provenance + 版本一致性校验） (2026-11-22, 9dd1d0c)

### 维护

- run-bot.bat 改为静默分离启动（pythonw 无黑框、不占终端） (2026-11-20, ba7859b)
- 删除指向已删网页的 open-panel.bat 与临时补丁脚本；文档改指 DSH 导航栏；open-folder 限制在 auto_group_root 内 (2026-11-20, 03ae42e)
- 清掉插件根的陈留副本（改由 plugin/ 承载）；忽略 share/ shots/ notes.md；纳入 tools/ (2026-11-18, f222fe8)
- 补 repository/bugs 字段（npm 溯源） (2026-11-18, bc4d35e)

### 发布

- 0.2.1（群管理 op/解禁修复、qq_unmute/qq_mute_state、日志跟随、磨砂面板；用于验证 OIDC 发布） (2026-11-22, 19da679)
- 包名改为 @mcviseron/dsh-qq-bridge（原名被他人占用），版本 0.2.0 (2026-11-22, 0bcb777)
- 0.2.0（提问通道、群管理工具、/pr、/指令、自动工作区、静默时段、审批就地重绘） (2026-11-22, 042e989)

### 回滚

- 插话提示词恢复原格式（这之后群里在聊 / 像群里的一员那样判断），规则措辞保持宽松 (2026-11-18, e05b8a7)

### 改进

- 判断提示词改成'正常群友'口径——只陈述事实，说不说交给模型 (2026-11-19, 54cf90c)

---

## 版本说明

- 0.1.x：从零搭起桥接（会话注入、回复捕获、审批、流式、设置页），未单独打 tag；
- 0.2.1：首个可在 npm 安装的版本（@mcviseron/dsh-qq-bridge），同时提供 dsh-qq-bridge 本地包名以匹配客户端 id；
- 之后每个版本：先在本文件归档「未发布」内容，再打同版本 tag。
