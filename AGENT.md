# AGENT.md — 接手本项目的入口（给 AI 与会话用）

> 新会话第一件事：读本文件 + [`docs/WORKFLOW.md`](docs/WORKFLOW.md)。不要凭记忆改代码，先读 `CHANGELOG.md` 最近三条。

## 1. 这个项目是什么

QQ ⇄ DSH 桥接。DSH 插件（`plugin/`）把 QQ 消息投给 DSH 会话，把回答流式发回 QQ；机器人本体是独立 Python 子进程（`bot/`），由插件守护拉起。

| 部分 | 路径 | 说明 |
|---|---|---|
| DSH 插件（宿主半身） | `plugin/lib/index.js` | 桥接服务（39061）、会话创建/分组、审批与提问接管、流式帧 |
| DSH 插件（客户端半身） | `plugin/lib/client.js` | 设置页与仪表盘 UI（`window.__ModuleLoader__.load`） |
| 机器人 | `bot/main.py` | QQ 侧收发、指令、流式、审批/提问卡片、群管理 |
| 面板（HTTP） | `bot/panel.py` | 39062：`/api/state`、`/api/config`、`/api/dashboard`、`/api/manage` |
| 桥客户端 | `bot/bridge.py` | 机器人 → 插件 39061 的入站/出站 |
| 配置默认值 | `bot/runtime_config.py` | 面板读写的配置键**唯一**默认值来源 |

运行时目录：`bot/state/`（日志、pid、metrics、judge 归档）、插件数据目录（`settings.json`）。

## 2. 硬约束（不可违反）

1. **不改 SDK**：`viseron-botpy` / `viseron_qqbotpy` 是外部依赖，只读。
2. **不改** `EX-ChatClone-Reloader`（点歌机器人）；**不碰 AppID `102791796`**。
3. **不动 `fap/`**（预发布框架）；**不改 DSH profile**（`~\.dsh\profiles\desktop\*`）——要改先问用户。
4. **发版纪律**见 `docs/WORKFLOW.md`：修复类自动递增补丁版并发布；新增功能升次版本，**必须**先征得用户同意。
5. 判断依据只能是工具输出（日志、测试、读到的源码），不能凭记忆或推测。
6. 控制台是 GBK，中文在终端显示乱码属正常——判断内容一律用 read 工具读文件。

## 3. 关键机制（改之前必须知道）

