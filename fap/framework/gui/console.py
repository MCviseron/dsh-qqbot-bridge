"""控制台服务端：一个本地 HTTP 服务，插件与框架都往它上面注册页面。

* 非 GUI 模式根本不会 import 本模块；没装 aiohttp 时自动降级为无界面。
* 访问日志默认关闭（控制台每几秒轮询一次，开了会刷屏）。
* 前端是单个 index.html，无构建步骤、无 CDN 依赖。
"""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from framework.logging import get

log = get("gui")

STATIC_DIR = Path(__file__).resolve().parent


class Console:
    def __init__(self, app: Any) -> None:
        self.app = app
        self.pages: Dict[str, Dict[str, Any]] = {}
        self.cards: Dict[str, Dict[str, Any]] = {}
        self._runner: Any = None
        self._site: Any = None
        self._started_at = 0.0

    # ---------------------------------------------------------------- 注册
    def register_page(
        self, key: str, title: str, render: Callable[[], Any], *, owner: str = "", plugin: str = ""
    ) -> None:
        self.pages[key] = {"title": title, "render": render, "owner": owner or plugin}

    def register_card(self, key: str, render: Callable[[], Any], *, owner: str = "", plugin: str = "") -> None:
        self.cards[key] = {"render": render, "owner": owner or plugin}

    def unregister_owner(self, owner: str) -> None:
        self.pages = {key: value for key, value in self.pages.items() if value.get("owner") != owner}
        self.cards = {key: value for key, value in self.cards.items() if value.get("owner") != owner}

    unregister_plugin = unregister_owner

    def pages_snapshot(self) -> List[Dict[str, str]]:
        return [
            {"key": key, "title": value["title"], "owner": value.get("owner", "")}
            for key, value in self.pages.items()
        ]

    # ---------------------------------------------------------------- 生命周期
    async def start(self) -> None:
        try:
            from aiohttp import web
        except Exception as error:  # noqa: BLE001 - 没装 aiohttp 就当没有控制台
            log.warning("aiohttp missing (%s); console disabled", error)
            self.app.gui = None
            return
        application = web.Application()
        router = application.router
        router.add_get("/", self._index)
        router.add_get("/api/status", self._api_status)
        router.add_get("/api/issues", self._api_issues)
        router.add_get("/api/plugins", self._api_plugins)
        router.add_get("/api/plugins/{plugin_id}", self._api_plugin_detail)
        router.add_post("/api/plugins/{plugin_id}/{action}", self._api_plugin_action)
        router.add_get("/api/commands", self._api_commands)
        router.add_get("/api/events", self._api_events)
        router.add_get("/api/metrics", self._api_metrics)
        router.add_get("/api/settings", self._api_settings)
        router.add_post("/api/settings", self._api_save_settings)
        router.add_get("/api/logs", self._api_logs)
        router.add_get("/api/config", self._api_config)
        router.add_get("/api/pages", self._api_pages)
        router.add_get("/api/pages/{key}", self._api_page)
        self._runner = web.AppRunner(application, access_log=None)
        await self._runner.setup()
        host = str(self.app.config.get("gui_host", "127.0.0.1"))
        port = int(self.app.config.get("gui_port", 39080) or 39080)
        self._site = web.TCPSite(self._runner, host, port)
        await self._site.start()
        self._started_at = time.time()
        log.info("console on http://%s:%s/", host, port)

    async def stop(self) -> None:
        if self._runner is not None:
            await self._runner.cleanup()
            self._runner = None
            self._site = None

    # ---------------------------------------------------------------- 页面
    async def _index(self, request: Any) -> Any:
        from aiohttp import web

        try:
            body = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
        except OSError:
            body = "<h1>fap console</h1><p>index.html 缺失</p>"
        # 单文件界面随代码更新，禁掉缓存
        return web.Response(text=body, content_type="text/html",
                            headers={"Cache-Control": "no-store, must-revalidate"})

    # ---------------------------------------------------------------- 只读接口
    async def _api_status(self, request: Any) -> Any:
        from aiohttp import web

        if not self._authorised(request):
            return self._denied()
        payload = self.app.status()
        payload["console_uptime_s"] = int(time.time() - self._started_at) if self._started_at else 0
        return web.json_response(payload)

    async def _api_issues(self, request: Any) -> Any:
        from aiohttp import web

        if not self._authorised(request):
            return self._denied()
        return web.json_response({"ok": True, "issues": self.app.issues()})

    async def _api_plugins(self, request: Any) -> Any:
        from aiohttp import web

        if not self._authorised(request):
            return self._denied()
        return web.json_response(self.app.plugins.status())

    async def _api_plugin_detail(self, request: Any) -> Any:
        from aiohttp import web

        if not self._authorised(request):
            return self._denied()
        detail = self.app.plugins.detail(request.match_info.get("plugin_id", ""))
        if detail is None:
            return web.json_response({"ok": False, "error": "no such plugin"}, status=404)
        detail["settings"] = self.snapshot_settings(detail["id"])
        return web.json_response({"ok": True, "plugin": detail})

    async def _api_commands(self, request: Any) -> Any:
        from aiohttp import web

        if not self._authorised(request):
            return self._denied()
        rows = [
            {
                "name": command.name,
                "aliases": list(command.aliases),
                "usage": command.usage,
                "summary": command.summary,
                "scope": command.scope,
                "requires": command.requires,
                "owner": command.owner or "framework",
                "hidden": command.hidden,
            }
            for command in self.app.commands.unique()
        ]
        return web.json_response(rows)

    async def _api_events(self, request: Any) -> Any:
        from aiohttp import web

        if not self._authorised(request):
            return self._denied()
        try:
            since = int(request.query.get("since", "0"))
        except ValueError:
            since = 0
        return web.json_response({"ok": True, "events": self.app.events.history(since=since, limit=120)})

    async def _api_metrics(self, request: Any) -> Any:
        from aiohttp import web

        if not self._authorised(request):
            return self._denied()
        try:
            minutes = max(5, min(120, int(request.query.get("minutes", "30"))))
        except ValueError:
            minutes = 30
        return web.json_response({"ok": True, **self.app.metrics.series(minutes)})

    async def _api_settings(self, request: Any) -> Any:
        from aiohttp import web

        if not self._authorised(request):
            return self._denied()
        owner = str(request.query.get("owner", "") or "")
        return web.json_response({"ok": True, "owner": owner, "fields": self.snapshot_settings(owner)})

    async def _api_logs(self, request: Any) -> Any:
        from aiohttp import web

        if not self._authorised(request):
            return self._denied()
        try:
            lines = max(1, min(500, int(request.query.get("lines", "120"))))
        except ValueError:
            lines = 120
        return web.json_response({"ok": True, "lines": self.snapshot_logs(lines)})

    async def _api_config(self, request: Any) -> Any:
        from aiohttp import web

        if not self._authorised(request):
            return self._denied()
        return web.json_response({"ok": True, "config": self.app.config.snapshot()})

    async def _api_pages(self, request: Any) -> Any:
        from aiohttp import web

        if not self._authorised(request):
            return self._denied()
        return web.json_response({"ok": True, "pages": self.pages_snapshot()})

    async def _api_page(self, request: Any) -> Any:
        from aiohttp import web

        if not self._authorised(request):
            return self._denied()
        key = request.match_info.get("key", "")
        page = self.pages.get(key)
        if page is None:
            return web.json_response({"ok": False, "error": "no such page"}, status=404)
        try:
            data = page["render"]()
            if hasattr(data, "__await__"):
                data = await data
        except Exception as error:  # noqa: BLE001 - 渲染失败要能看到原因
            return web.json_response({"ok": False, "error": str(error)}, status=500)
        return web.json_response({"ok": True, "key": key, "title": page["title"], "data": data})

    # ---------------------------------------------------------------- 写接口
    async def _api_save_settings(self, request: Any) -> Any:
        from aiohttp import web

        if not self._authorised(request):
            return self._denied()
        try:
            payload = await request.json()
        except Exception:  # noqa: BLE001
            payload = {}
        owner = str((payload or {}).get("owner") or "")
        values = (payload or {}).get("values") or {}
        if not isinstance(values, dict):
            return web.json_response({"ok": False, "error": "values must be an object"}, status=400)
        try:
            self.app.save_settings(values, owner=owner)
        except Exception as error:  # noqa: BLE001
            log.exception("save settings failed: %s", error)
            return web.json_response({"ok": False, "error": str(error)}, status=500)
        return web.json_response({"ok": True, "fields": self.snapshot_settings(owner)})

    async def _api_plugin_action(self, request: Any) -> Any:
        from aiohttp import web

        if not self._authorised(request):
            return self._denied()
        plugin_id = request.match_info.get("plugin_id", "")
        action = request.match_info.get("action", "")
        try:
            if action == "reload":
                await self.app.plugins.reload(plugin_id)
            elif action == "disable":
                await self.app.plugins.unload(plugin_id)
            elif action == "enable":
                await self.app.plugins.load(plugin_id)
            else:
                return web.json_response({"ok": False, "error": "unknown action"}, status=400)
        except Exception as error:  # noqa: BLE001 - 操作失败要回给界面
            log.exception("plugin action failed: %s", error)
            return web.json_response({"ok": False, "error": str(error)}, status=500)
        return web.json_response({"ok": True, "plugins": self.app.plugins.status()})

    # ---------------------------------------------------------------- 快照
    def snapshot_settings(self, owner: str = "") -> List[Dict[str, Any]]:
        snapshot = self.app.config.snapshot(mask_secrets=False)
        section = (snapshot.get("plugins") or {}).get(owner, {}) if owner else snapshot
        rows: List[Dict[str, Any]] = []
        for spec in self.app.settings.specs(owner):
            value = section.get(spec.key, spec.default)
            if spec.kind == "secret" and value:
                value = "***"
            rows.append(
                {
                    "key": spec.key,
                    "label": spec.label,
                    "kind": spec.kind,
                    "value": value,
                    "default": spec.default,
                    "help": spec.help,
                    "choices": spec.choices,
                    "owner": owner,
                }
            )
        return rows

    def snapshot_logs(self, lines: int = 120) -> List[str]:
        path = self.app.root / str(self.app.config.get("log_dir", "session/logs")) / "fap.log"
        try:
            rows = path.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            return ["（还没有日志）"]
        return rows[-max(1, int(lines)):]

    # ---------------------------------------------------------------- 鉴权
    def _authorised(self, request: Any) -> bool:
        token = str(self.app.config.get("gui_token", "") or "")
        if not token:
            return True
        given = request.query.get("token") or request.headers.get("x-fap-token", "")
        return str(given) == token

    @staticmethod
    def _denied() -> Any:
        from aiohttp import web

        return web.json_response({"ok": False, "error": "bad token"}, status=401)
