"""群聊两个过滤开关的行为矩阵（纯逻辑，不连 QQ/DSH）。"""
import os as _os, tempfile as _tempfile
_os.environ.setdefault("DSH_QQBOT_STATE_DIR", _tempfile.mkdtemp(prefix="qqbot-test-"))
import sys
from pathlib import Path
sys.path.insert(0, str(Path(".").resolve()))
from main import group_filter_decision, effective_cmd_only

failures = 0
def check(cond, label):
    global failures
    print(("ok   " if cond else "FAIL ") + label)
    failures += 0 if cond else 1

# 四种开关组合
COMBOS = [
    (False, False, "都关"),
    (True, False, "仅消息开/指令关"),
    (False, True, "消息关/仅指令开"),
    (True, True, "都开"),
]

# @ 消息（被 @ 的普通发言）：任何组合都必须进入后续处理
for at_only, cmd_only, label in COMBOS:
    got = group_filter_decision(True, False, False, at_only, cmd_only)
    check(got == "addressed", f"[{label}] @消息 -> addressed (得到 {got})")

# 普通消息（没 @ 也没点名）：只由「仅@消息」决定
EXPECT_PLAIN = {(False, False): "chatter", (True, False): "drop", (False, True): "chatter", (True, True): "drop"}
for (at_only, cmd_only, label) in COMBOS:
    got = group_filter_decision(False, False, False, at_only, cmd_only)
    check(got == EXPECT_PLAIN[(at_only, cmd_only)], f"[{label}] 普通消息 -> {EXPECT_PLAIN[(at_only, cmd_only)]} (得到 {got})")

# @ 指令：任何组合都必须识别
for at_only, cmd_only, label in COMBOS:
    got = group_filter_decision(True, False, True, at_only, cmd_only)
    check(got == "command", f"[{label}] @指令 -> command (得到 {got})")

# 未 @ 的指令：只由「仅@指令」决定
EXPECT_CMD = {(False, False): "command", (True, False): "command", (False, True): "drop", (True, True): "drop"}
for (at_only, cmd_only, label) in COMBOS:
    got = group_filter_decision(False, False, True, at_only, cmd_only)
    check(got == EXPECT_CMD[(at_only, cmd_only)], f"[{label}] 未@指令 -> {EXPECT_CMD[(at_only, cmd_only)]} (得到 {got})")

# 只有点名/别名（没 @）：由「仅@消息」决定
EXPECT_NAMED = {(False, False): "addressed", (True, False): "drop", (False, True): "addressed", (True, True): "drop"}
for (at_only, cmd_only, label) in COMBOS:
    got = group_filter_decision(False, True, False, at_only, cmd_only)
    check(got == EXPECT_NAMED[(at_only, cmd_only)], f"[{label}] 仅点名 -> {EXPECT_NAMED[(at_only, cmd_only)]} (得到 {got})")


class _RT:
    def __init__(self, data): self.data = data
    def get(self, key): return self.data.get(key)

# 迁移：旧配置只写了 group_at_only=true，新键不存在 -> 不能静默放行未 @ 的指令
check(effective_cmd_only(_RT({"group_at_only": True}), True) is True, "旧配置 at_only=true 且无新键 -> cmd_only 迁移为 true")
check(effective_cmd_only(_RT({"group_at_only": False}), False) is False, "旧配置 at_only=false 且无新键 -> cmd_only 为 false")
# 显式配置优先，互不覆盖
check(effective_cmd_only(_RT({"group_at_only": True, "group_at_cmd_only": False}), True) is False, "显式 cmd_only=false 优先于旧值")
check(effective_cmd_only(_RT({"group_at_only": False, "group_at_cmd_only": True}), False) is True, "显式 cmd_only=true 优先于旧值")
check(effective_cmd_only(None, True) is True, "没有运行配置时回落旧值")


# 面板读回来的值要等于真实生效值（迁移后不能显示成"关着"）
import json as _json, tempfile as _tf
from runtime_config import RuntimeConfig
_d = _tf.mkdtemp(prefix="qqbot-rt-")
_p = Path(_d) / "config.json"
_p.write_text(_json.dumps({"group_at_only": True}), encoding="utf-8")
_snap = RuntimeConfig(path=_p).snapshot()
check(_snap.get("group_at_cmd_only") is True, "旧配置迁移后，面板读到的 cmd_only 与生效值一致（true）")


# 守护进程比 bot 代码旧时，新键会落在 unknown 里：必须写进 config.json（重启后生效），不能丢
_p2 = Path(_tf.mkdtemp(prefix="qqbot-rt-old-")) / "config.json"
_p2.write_text(_json.dumps({"group_at_only": False}), encoding="utf-8")
_cfg = RuntimeConfig(path=_p2)
_known = set(_cfg.snapshot().keys())
check("group_at_cmd_only" in _known, "新进程的 DEFAULTS 认识 group_at_cmd_only")
_cfg.force_update({"group_at_cmd_only": True, "some_future_key": 1})
_raw = _json.loads(_p2.read_text(encoding="utf-8"))
check(_raw.get("group_at_cmd_only") is True, "未知（旧进程）键也能落盘，不会被静默丢弃")
check(_raw.get("some_future_key") == 1, "任意新键都能落盘，等重启后由新代码接管")
check(_raw.get("group_at_only") is False, "落盘不会把已有配置改掉")

print("ALL PASS" if failures == 0 else f"{failures} FAILED")
sys.exit(0 if failures == 0 else 1)