- **单实例**：插件靠 `<botDir>/state/{supervisor,child}.pid` 判定；windowless 启动只能用 `pythonw.exe`（`creationflags` 不是 Node spawn 选项，`detached:true` 会让 `CREATE_NO_WINDOW` 失效）。
- **Windows venv 的 python(w).exe 是启动器存根**（`Scripts\python.exe` 再起基础解释器，两者 pid 不同）。supervisor 的 `spawn()` 必须把真正解释器的 pid 写进 `child.pid`（`main.py:_launcher_child_pid`，仅当 `pyvenv.cfg` 存在时探测），child 的单实例闸门 `_is_foreign_instance` 也不把自己/父存根算成「已有实例」；否则会无限 `[bot] already running as pid=<存根>; exiting` 循环（0.7.1 修）。
- **配置来源**：面板写的是**机器人**配置（`bot/config.json` → `RuntimeConfig`）；插件自己的设置（接管审批/提问、超时、按通道模型路由 `modelGroup` / `modelC2c`）走 `plugin` 的 `POST /settings`，存在插件数据目录 `settings.json`。两者别混。
- **模型路由**：每个 QQ 会话在 inbound 时按 `group:*` / `c2c:*` 取 `settings.json` 的 `modelGroup` / `modelC2c`，没指定就跟随 profile 的 `modelProvider/model/reasoningEffort`，都没配则不钉。插件记 `sessionId → 上次钉的签名`，设置变了该通道会话在下一条消息重新 `selectModel`。模型目录经 `ctx.inject(['modelController'])` 直调 `catalog()`，不要绕回环 HTTP。
- **进程与代码版本**：`panel.py` 启动时冻结 `code_version` 并上报 `/health`；`ensureBot` 用它识破「进程活着但跑旧代码」，**仅对一键安装过的机器**（有 `install.json`）回收 supervisor。刷新代码后必须连 **supervisor** 一起重启，只重启 child 不加载新 `panel.py`。
- **设置页的两个重启按钮**：`重启机器人`（`/api/manage restart`，只换 child，凭据/机器人代码改动生效）与 `重启守护进程`（`restart_supervisor`，拉起新 supervisor 后当前进程 `os._exit`，面板与 `code_version` 随之更新）。换 `panel.py` 或新增配置键必须用后者。
- **判活**：Windows 上不能用 `process.kill(pid, 0)` 的 EPERM 断定「还活着」——僵尸进程也报 EPERM。统一走 `plugin/lib/proc.js` 的 `isProcessAlive()`（Python 侧 `main.py:_alive()` 用 `OpenProcess` + `GetExitCodeProcess == 259`）。
- **设置页布局铁律**：动 `client.js` 前先读 [`plugin/docs/settings-ui-rules.md`](plugin/docs/settings-ui-rules.md)；新键必须能读回（面板 `FALLBACK`）、开关必须贴着自己的输入框、表情包分区在保存按钮**上方**。`plugin/test/settings-ui.test.mjs` 在 CI 里守这些。
- **分组**：DSH 侧栏按 `workspace.json` 的 `sessionIds` 分组，**不是**按 cwd。只用 cwd 建会话 → 显示「未分组」；必须 attach 到 workspace（`workspaceRegistry`，进程内直调，`attachWorkspace()`）。
- **分组时的搬家**：`/分组`（以及自动分组遇到已有会话）先试「保留上下文搬家」，那条回环路由在 0.3.0-rc.1 上恒 401 → **兜底是在分组目录里新建会话**（丢上下文）再 attach。0.3.0 移除了 live 会话的安全关闭接口，所以「会话还开着时把它搬走」这条路本身没人能做到，别为此再改。
- **流式**：一段正文（`assistant/message`）说完即封口，turnId 带 `#<n>` 段号；机器人按 `#` 前的基准 turnId 去重，`turn/end` 不再整轮回放。
- **媒体/审批发送前先闭合开放流**（`_seal_stream_before_send`），否则平台的单流限制会把流式帧打断。
- **回环 HTTP ≠ 免鉴权**：DSH 0.3.0-rc1 起，`127.0.0.1:<webServer.port>` 上的插件路由要鉴权（实测 `/api/dsh-edit-file-workspace/move` → **401**）。宿主内能拿到的服务就**进程内直调**，不要绕 HTTP。

### 3.1 本机运行形态（2026-12 确认，很重要）

- **本机是「独立构建的机器人进程」，不是一键安装/下载出来的那份**。`~/.dsh/profiles/desktop/cordis.patch.yml` 里 `qq-bridge` 配的是 `botDir: D:\Program\QQ-Bot-Class\dsh-bot\bot`，且**没有 `install.json`**。
- `plugin/lib/install.js` 的 `ensureFresh()` 第一条就是 `readInstall(...) === undefined → { updated:false, reason:'not installed' }`。→ **本机永远不会自动抄代码、也不会自动重启**。
- 版本对不上时插件会每分钟打一行 `supervisor runs old code 0.6.21 != 0.6.22; recycling`，而 `restartBot()` 按 `config.dataDir/bot/state/*.pid` 找进程（本机实际在 `botDir/state/*.pid`）→ 找不到 → 空转。**这是已知现状，不是新 bug。**
- 用户决定（2026-12）：**本机不接受自动同步**。`ensureFresh` 对没有 `install.json` 的机器仍返回 `not installed`；版本不符时 `ensureBot` 只记一行 `waiting for a manual restart`，**不再每分钟回收**（0.6.24 起）。新代码生效只能靠**用户手动重启机器人 / 重启 DSH**（或设置页的「重启守护进程」）。
- 发版后不要在本地验证“新版本已生效”——本机 `/health` 的 `code_version` 会一直是启动时的旧值，这是正常的。
- 不要改 profile（硬约束 3）。判断本机是不是一键装：看有没有 `~/.dsh/profiles/desktop/.dsh/qq-bridge/install.json`；**没有就是独立进程**。

