# 工作流程（固定九步 + 发布纪律）

> 收到修改指令后按下列九步执行。逐条固定，保留原意与括注，**不得删减**。
> 接手新会话请同时读 [`../AGENT.md`](../AGENT.md)。

## 1. 九步

1. 收到修改指令，开始修改。
2. 修改完成后，代码级别检测。
3. 若要求了实机测试则进行实机测试。
4. 根据发布纪律。执行发布分级。（仅分级）
5. 梳理所有文档。发布前自检：**同一件事是否已经全部改完**（禁止连续发版本）；本机是否为一键安装（看 `install.json`）；发布后 DSH 启动会自动检查并升级一键安装副本，升级失败时再点设置页「一键配置」手动兜底
6. 根据分级的发布级别。进行发布（推送+tag）或本地暂存。（明确npm发布是随tag的trustpublish）
7. GitHub Release 由 CI 自动补全（publish.yml 在 npm 校验通过后按 CHANGELOG 生成；已存在则跳过）。需要镜像同步时可 npm PUT；断网或补录历史版本时用 gh 兜底。
8. 等待检测npm发布成功。
9. 输出。

## 2. 发布纪律（分级）

- **修复类补丁版（0.1.x）**：可直接发布，无需询问。
- **新增功能的大版本（0.2.0 等）**：必须先征得用户同意才能发布。
- **禁止连续发版本**（用户 2026-12 明确要求）：同一件事要一次做完、验完再报。发现新问题先在工作区改完、攒成**一次**发布；不许“发 0.6.x → 发现新问题 → 立刻发 0.6.x+1”。
- **发版前先确认本机运行形态**：本机现在是标准一键安装（`~/.dsh/profiles/desktop/.dsh/qq-bridge/install.json` 存在），机器人由 DSH 生命周期管理。发布后重启 DSH 会自动检查并升级安装副本（含 venv SDK），失败时再点设置页「一键配置」；不要手工改 profile 的 `botDir/pythonPath` 或强杀进程。详见 `AGENT.md` §3.1。

## 3. 配套约定

- npm 发布随 tag 触发（GitHub Actions 的 trusted publishing，OIDC，无 token）。
- GitHub Release **由 CI 自动创建**（tag → publish.yml → 校验 npm 成功 → 从 CHANGELOG 提取正文 → gh release create，已存在则跳过）；本地 gh 仅作兜底。
- 每个已发布版本都应有对应的 GitHub Release（用 `gh` 补全）；release 正文从 `CHANGELOG.md` 对应版本段落提取，**不再放桌面文件**；历史上已放到桌面的 release 文件在发布完成后可删除。
- **文档与版本一致**：凡随 npm 包发布的文档（README / RESTORE / CONTRACT / FAQ / COMPAT-REPORT 等）一旦改动，必须随一个 patch 版本发布，使 npm 包内 docs 与仓库 tag 保持一致；**不允许把无版本的 doc commit 留在 main**。纯内部、不进包的文件（如 AGENT.md）不受此限。

## 4. 本项目的落地细节

| 环节 | 具体做法 |
|---|---|
| tag 命名 | `plugin-v<版本>`（如 `plugin-v0.6.14`）；CI：`.github/workflows/publish-plugin.yml` 校验后 OIDC 发布 npm |
| Release | `.github/workflows/release.yml` 在 tag 推送后按 CHANGELOG 自动建 Release，已存在则更新正文 |
| 版本号 | `plugin/package.json` 的 `version`；仓库内名字保持裸名 `dsh-qq-bridge`，发布时由 `plugin/scripts/scope-publish.mjs` 改写成 `@mcviseron/dsh-qq-bridge` |
| CHANGELOG | 每版一段 `## [x.y.z] - YYYY-MM-DD`，分类用 新增 / 修复 / 测试 / 文档 / CI … |
| 产物核对 | `cd plugin && npm pack --dry-run`：只含 `lib/`、`bot/`、`cordis.patch.yml`、`README.md`、`package.json`；**不得**含 `token`、`.env`、`state` |
| 发布后核实 | 直连注册表（防缓存）：`npm view @mcviseron/dsh-qq-bridge version --registry=https://registry.npmjs.org` |
| 失败版本 | 已在 npm 上发布过但会坏客户端加载的版本，必须立刻用回滚版覆盖 `latest`，并把该 Release 标为 Pre-release + 标题写明「⚠️ 失败版本（已撤回）」 |

## 5. 定时任务（周检）

插件 `dsh-qq-bridge` 的 DSH 兼容性周检是 DSH 的 automation task（每周六 09:00 Asia/Shanghai）。它绑定**具体会话**，会话更换时必须迁移：

1. `automation_task_list` 取旧任务（看 `target.sessionId`）；
2. 在**当前会话**用 `automation_task_create` 以同样的标题 / `time` / `weekdays` / `timeZone` / prompt 重建（新任务自动绑定当前会话）；
3. `automation_task_list` 确认新任务的 `target.sessionId` 是当前会话；
4. `automation_task_delete` 删除旧任务。

周检内容固定：版本结论 / 契约差异 / 测试逐项 / 实链路证据 / 是否发版。契约核对清单见 `AGENT.md` 第 3 节与 `docs/CONFIG.md`。