"""截图/列窗口调用 PowerShell 时不得弹出控制台窗口（否则全屏截图会把自己拍进去）。"""
import asyncio, sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
import main as m

failures = 0
def check(c, l):
    global failures
    print(("ok   " if c else "FAIL ") + l)
    if not c: failures += 1

captured = {}

async def fake_exec(*args, **kwargs):
    captured["args"] = args
    captured["kwargs"] = kwargs
    class P:
        returncode = 0
        async def communicate(self):
            return (b"CAPTURED C:/x.png\n", b"")
    return P()

bot = m.DSHBot.__new__(m.DSHBot)
orig = asyncio.create_subprocess_exec
asyncio.create_subprocess_exec = fake_exec
try:
    ok, path = asyncio.run(bot._run_capture(["-FullScreen"], "C:/x.png"))
finally:
    asyncio.create_subprocess_exec = orig

check(ok and path == "C:/x.png", "capture 解析 CAPTURED 路径")
flags = captured.get("kwargs", {}).get("creationflags")
check(flags == m._NO_WINDOW, "截图子进程带 CREATE_NO_WINDOW（实际 %r）" % (flags,))
print("ALL PASS" if failures == 0 else "%d FAILED" % failures)
sys.exit(0 if failures == 0 else 1)