### 3.2 工作方式约定（用户 2026-12 明确要求）

1. **禁止连续发版本**：同一件事一次做完、验完再报；发现新问题先在本地改完攒成**一次**发布，不许“发一个版本 → 发现新问题 → 再发一个”。
2. **拿不准的前提先问用户**，不要猜着改。例：这台机器是一键装的还是独立构建的、要不要自动同步、某个进程能不能杀。
3. **不要把“进程在跑旧代码”当成故障去强杀进程**：本机不会自动同步，旧代码属正常。`taskkill /F`、`RunAs` 提权这类不可逆操作，必须先得到用户明确同意。
4. 改代码前先确认根因（读源码/日志），改完给出**完整**方案；不能只修一半就提交。


## 4. 测试（改完必须全绿）

```powershell
# 机器人侧（在 bot/ 目录，逐个跑）
python -u test_commands.py;  python -u test_group_routing.py;  python -u test_streaming.py
python -u test_turnid.py;    python -u test_queue_drain.py;    python -u test_panels.py
python -u test_stickers.py;  python -u test_capture_index.py;  python -u test_capture_nowindow.py
python -u test_judge_daily.py; python -u test_judge_series.py; python -u test_dashboard_range.py
python -u test_code_version.py; python -u test_admin_idempotent.py
python -u test_audit_main.py;  python -u test_audit_panel.py
python -u check_await.py          # 静态守卫：不得 await 同步函数

# 插件侧（在 plugin/ 目录）
node --test test/smoke.mjs test/plugin.test.mjs
node --test test/takeover.test.mjs test/autogroup.test.mjs test/refresh.test.mjs
node --test test/settings-ui.test.mjs test/install.test.mjs test/audit-plugin.test.mjs
node --test test/model-routing.test.mjs test/proc.test.mjs test/send-file-tool.test.mjs
```

Python 解释器：`C:\Users\25639\.conda\envs\ChatClone-BotPy\python.exe`。

> 沙箱受限时 `node --test` 会因派生带管道的子进程报 `spawn EPERM`；这些测试文件本身是脚本，直接 `node test/xxx.mjs` 逐个跑即可（结果一样）。

当前基线：DSH **0.3.0-rc.1**（`app.asar` 内 `dsh/package.json` 确认），插件 0.6.14。

**出红不许放宽断言**：先判断是产品回归还是桩腐化；是回归就改产品并**补**断言。

## 5. 真实链路自检（单测代替不了）

```powershell
curl.exe -s http://127.0.0.1:39062/api/state      # running=true / online=true
# 桥 39061 需要 token：x-bridge-token（见 bot/.env 的 BRIDGE_TOKEN）
Get-Content bot\state\bot-output.log -Tail 40    # 找 'stream finished (... chars, ... frame(s))'
Get-Content plugin\state\bridge.log -Tail 40     # 找 'session created' / 'auto-group moved' / 报错行
```

## 6. 最近的关键教训（都是踩过的坑，别重犯）

- 0.6.10：只凭官方源码注释就加 `{ global: true }`，**DSH 直接不加载插件**（端口无声消失）。改注册形态必须本机端到端验证能否加载。
- 0.4.x：设置页开关被拆散/分区排到保存按钮之后，用户连提三次。现在有 `settings-ui.test.mjs` 守。
- 0.5.x：多题提问只答第一题、提问投到不存在的会话、答案形状不合契约——`takeover.test.mjs` 已锁。
- 0.6.13：群管理请求队列没有幂等，禁言被执行 26 次。任何「执行外部动作」的队列都要先认领（`running`）再执行。

## 7. 会话交接

- 长会话会满：接手时读本文件 + `CHANGELOG.md` 头部 + `git log --oneline -10`，不要依赖上一段对话的记忆。
- 定时任务：`dsh-qq-bridge` 的每周六兼容性周检绑定在会话语义上，换会话后要重新绑定到当前会话（见 `docs/WORKFLOW.md` 第 3 节）。