# 变更日志（CHANGELOG）

> **动 `plugin/lib/client.js`（设置页）之前，先读 [`plugin/docs/settings-ui-rules.md`](plugin/docs/settings-ui-rules.md)。**
> 同一类错（开关被别的开关拆走、分区排到保存按钮之后、新键读不回）已经复发四次，
> 现在由 `plugin/test/settings-ui.test.mjs` 在 CI 里把关。

本项目的所有显著变更都记录在这里。

格式遵循 [Keep a Changelog](https://keepachangelog.com/zh-CN/1.1.0/)，版本号遵循 [语义化版本](https://semver.org/lang/zh-CN/)。
分类约定：新增 / 修复 / 性能 / 重构 / 样式 / 测试 / 文档 / CI / 维护 / 发布 / 回滚 / 改进。

发布方式：提交 git tag plugin-v<版本号> 触发 GitHub Actions，校验通过后从 plugin/package.json 取版本发布到 npm（OIDC 可信发布，无 token）。

---

## [未发布]

### 新增

- （暂无）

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
