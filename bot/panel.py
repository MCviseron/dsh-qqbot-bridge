"""Local settings page for the QQ bot.

Served by the supervisor process, so the page keeps answering while the bot
itself is stopped (that is what makes the 启动/关闭 buttons possible).
"""
from __future__ import annotations

import asyncio
import base64
import json
import logging
import os
import re
import time
import uuid

import subprocess
import threading
from pathlib import Path
from typing import Any, Dict, Optional

log = logging.getLogger("dsh-qq-bot.panel")
_SAFE_ID = re.compile(r"[A-Za-z0-9_-]+")
STICKER_DIR = Path(__file__).resolve().parent.parent / "assets" / "stickers"
# 冻结"本进程启动时"的代码版本：磁盘 marker 可能已被刷新但进程没重启，
# 用启动时读到的值才能识破"活着但跑旧代码"的 supervisor
try:
    CODE_VERSION = (Path(__file__).resolve().parent / ".bridge-version").read_text(encoding="utf-8").strip()
except OSError:
    CODE_VERSION = ""

from aiohttp import web

from runtime_config import RuntimeConfig



def _range_stats(metrics_dir, judge_dir, live_series, range_key, now, keep_days):
    """Aggregate global per-minute archive + live series and per-group judge over a range.

    Pure/side-effect-free so it can be unit-tested. Returns series/step/start/judge_*.
    """
    alias = {"hour": "1h", "60": "1h", "60m": "1h", "1w": "7d", "week": "7d", "today": "1d"}
    range_key = alias.get(range_key, range_key)
    # 1天 = 滚动 24h（1 天前到现在），不是从零點开始
    specs = {"1h": (3600, 60), "3h": (10800, 180), "12h": (43200, 600),
             "1d": (86400, 60), "3d": (259200, 1800), "7d": (604800, 3600), "all": (None, None)}
    window, step = specs.get(range_key, specs["1h"])
    if range_key == "all":
        start = now - keep_days * 86400
        step = max(3600, int((keep_days * 86400) / 720 // 3600) * 3600)
    else:
        start = now - window
    step = max(60, int(step))
    start = int(start // step) * step

    def minute_rows(folder):
        rows = []
        if not folder.is_dir():
            return rows
        for path in sorted(folder.glob("*.jsonl")):
            try:
                day_start = time.mktime(time.strptime(path.stem, "%Y-%m-%d"))
            except ValueError:
                continue
            if day_start + 86400 < start:
                continue
            try:
                for line in path.read_text(encoding="utf-8").splitlines():
                    if line.strip():
                        rows.append(json.loads(line))
            except (OSError, ValueError):
                continue
        return rows

    agg = {}
    archived_minutes = set()
    for row in minute_rows(metrics_dir):
        t = int(row.get("minute", 0))
        if t < start:
            continue
        archived_minutes.add(t)
        cell = agg.setdefault(int(t // step) * step, {})
        for k, v in row.items():
            if k != "minute":
                cell[k] = cell.get(k, 0) + int(v)
    # live 未落盘分钟：跳过已在归档里的分钟，避免同一分钟被重复计入
    for bucket, cell in (live_series or {}).items():
        try:
            t = int(bucket)
        except (TypeError, ValueError):
            continue
        if t < start or t in archived_minutes:
            continue
        dst = agg.setdefault(int(t // step) * step, {})
        for k, v in cell.items():
            dst[k] = dst.get(k, 0) + int(v)
    # 密集补 0：从 start 到 now 每个桶都要有点，否则没有活动的时段会断线/跳点，
    # 只剩零星几个桶时图上就只是一个点（1h/1天"没图"正是这个原因）。
    base_keys = ("c2c_msgs", "group_msgs", "judge_calls", "judge_spoke", "streams")
    keys = set(base_keys)
    for cell in agg.values():
        keys.update(cell.keys())
    current = int(now // step) * step
    series = []
    for b in range(start, current + step, step):
        cell = agg.get(b, {})
        row = {"t": b}
        for k in keys:
            row[k] = int(cell.get(k, 0))
        series.append(row)
    # 全部群开口率直接用全局归档的 judge_calls/judge_spoke（与仪表盘其余口径一致），
    # 不依赖单独的分群归档（它可能滞后/为空）
    judge_range = {"calls": 0, "spoke": 0}
    for cell in agg.values():
        judge_range["calls"] += int(cell.get("judge_calls", 0))
        judge_range["spoke"] += int(cell.get("judge_spoke", 0))
    judge_groups = {}
    for row in minute_rows(judge_dir):
        t = int(row.get("minute", 0))
        if t < start:
            continue
        conv = str(row.get("conv", ""))
        # 与 group_names/下拉的键一致：群用裸 openid，去掉 "group:" 前缀
        key = conv[len("group:"):] if conv.startswith("group:") else conv
        g = judge_groups.setdefault(key, {"calls": 0, "spoke": 0})
        for k in ("calls", "spoke"):
            g[k] += int(row.get(k, 0))
    return {"series": series, "step": step, "start": start,
            "judge_range": judge_range, "judge_groups": judge_groups, "range": range_key}

def build_app(control: Any, runtime: RuntimeConfig, token: str) -> web.Application:
    """Create the aiohttp app; `control` owns the process lifecycle."""

    app = web.Application(middlewares=[])

    def authorised(request: web.Request) -> bool:
        # The server binds loopback only, so the DSH GUI (another local port)
        # may call it without a token; a supplied token is still verified.
        supplied = request.headers.get("x-panel-token") or request.query.get("t") or ""
        if supplied == "":
            return True
        return token == "" or supplied == token

    @web.middleware
    async def cors(request: web.Request, handler: Any) -> web.StreamResponse:
        if request.method == "OPTIONS":
            response: web.StreamResponse = web.Response(status=204)
        else:
            response = await handler(request)
        response.headers["access-control-allow-origin"] = "*"
        response.headers["access-control-allow-headers"] = "content-type,x-panel-token"
        response.headers["access-control-allow-methods"] = "GET,POST,OPTIONS"
        return response

    async def state(request: web.Request) -> web.Response:
        if not authorised(request):
            return web.json_response({"ok": False, "error": "bad token"}, status=401)
        return web.json_response({
            "ok": True,
            "bot": control.status(),
            "config": runtime.snapshot(),
            "bridge": control.bridge_state(),
        })

    async def update_config(request: web.Request) -> web.Response:
        if not authorised(request):
            return web.json_response({"ok": False, "error": "bad token"}, status=401)
        try:
            patch = await request.json()
        except Exception:
            return web.json_response({"ok": False, "error": "bad json"}, status=400)
        if not isinstance(patch, dict):
            return web.json_response({"ok": False, "error": "body must be an object"}, status=400)
        known = set(runtime.snapshot().keys())
        unknown = sorted(k for k in patch.keys() if k not in known)
        if unknown:
            # 新增设置项只在重启守护进程后才进 DEFAULTS。别丢：先写进 config.json，
            # 面板上标成"重启后生效"，否则用户看到的就是"怎么保存都不成功"。
            log.warning("config keys saved as pending (not in this process's DEFAULTS): %s", ",".join(unknown))
            runtime.force_update({key: patch[key] for key in unknown})
        config = runtime.update(patch)
        return web.json_response({
            "ok": True,
            "config": runtime.snapshot(),
            "saved": len(config),
            "unknown": unknown,
            "pending": unknown,
        })

    async def manage(request: web.Request) -> web.Response:
        if not authorised(request):
            return web.json_response({"ok": False, "error": "bad token"}, status=401)
        try:
            body = await request.json()
        except Exception:
            body = {}
        action = str((body or {}).get("action") or "")
        if action not in {"start", "stop", "restart", "restart_supervisor"}:
            return web.json_response({"ok": False, "error": "unknown action"}, status=400)
        message = await control.perform(action)
        return web.json_response({"ok": True, "action": action, "message": message, "bot": control.status()})

    async def question(request: web.Request) -> web.Response:
        """Called by the plugin: render a dsh question as an inline keyboard."""
        if not authorised(request):
            return web.json_response({"ok": False, "error": "bad token"}, status=401)
        try:
            body = await request.json()
        except Exception:
            return web.json_response({"ok": False, "error": "bad json"}, status=400)
        conv_key = str((body or {}).get("convKey") or "")
        # gui:xxx 这类没有真实会话的标签，投递目标单独给（主人私聊）
        target = str((body or {}).get("target") or "")
        question_id = str((body or {}).get("id") or "")
        text = str((body or {}).get("question") or "")
        options = [str(item) for item in ((body or {}).get("options") or [])]
        # options 可为空 = 自由问答（只发文字提示，用户直接回复答案）
        if conv_key == "" or question_id == "":
            return web.json_response({"ok": False, "error": "convKey/id required"}, status=400)
        if not _SAFE_ID.fullmatch(question_id):
            return web.json_response({"ok": False, "error": "bad id"}, status=400)
        # 面板跑在守护进程里，QQ 客户端在子进程里：用文件队列交给子进程发卡片
        outbox = Path("state") / "questions"
        outbox.mkdir(parents=True, exist_ok=True)
        (outbox / f"{question_id}.json").write_text(
            json.dumps({"convKey": conv_key, "target": target, "id": question_id, "question": text, "options": options}, ensure_ascii=False),
            encoding="utf-8",
        )
        return web.json_response({"ok": True})
    async def admin(request: web.Request) -> web.Response:
        """Queue a group-admin action for the bot process and wait for its result."""
        if not authorised(request):
            return web.json_response({"ok": False, "error": "bad token"}, status=401)
        try:
            body = await request.json()
        except Exception:
            return web.json_response({"ok": False, "error": "bad json"}, status=400)
        action = str((body or {}).get("action") or "")
        if action == "members":
            # 成员索引由机器人进程维护，面板直接读同一份文件
            try:
                known = json.loads((Path("state") / "members.json").read_text(encoding="utf-8"))
            except (OSError, ValueError):
                known = {}
            return web.json_response({"ok": True, "members": known})
        if action == "groups":
            try:
                profiles = json.loads((Path("state") / "groups.json").read_text(encoding="utf-8"))
            except (OSError, ValueError):
                profiles = {}
            return web.json_response({"ok": True, "groups": profiles})
        if action not in ("mute", "kick", "members", "mute_state", "group", "muted", "member", "stats", "send_file"):
            return web.json_response(
                {"ok": False, "error": "action must be one of mute/kick/members/mute_state/group/muted/member/stats/send_file"},
                status=400,
            )
        request_id = str((body or {}).get("id") or uuid.uuid4())
        if not _SAFE_ID.fullmatch(request_id):
            return web.json_response({"ok": False, "error": "bad id"}, status=400)
        outbox = Path("state") / "admin"
        outbox.mkdir(parents=True, exist_ok=True)
        target = outbox / f"{request_id}.json"
        # 已存在就不重写：同一 id 被重复提交（面板重试/模型连发）时，
        # 不能把一条 done 的请求改回 pending，否则机器人会再执行一次。
        if not target.exists():
            target.write_text(json.dumps({**body, "id": request_id, "status": "pending"}, ensure_ascii=False), encoding="utf-8")
        # 发文件要上传整份文件，15 秒不够；send_file_timeout_s 这个键以前没人用，
        # 正好拿来当上传的等待上限。其余动作保持 15 秒。
        wait_s = 15.0
        if action == "send_file":
            try:
                wait_s = float(runtime.get("send_file_timeout_s") or 60)
            except (TypeError, ValueError):
                wait_s = 60.0
            wait_s = max(10.0, min(wait_s, 300.0))
        deadline = time.time() + wait_s
        while time.time() < deadline:
            await asyncio.sleep(0.4)
            try:
                done = json.loads(target.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if done.get("status") == "waiting":
                # 踢人需要主人在私聊里二次确认：立刻回话，不等 15 秒
                return web.json_response(
                    {"ok": True, "pending": True, "error": None, "hint": "已发送私聊二次确认，等你点头才执行"}
                )
            if done.get("status") == "done":
                target.unlink(missing_ok=True)
                payload = {key: value for key, value in done.items() if key not in ("status", "_path")}
                payload["ok"] = bool(done.get("ok"))
                return web.json_response(payload)
        return web.json_response({"ok": False, "error": "机器人没响应（可能没在运行）"}, status=504)
    async def open_folder(request: web.Request) -> web.Response:
        """Open a workspace folder in Explorer (local convenience only)."""
        if not authorised(request):
            return web.json_response({"ok": False, "error": "bad token"}, status=401)
        try:
            body = await request.json()
        except Exception:
            body = {}
        path = str((body or {}).get("path") or "")
        target = Path(path).expanduser().resolve()
        allowed = Path(str(runtime.get("auto_group_root") or "")).expanduser().resolve()
        if path.strip() == "" or not target.exists():
            return web.json_response({"ok": False, "error": "no such folder"}, status=400)
        if not target.is_dir():
            return web.json_response({"ok": False, "error": "not a folder"}, status=400)
        if str(allowed) not in ("", ".", str(Path("."))):
            try:
                target.relative_to(allowed)
            except ValueError:
                return web.json_response({"ok": False, "error": "outside auto_group_root"}, status=403)
        try:
            if os.name == "nt":
                subprocess.Popen(["explorer.exe", str(target)])
            else:
                subprocess.Popen(["xdg-open", str(target)])
        except Exception as error:
            return web.json_response({"ok": False, "error": str(error)}, status=500)
        return web.json_response({"ok": True})

    async def logs(request: web.Request) -> web.Response:
        if not authorised(request):
            return web.json_response({"ok": False, "error": "bad token"}, status=401)
        try:
            limit = int(request.query.get("lines", "300"))
        except ValueError:
            limit = 300
        getter = getattr(control, "logs", None)
        lines = getter(limit) if callable(getter) else []
        return web.json_response({"ok": True, "lines": lines})

    async def health(request: web.Request) -> web.Response:
        return web.json_response({"ok": True, "panel": "dsh-qq-bot", "code_version": CODE_VERSION, "bot": control.status()})

    app.middlewares.append(cors)
    async def stickers(request: web.Request) -> web.Response:
        """List, upload, rename and delete the bot sticker pack."""
        if not authorised(request):
            return web.json_response({"ok": False, "error": "bad token"}, status=401)
        folder = Path(STICKER_DIR)
        folder.mkdir(parents=True, exist_ok=True)

        if request.method == "GET":
            wanted = request.query.get("file")
            if wanted:
                try:
                    target = (folder / wanted).resolve(strict=True)
                    target.relative_to(folder.resolve())
                except (OSError, ValueError):
                    return web.Response(status=404)
                if not target.is_file():
                    return web.Response(status=404)
                return web.FileResponse(target)
            items = []
            for path in sorted(folder.iterdir()):
                if path.is_file() and path.suffix.lower() in (".png", ".jpg", ".jpeg", ".gif", ".webp"):
                    stat = path.stat()
                    items.append({"name": path.stem, "file": path.name, "bytes": stat.st_size, "mtime": int(stat.st_mtime)})
            return web.json_response({"ok": True, "stickers": items, "dir": str(folder)})

        body = await request.json()
        action = str((body or {}).get("action") or "upload")

        def safe_stem(raw: str) -> str:
            cleaned = "".join(ch for ch in str(raw) if ch.isalnum() or ch in "-_ ").strip()
            return cleaned[:40]

        if action == "delete":
            stem = safe_stem((body or {}).get("name") or "")
            removed = 0
            for path in folder.iterdir():
                if path.is_file() and path.stem == stem:
                    path.unlink(missing_ok=True)
                    removed += 1
            return web.json_response({"ok": removed > 0, "removed": removed})

        if action == "rename":
            old = safe_stem((body or {}).get("name") or "")
            new = safe_stem((body or {}).get("to") or "")
            if not old or not new:
                return web.json_response({"ok": False, "error": "name/to required"}, status=400)
            for path in folder.iterdir():
                if path.is_file() and path.stem == old:
                    path.rename(folder / (new + path.suffix.lower()))
                    return web.json_response({"ok": True, "name": new})
            return web.json_response({"ok": False, "error": "not found"}, status=404)

        raw = str((body or {}).get("data") or "")
        name = safe_stem((body or {}).get("name") or "")
        if not raw or not name:
            return web.json_response({"ok": False, "error": "name/data required"}, status=400)
        if raw.startswith("data:"):
            header, _, encoded = raw.partition(",")
            ext = header.split("image/", 1)[1].split(";", 1)[0].strip().lower() if "image/" in header else "png"
            suffix = ".jpg" if ext in ("jpeg", "jpg") else "." + (ext or "png")
        else:
            encoded, suffix = raw, ".png"
        try:
            payload = base64.b64decode(encoded, validate=False)
        except (ValueError, TypeError):
            return web.json_response({"ok": False, "error": "bad base64"}, status=400)
        if len(payload) > 4 * 1024 * 1024:
            return web.json_response({"ok": False, "error": "图片超过 4MB"}, status=400)
        target = folder / (name + suffix)
        target.write_bytes(payload)
        return web.json_response({"ok": True, "name": name, "file": target.name, "bytes": len(payload)})
    async def dashboard(request: web.Request) -> web.Response:
        """Aggregated counters for the panel dashboard (read-only)."""
        def read_json(path: Path, default):
            try:
                return json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                return default

        metrics = read_json(Path("state") / "metrics.json", {})
        members = read_json(Path("state") / "members.json", {})
        groups_raw = read_json(Path("state") / "groups.json", {})
        group_names = {}
        groups_detail = []
        for key, value in (groups_raw or {}).items():
            if not isinstance(value, dict):
                continue
            group_names[key] = str(value.get("name") or "")
            groups_detail.append({
                "openid": key,
                "name": str(value.get("name") or ""),
                "memo": str(value.get("memo") or ""),
                "class": str(value.get("class") or ""),
                "tags": list(value.get("tags") or []),
                "members": int(value.get("members") or 0),
                "fetched_at": int(value.get("fetched_at") or 0),
            })
        member_count = sum(len(items) for items in members.values()) if isinstance(members, dict) else 0
        queue_counts = {}
        for name in ("questions", "admin"):
            folder = Path("state") / name
            queue_counts[name] = len(list(folder.glob("*.json"))) if folder.is_dir() else 0
        log_sizes = {}
        log_dir = Path("logs")
        if log_dir.is_dir():
            for path in sorted(log_dir.glob("*.log")):
                try:
                    log_sizes[path.name] = path.stat().st_size
                except OSError:
                    pass
        now = time.time()
        keep_days = 30
        try:
            keep_days = max(1, int(read_json(Path("config.json"), {}).get("metrics_keep_days", 30)))
        except (TypeError, ValueError):
            pass
        metrics_dir = Path("state") / "metrics"
        judge_dir = metrics_dir / "judge"
        history_days = []
        try:
            if metrics_dir.is_dir():
                for path in sorted(metrics_dir.glob("*.jsonl")):
                    total = 0
                    minutes = 0
                    try:
                        for line in path.read_text(encoding="utf-8").splitlines():
                            if not line.strip():
                                continue
                            row = json.loads(line)
                            minutes += 1
                            for key, value in row.items():
                                if key != "minute":
                                    total += int(value)
                    except (OSError, ValueError):
                        continue
                    history_days.append({"day": path.stem, "minutes": minutes, "total": total})
        except OSError:
            history_days = []
        stats = _range_stats(metrics_dir, judge_dir, metrics.get("series") or {},
                             str(request.query.get("range") or "1h"), now, keep_days)
        series = stats["series"]
        step = stats["step"]
        start = stats["start"]
        judge_range = stats["judge_range"]
        judge_groups = stats["judge_groups"]
        range_key = stats["range"]
        error_count = 0
        try:
            log_path = Path("logs") / "viseron_qqbotpy.log"
            if log_path.exists():
                with log_path.open("rb") as handle:
                    handle.seek(max(0, log_path.stat().st_size - 300_000))
                    error_count = handle.read().count(b"[ERROR]")
        except OSError:
            pass
        memory_mb = None
        try:
            import ctypes
            from ctypes import wintypes

            class _Counters(ctypes.Structure):
                _fields_ = [
                    ("cb", wintypes.DWORD), ("PageFaultCount", wintypes.DWORD),
                    ("PeakWorkingSetSize", ctypes.c_size_t), ("WorkingSetSize", ctypes.c_size_t),
                    ("QuotaPeakPagedPoolUsage", ctypes.c_size_t), ("QuotaPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t), ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                    ("PagefileUsage", ctypes.c_size_t), ("PeakPagefileUsage", ctypes.c_size_t),
                ]

            pid = None
            try:
                pid = int((Path("state") / "child.pid").read_text(encoding="utf-8").strip())
            except (OSError, ValueError):
                pid = None
            if pid:
                counters = _Counters()
                counters.cb = ctypes.sizeof(_Counters)
                handle = ctypes.windll.kernel32.OpenProcess(0x0400 | 0x0010, False, pid)
                if handle:
                    if ctypes.windll.psapi.GetProcessMemoryInfo(handle, ctypes.byref(counters), counters.cb):
                        memory_mb = round(counters.WorkingSetSize / 1024 / 1024, 1)
                    ctypes.windll.kernel32.CloseHandle(handle)
        except Exception:  # noqa: BLE001 - metrics must never break the endpoint
            memory_mb = None
        started = float(metrics.get("started_at") or 0.0)
        # 运行时长属于进程寿命：优先用监督进程记的子进程启动时间，文件里的 started_at 只作兜底
        try:
            state_doc = await state(request)
            state_doc = json.loads(state_doc.body.decode("utf-8"))
        except Exception:  # noqa: BLE001 - dashboard must render even if state fails
            state_doc = {}
        # 运行时长属于进程寿命：优先用监督进程记的子进程启动时间，metrics 里的 started_at 只作兜底
        live_uptime = (state_doc.get("bot") or {}).get("uptime_s")
        return web.json_response({
            "ok": True,
            "bot": state_doc.get("bot", {}),
            "counters": {key: value for key, value in metrics.items() if key not in ("started_at", "series")},
            "uptime_s": int(live_uptime) if isinstance(live_uptime, (int, float)) and live_uptime >= 0
            else (int(time.time() - started) if started else None),
            "queues": queue_counts,
            "logs": log_sizes,
            "members": member_count,
            "group_names": group_names,
            "groups_detail": groups_detail,
            "series": series,
            "range": range_key,
            "step": step,
            "start": start,
            "judge_range": judge_range,
            "judge_groups": judge_groups,
            "history": history_days,
            "events": list(reversed((metrics.get("events") or [])[-12:])),
            "runtime": metrics.get("runtime") or {},
            "memory_mb": memory_mb,
            "errors": error_count,
            "members_detail": {
                key: [
                    {"tail": tail, "name": (info or {}).get("name", ""), "avatar": (info or {}).get("avatar", "")}
                    for tail, info in list(value.items())[:30]
                ]
                for key, value in (members or {}).items()
                if isinstance(value, dict)
            } if isinstance(members, dict) else {},
            "config": state_doc.get("config", {}),
        })
    app.router.add_get("/health", health)
    app.router.add_get("/api/state", state)
    app.router.add_get("/api/dashboard", dashboard)
    app.router.add_get("/api/stickers", stickers)
    app.router.add_post("/api/stickers", stickers)
    app.router.add_get("/api/logs", logs)
    app.router.add_post("/api/config", update_config)
    app.router.add_post("/api/manage", manage)
    app.router.add_post("/api/open-folder", open_folder)
    app.router.add_post("/api/question", question)
    app.router.add_post("/api/admin", admin)
    return app


def start_panel(control: Any, runtime: RuntimeConfig, host: str, port: int, token: str) -> threading.Thread:
    """Run the page in a background thread with its own event loop."""

    def runner() -> None:
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        app = build_app(control, runtime, token)
        app_runner = web.AppRunner(app)
        loop.run_until_complete(app_runner.setup())
        site = web.TCPSite(app_runner, host, port)
        try:
            loop.run_until_complete(site.start())
            print(f"[panel] settings page on http://{host}:{port}/?t=<token>", flush=True)
            loop.run_forever()
        except OSError as error:
            print(f"[panel] could not bind {host}:{port}: {error}", flush=True)

    thread = threading.Thread(target=runner, name="qq-bot-panel", daemon=True)
    thread.start()
    return thread
