"""FapApp：装配配置、事件、命令、权限、设置、插件、定时器、传输层、控制台。

生命周期：

    app = FapApp(root, transport=QQTransport(config))
    await app.start()      # 配置 → 核心命令/设置 → 控制台注册表 → 插件 → 定时器 → 控制台 → 传输层
    await app.stop()

这里只有流程与通用能力，**不含任何业务概念**：
* 不认识「主人」——权限是插件声明的角色；
* 不认识「机器人名字 / 别名 / 静默时段」——那些是插件的设置项；
* 不认识任何具体业务命令。
"""

from __future__ import annotations

import asyncio
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

from framework import logging as fwlog
from framework.commands import CommandTable
from framework.config import Config
from framework.errors import TransportError
from framework.events import EventBus
from framework.metrics import Metrics
from framework.permissions import PermissionRegistry
from framework.plugin import PluginManager
from framework.scheduler import Scheduler
from framework.settings import SettingSpec, SettingsRegistry
from framework.transport import NullTransport, QQTransport, Transport
from framework.types import Message, Outgoing, Target

log = fwlog.get("app")


class FapApp:
    def __init__(
        self,
        root: Optional[Path] = None,
        *,
        config_path: Optional[Path] = None,
        gui: Optional[bool] = None,
        log_to_file: bool = True,
        transport: Optional[Transport] = None,
    ) -> None:
        self.root = Path(root or Path.cwd()).resolve()
        self.config = Config(config_path or (self.root / "config.json"))
        if gui is not None:
            self.config.update({"gui": bool(gui)})
        self.logger = fwlog.configure(
            level=str(self.config.get("log_level", "INFO")),
            log_dir=(self.root / str(self.config.get("log_dir", "session/logs"))) if log_to_file else None,
            max_bytes=int(self.config.get("log_max_bytes", 2_000_000) or 2_000_000),
            backups=int(self.config.get("log_backups", 5) or 5),
        )
        self.events = EventBus()
        self.commands = CommandTable(prefix=str(self.config.get("command_prefix", "/") or "/"))
        self.scheduler = Scheduler()
        self.metrics = Metrics()
        self.permissions = PermissionRegistry()
        self.settings = SettingsRegistry()
        self.plugins = PluginManager(self, self.config.resolve(str(self.config.get("plugins_dir", "plugins"))))
        self.transport: Transport = transport or NullTransport()
        self.transport.on_message = self.handle_message
        self.transport.on_ready = self._on_ready
        self.transport.on_interaction = self._on_interaction
        self.gui: Any = None
        self.loop: Optional[asyncio.AbstractEventLoop] = None
        self.started_at = 0.0
        self.running = False
        self.members: Dict[str, Dict[str, str]] = {}   # conv_key → {短号: openid}（框架级成员索引）
        self._seen: Dict[str, float] = {}
        self._send_window: Dict[str, List[float]] = {}
        self._core_ready = False
        self._register_core()          # 构造即注册：不启动也能查到命令表与设置声明

    # ---------------------------------------------------------------- 路径
    @property
    def state_dir(self) -> Path:
        path = self.root / str(self.config.get("state_dir", "session/state"))
        path.mkdir(parents=True, exist_ok=True)
        return path

    def plugin_state_dir(self, owner: str) -> Path:
        safe = "".join(ch for ch in str(owner) if ch.isalnum() or ch in "-_") or "framework"
        path = self.state_dir / safe
        path.mkdir(parents=True, exist_ok=True)
        return path

    # ---------------------------------------------------------------- 生命周期
    async def start(self, *, connect: bool = True) -> None:
        self.loop = asyncio.get_running_loop()
        self.started_at = time.time()
        self.metrics.started_at = self.started_at
        self._register_core()
        await self.events.emit("app.starting", app=self)
        if self.config.get("gui"):
            self.attach_gui()          # 页面注册表先就位，插件才能注册页面
        loaded = await self.plugins.load_all(self.config.get("enabled_plugins") or None)
        log.info("plugins loaded: %s", ", ".join(loaded) or "(none)")
        await self.scheduler.start()
        if self.gui is not None:
            await self.gui.start()
        self.running = True
        await self.events.emit("app.ready", app=self)
        if connect and self.config.get("connect", True):
            await self.connect()
        elif connect:
            log.info("connect=false：不连接平台（只跑框架与控制台）")

    async def connect(self) -> bool:
        """连接传输层；失败只记日志并返回 False，不抛给调用方。"""
        try:
            await self.transport.connect()
            return True
        except TransportError as error:
            self.metrics.bump("errors")
            self.metrics.event("transport", "连接失败：" + str(error))
            log.error("connect failed: %s", error)
            return False

    async def stop(self) -> None:
        if not self.started_at:
            return                      # 没启动过就没什么可停的
        self.running = False
        await self.events.emit("app.stopping", app=self)
        await self.scheduler.stop()
        await self.plugins.unload_all()
        try:
            await self.transport.disconnect()
        except Exception as error:  # noqa: BLE001
            log.warning("disconnect failed: %s", error)
        if self.gui is not None:
            await self.gui.stop()
        await self.events.emit("app.stopped", app=self)
        self.started_at = 0.0
        fwlog.shutdown()

    # ---------------------------------------------------------------- 核心注册
    def _register_core(self) -> None:
        if self._core_ready:
            return
        self._core_ready = True
        self._register_core_commands()
        self._register_core_settings()

    def _register_core_commands(self) -> None:
        table = self.commands

        @table.command("help", aliases=("帮助",), summary="看命令表", order=1)
        async def _help(context) -> None:
            roles = [role for role in self.permissions.roles() if context.has_role(role)]
            await context.say(table.help_text(scope=context.message.kind, roles=roles))

        @table.command("ping", summary="测活", order=2)
        async def _ping(context) -> None:
            await context.say("pong（已运行 " + str(int(time.time() - self.started_at)) + "s）")

        @table.command("version", aliases=("版本",), summary="框架版本", order=3)
        async def _version(context) -> None:
            import framework

            await context.say(
                "fap " + framework.__version__
                + " · 插件 " + str(len(self.plugins.loaded)) + " 个"
                + " · 命令 " + str(len(table.unique())) + " 条"
            )

        @table.command("status", aliases=("状态",), summary="运行状态", order=4)
        async def _status(context) -> None:
            await context.say(self.status_text())

        @table.command("plugins", aliases=("插件",), summary="插件列表与状态", order=5)
        async def _plugins(context) -> None:
            rows = ["**插件**"]
            for item in self.plugins.status():
                mark = "✅" if item["loaded"] else ("⚠️" if item["error"] else "—")
                rows.append(
                    mark + " " + item["id"] + " v" + item["version"]
                    + "（" + str(item["commands"]) + " 命令）"
                    + (("  " + item["error"]) if item["error"] else "")
                )
            await context.say("\n".join(rows))

        @table.command("reload", summary="热重载某个插件", usage="<插件id>", requires="owner", order=6)
        async def _reload(context) -> None:
            if not context.args:
                context.fail("用法：/reload <插件id>")
            await self.plugins.reload(context.args[0])
            await context.say("已重载 " + context.args[0])

        @table.command("connect", summary="重新连接平台", requires="owner", order=7)
        async def _connect(context) -> None:
            if self.transport.connected:
                await context.say("已经连接：" + self.transport.name)
                return
            ok = await self.connect()
            await context.say(("已连接：" if ok else "连接失败：") + self.transport.name)

    def _register_core_settings(self) -> None:
        """框架自己的设置项。业务配置（主人、机器人昵称、静默时段…）属于插件。"""
        self.settings.register(
            [
                # ---- 传输层 ----
                SettingSpec("appid", "AppID", "text", "", "平台应用 ID"),
                SettingSpec("appsecret", "AppSecret", "secret", "", "应用密钥（界面留空表示不修改）"),
                SettingSpec("token", "Token", "secret", "", "部分部署需要；留空则由 appid/secret 换取"),
                SettingSpec("sandbox", "沙箱环境", "bool", False, "接入测试环境时打开"),
                SettingSpec("connect", "启动时连接", "bool", True, "关掉就只跑框架与控制台"),
                SettingSpec("connect_timeout_s", "连接超时（秒）", "float", 20.0),
                SettingSpec("max_chars", "单条字数上限", "int", 1500, "超长自动分条发送"),
                SettingSpec("dedup_window_s", "去重窗口（秒）", "int", 300, "同一消息 id 在此时间内只处理一次"),
                SettingSpec("send_retries", "发送重试次数", "int", 1),
                SettingSpec("markdown_auto", "自动用 Markdown", "bool", True, "命中列表/表格/代码块时"),
                SettingSpec("rate_limit_per_hour", "每会话每小时上限", "int", 0, "0=不限"),
                # ---- 接入过滤 ----
                SettingSpec("group_enabled", "接收群聊", "bool", True, "关掉后群消息一律丢弃"),
                SettingSpec("c2c_enabled", "接收私聊", "bool", True, "关掉后私聊消息一律丢弃"),
                SettingSpec("allowlist_groups", "群白名单", "list", [], "留空=不限制；填群 openid"),
                SettingSpec("allowlist_c2c", "私聊白名单", "list", [], "留空=不限制；填用户 openid"),
                # ---- 运行时 ----
                SettingSpec("command_prefix", "命令前缀", "text", "/", "改动需重启"),
                SettingSpec("plugins_dir", "插件目录", "text", "plugins", "相对项目根目录"),
                SettingSpec("enabled_plugins", "启用的插件", "list", [], "留空=全部启用"),
                SettingSpec("state_dir", "状态目录", "text", "session/state"),
                SettingSpec("log_dir", "日志目录", "text", "session/logs"),
                SettingSpec("log_level", "日志级别", "choice", "INFO", "", ["DEBUG", "INFO", "WARNING", "ERROR"]),
                SettingSpec("log_max_bytes", "单日志上限（字节）", "int", 2000000),
                SettingSpec("log_backups", "日志保留份数", "int", 5),
                # ---- 控制台 ----
                SettingSpec("gui", "启用控制台", "bool", False),
                SettingSpec("gui_mode", "控制台形态", "choice", "app", "app=应用窗口，web=浏览器", ["app", "web"]),
                SettingSpec("gui_host", "控制台地址", "text", "127.0.0.1"),
                SettingSpec("gui_port", "控制台端口", "int", 39080),
                SettingSpec("gui_token", "控制台令牌", "secret", "", "留空=不鉴权"),
            ],
            owner="",
        )

    def save_settings(self, values: Dict[str, Any], *, owner: str = "") -> Dict[str, Any]:
        """按设置声明写配置：框架项写顶层，插件项写 plugins.<id>。"""
        patch: Dict[str, Any] = {}
        plugin_patch: Dict[str, Any] = {}
        for spec in self.settings.specs(owner):
            if spec.key not in values:
                continue
            raw = values[spec.key]
            if spec.kind == "secret" and str(raw).strip() in ("", "***"):
                continue                     # 留空 = 不修改，避免把掩码写进文件
            value = spec.coerce(raw)
            if owner:
                plugin_patch[spec.key] = value
            else:
                patch[spec.key] = value
        if plugin_patch:
            patch["plugins"] = {owner: plugin_patch}
        if not patch:
            return self.config.snapshot()
        return self.config.update(patch)

    # ---------------------------------------------------------------- 入站
    async def handle_message(self, message: Message) -> None:
        if self._duplicate(message.id):
            self.metrics.bump("dedup_hits")
            log.info("duplicate ignored: %s", message.id)
            return
        self.metrics.bump("messages_in")
        log.info("in %s %s: %r", message.kind, message.sender.short, message.text[:60])
        if message.sender.openid:
            self.members.setdefault(message.conv_key, {})[message.sender.short] = message.sender.openid
        try:
            if not self._accepted(message):
                return
            await self.events.emit("message", app=self, message=message)
            if await self.commands.dispatch(self, message):
                self.metrics.bump("commands")
                return
            await self.events.emit("message.unhandled", app=self, message=message)
        except Exception as error:  # noqa: BLE001 - 单条消息不能拖垮进程
            self.metrics.bump("errors")
            log.exception("message handling failed: %s", error)
        finally:
            await self.events.emit("message.done", app=self, message=message)

    def _accepted(self, message: Message) -> bool:
        """接入过滤：只做框架级开关与白名单，不含任何业务判断。"""
        if message.kind == "group" and not self.config.get("group_enabled", True):
            return False
        if message.kind == "c2c" and not self.config.get("c2c_enabled", True):
            return False
        if message.kind == "group":
            allow = self.config.get("allowlist_groups") or []
            if allow and message.target.openid not in allow:
                return False
        if message.kind == "c2c":
            allow = self.config.get("allowlist_c2c") or []
            if allow and message.target.openid not in allow:
                return False
        return True

    def _duplicate(self, message_id: str) -> bool:
        window = max(1, int(self.config.get("dedup_window_s", 300) or 300))
        now = time.time()
        for key in [key for key, seen in self._seen.items() if now - seen > window]:
            self._seen.pop(key, None)
        if message_id in self._seen:
            return True
        self._seen[message_id] = now
        return False

    async def _on_ready(self) -> None:
        self.metrics.event("transport", "已连接：" + self.transport.name)
        await self.events.emit("transport.ready", app=self, transport=self.transport)

    async def _on_interaction(self, payload: Dict[str, Any]) -> None:
        self.metrics.bump("interactions")
        await self.events.emit("interaction", app=self, interaction=payload)

    # ---------------------------------------------------------------- 出站
    async def send(self, target: Target, text: str, **kwargs: Any) -> Any:
        body = str(text or "")
        if not body.strip():
            return None
        if self._rate_limited(target.conv_key):
            self.metrics.bump("rate_limited")
            log.warning("rate limit hit in %s; dropped", target.conv_key)
            return None
        outgoing = Outgoing.of(body, **kwargs)
        attempts = max(0, int(self.config.get("send_retries", 1) or 0)) + 1
        last_error: Optional[Exception] = None
        for attempt in range(attempts):
            try:
                result = await self.transport.send(target, outgoing)
                self.metrics.bump("messages_out")
                await self.events.emit("message.sent", app=self, target=target, text=body)
                return result
            except Exception as error:  # noqa: BLE001 - 发送失败重试后再放弃
                last_error = error
                log.warning("send failed (%s/%s) to %s: %s", attempt + 1, attempts, target.conv_key, error)
        self.metrics.bump("send_failures")
        self.metrics.event("send", "发送失败：" + str(last_error))
        log.error("send gave up to %s: %s", target.conv_key, last_error)
        return None

    async def say(self, conv_key: str, text: str, **kwargs: Any) -> Any:
        return await self.send(Target.from_key(conv_key), text, **kwargs)

    def _rate_limited(self, conv_key: str) -> bool:
        limit = int(self.config.get("rate_limit_per_hour", 0) or 0)
        if limit <= 0:
            return False
        now = time.time()
        window = [stamp for stamp in self._send_window.get(conv_key, []) if now - stamp < 3600]
        if len(window) >= limit:
            self._send_window[conv_key] = window
            return True
        window.append(now)
        self._send_window[conv_key] = window
        return False

    # ---------------------------------------------------------------- 控制台
    def attach_gui(self) -> None:
        """先建控制台对象（页面注册表），插件 setup 里的 ctx.page() 才不会落空。"""
        if self.gui is not None:
            return
        try:
            from framework.gui.console import Console
        except Exception as error:  # noqa: BLE001 - 没装 aiohttp 就降级为无界面
            log.warning("console unavailable: %s", error)
            return
        self.gui = Console(self)

    # ---------------------------------------------------------------- 状态
    def status(self) -> Dict[str, Any]:
        import framework

        return {
            "version": framework.__version__,
            "uptime_s": self.metrics.uptime_s() if self.started_at else 0,
            "running": self.running,
            "transport": self.transport.snapshot(),
            "gui": {"enabled": self.gui is not None, "mode": str(self.config.get("gui_mode", "app"))},
            "counters": self.metrics.counters(),
            "plugins": self.plugins.status(),
            "commands": len(self.commands.unique()),
            "jobs": self.scheduler.snapshot(),
            "roles": self.permissions.roles(),
            "pages": self.gui.pages_snapshot() if self.gui is not None else [],
            "issues": self.issues(),
        }

    def issues(self) -> List[Dict[str, str]]:
        """框架自己能看到的问题；插件内部问题通过插件状态体现。"""
        rows: List[Dict[str, str]] = []
        if not str(self.config.get("appid") or "").strip():
            rows.append({"level": "error", "text": "缺少 AppID：无法登录平台"})
        if not str(self.config.get("appsecret") or "").strip():
            rows.append({"level": "error", "text": "缺少 AppSecret：无法登录平台"})
        if not self.config.get("connect", True):
            rows.append({"level": "info", "text": "connect=false：启动时不连接平台"})
        if not self.transport.connected:
            rows.append({"level": "warn", "text": "传输层未连接（" + self.transport.name + "）"})
        for row in self.plugins.status():
            if row["error"]:
                rows.append({"level": "error", "text": "插件加载失败：" + row["id"] + "：" + row["error"]})
            elif not row["loaded"]:
                rows.append({"level": "info", "text": "插件未加载：" + row["id"]})
        if not self.permissions.roles():
            rows.append({"level": "info", "text": "没有插件声明权限角色：需要角色的命令会被拒绝"})
        return rows

    def status_text(self) -> str:
        state = self.status()
        counters = state["counters"]
        lines = [
            "**运行**：" + ("中" if state["running"] else "已停止")
            + " · " + str(state["uptime_s"]) + "s · 版本 " + state["version"],
            "**传输层**：" + state["transport"]["name"]
            + ("（已连接）" if state["transport"]["connected"] else "（未连接）"),
            "**插件**：" + str(len([item for item in state["plugins"] if item["loaded"]]))
            + "/" + str(len(state["plugins"])) + " · **命令**：" + str(state["commands"]) + " 条",
            "**计数**：" + (", ".join(key + "=" + str(value) for key, value in counters.items() if value) or "（空）"),
        ]
        return "\n".join(lines)
