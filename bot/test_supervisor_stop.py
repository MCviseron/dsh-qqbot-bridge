"""Regression: stopping the bot leaves the supervisor status readable (child=None)."""
import os as _os, tempfile as _tempfile
_os.environ.setdefault("DSH_QQBOT_STATE_DIR", _tempfile.mkdtemp(prefix="qqbot-test-"))
import sys
from pathlib import Path
sys.path.insert(0, str(Path('.').resolve()))
from main import _shown_child_pid  # noqa: E402


def check(name, ok, extra=""):
    print(("ok   " if ok else "FAIL ") + name + (f" {extra}" if extra else ""))
    return 0 if ok else 1


class Child:
    def __init__(self, pid):
        self.pid = pid

    def poll(self):
        return None


def main():
    failures = 0
    # 面板点「关闭（不拉起）」后的状态：kill_child 把 child 置为 None、child_pid=0。
    failures += check("停止后 child=None 时 status 不再崩溃", _shown_child_pid(None, False, 0, 0, False) == 0)
    failures += check("未运行时对外 pid 恒为 0", _shown_child_pid(None, False, 4321, 1234, False) == 0)
    failures += check("运行中的真实 child 仍能给出 pid", _shown_child_pid(Child(4242), True, 0, 0, False) == 4242)
    failures += check("venv 存根场景不采用 child.pid", _shown_child_pid(Child(4242), True, 0, 0, True) == 0)
    failures += check("child=None 即使 running=True 也不抛异常", _shown_child_pid(None, True, 0, 0, False) == 0)
    print("ALL PASS" if failures == 0 else f"{failures} FAILED")
    return 0 if failures == 0 else 1


if __name__ == "__main__":
    sys.exit(main())