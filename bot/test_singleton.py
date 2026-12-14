"""单实例护栏：端口互斥 + 孤儿 watchdog 的纯逻辑检查（不连 QQ/DSH）。"""
import os, tempfile as _tempfile
os.environ.setdefault("DSH_QQBOT_STATE_DIR", _tempfile.mkdtemp(prefix="qqbot-test-"))
import sys
from pathlib import Path
sys.path.insert(0, str(Path(".").resolve()))

import main as bot_main

failures = 0
def check(cond, label):
    global failures
    print(("ok   " if cond else "FAIL ") + label)
    failures += 0 if cond else 1

# 1) 端口互斥：第一个能抢到，第二个（另一个"实例"）抢不到
port = 39163
first = bot_main._claim_singleton(port, "test-a")
check(first is True, "第一个实例拿到互斥端口")
import socket
sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
try:
    if os.name == "nt":
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
    sock.bind(("127.0.0.1", port))
    second = True
except OSError:
    second = False
finally:
    sock.close()
check(second is False, "第二个实例抢不到同一个端口（因此会退出，不会重复回消息）")

# 2) 端口/常量登记齐全
check(bot_main.BOT_SINGLETON_PORT == 39063, "bot 子进程用 39063")
check(bot_main.SUPERVISOR_SINGLETON_PORT == 39064, "supervisor 用 39064")

# 3) 孤儿 watchdog 依据 pid 文件判定（父被换掉后自己退出）
check(hasattr(bot_main, "_read_pid") and hasattr(bot_main, "_kill_tree"), "存在 pid 读取与进程树清理工具")


# 4) 幽灵实例扫描：只认「本目录 + main.py + --run」，且不会把当前进程算进去
stray = bot_main._stray_bot_processes(bot_main.ROOT)
check(isinstance(stray, list), "幽灵实例扫描返回列表（不抛异常）")
check(os.getpid() not in stray, "幽灵实例扫描不会把当前进程算成幽灵")

print("ALL PASS" if failures == 0 else f"{failures} FAILED")
sys.exit(0 if failures == 0 else 1)