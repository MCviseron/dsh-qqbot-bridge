"""单实例护栏 + 判活：端口互斥 / 僵尸 pid / 幽灵清理 / _kill_tree 回报（不连 QQ/DSH）。"""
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

# 1b) 抢不到时最多等 wait_s 就放弃；别人释放后能拿到
check(bot_main._claim_singleton(39164, "test-b", wait_s=0.2) is True, "端口空着时立刻能拿到")

# 2) 端口/常量登记齐全
check(bot_main.BOT_SINGLETON_PORT == 39063, "bot 子进程用 39063")
check(bot_main.SUPERVISOR_SINGLETON_PORT == 39064, "supervisor 用 39064")

# 3) 工具存在
check(hasattr(bot_main, "_read_pid") and hasattr(bot_main, "_kill_tree"), "存在 pid 读取与进程树清理工具")

# 4) 判活：不存在的 pid 一定是 False；自己一定是 True
check(bot_main._alive(999999) is False, "不存在的 pid 判为不在")
check(bot_main._alive(os.getpid()) is True, "当前进程判为活着")

# 5) 幽灵实例扫描：返回列表、不把自己算进去、能认出占着 39063 的那个进程
stray = bot_main._stray_bot_processes(bot_main.ROOT)
check(isinstance(stray, list), "幽灵实例扫描返回列表（不抛异常）")
check(os.getpid() not in stray, "幽灵实例扫描不会把当前进程算成幽灵")
owner = bot_main._port_owner(bot_main.BOT_SINGLETON_PORT)
check(isinstance(owner, int) and owner >= 0, "_port_owner 返回整数")

# 6) _kill_tree 返回 bool：杀不存在的 pid 算成功（已消失）
check(bot_main._kill_tree(999999) is True, "_kill_tree 对已不存在的进程返回 True")

print("ALL PASS" if failures == 0 else f"{failures} FAILED")
sys.exit(0 if failures == 0 else 1)