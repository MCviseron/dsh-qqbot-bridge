"""单实例护栏 + 判活：端口互斥 / 僵尸 pid / 幽灵清理 / _kill_tree 回报（不连 QQ/DSH）。"""
import os, time, tempfile as _tempfile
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

# 7) 启动器存根：child.pid 若写着父存根 pid，不算「别的实例」；真正的活进程才算
import subprocess as _sp
check(bot_main._is_foreign_instance(None) is False, "空 pid 不算已有实例")
check(bot_main._is_foreign_instance(os.getpid()) is False, "自己的 pid 不算已有实例")
check(bot_main._is_foreign_instance(os.getppid()) is False, "父进程（venv 启动器存根）不算已有实例")
check(bot_main._is_foreign_instance(999999) is False, "已退出的 pid 不算已有实例")
sleeper = _sp.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
try:
    check(bot_main._is_foreign_instance(sleeper.pid) is True, "另一个活着的进程仍会被判为已有实例（单实例闸门不放松）")
finally:
    sleeper.kill()
    sleeper.wait()

# 8) venv 存根的真正子进程识别（Windows 专属）：Popen().pid 是存根，_launcher_child_pid 取到解释器
if os.name == "nt":
    import shutil as _shutil
    venv_dir = Path(_tempfile.mkdtemp(prefix="qqbot-venv-"))
    venv_exe = venv_dir / "Scripts" / "python.exe"
    try:
        made = _sp.run([sys.executable, "-m", "venv", "--without-pip", str(venv_dir)], capture_output=True, timeout=120)
        check(made.returncode == 0 and venv_exe.exists(), "临时 venv 建好（--without-pip）")
        check(bot_main._python_is_venv_stub(str(venv_exe)) is True, "venv 里的 python.exe 被认作启动器存根")
        check(bot_main._python_is_venv_stub(sys.executable) is False or "venv" in sys.executable.lower(),
              "基础解释器（非 venv）不被当作存根")
        pidfile = venv_dir / "inner.pid"
        script = venv_dir / "inner.py"
        script.write_text(
            "import os,pathlib,sys,time\n"
            "pathlib.Path(sys.argv[1]).write_text(str(os.getpid()))\n"
            "time.sleep(30)\n", encoding="utf-8")
        p = _sp.Popen([str(venv_exe), "-u", str(script), str(pidfile)])
        try:
            for _ in range(100):
                if pidfile.exists() and pidfile.read_text().strip().isdigit():
                    break
                time.sleep(0.1)
            inner = int(pidfile.read_text().strip())
            found = bot_main._launcher_child_pid(p.pid, str(venv_exe))
            check(inner != p.pid, "venv 存根 pid 与真正解释器 pid 不同（问题前提成立）")
            check(found == inner, f"_launcher_child_pid 取到真正解释器 pid（存根 {p.pid} → 解释器 {inner}）")
            # 站在真正解释器（inner）的视角看：child.pid 里是父存根的 pid，不算已有实例
            check(bot_main._is_foreign_instance(p.pid, self_pid=inner, parent_pid=p.pid) is False,
                  "child 视角：child.pid=父存根 pid 不是「别的实例」（不再 already running 自杀）")
            check(bot_main._is_foreign_instance(p.pid, self_pid=999999, parent_pid=888888) is True,
                  "（对照）别处活着的存根 pid 仍被视为实例")
        finally:
            _sp.run(["taskkill", "/PID", str(p.pid), "/T", "/F"], capture_output=True)
            p.wait(timeout=10)
    finally:
        _shutil.rmtree(venv_dir, ignore_errors=True)

print("ALL PASS" if failures == 0 else f"{failures} FAILED")
sys.exit(0 if failures == 0 else 1)