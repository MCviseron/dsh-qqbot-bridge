"""DSH lifecycle: --start forces desired_running on and clears the stop flag."""
import os as _os, tempfile as _tempfile
_os.environ.setdefault("DSH_QQBOT_STATE_DIR", _tempfile.mkdtemp(prefix="qqbot-test-"))
import sys, tempfile
from pathlib import Path
sys.path.insert(0, str(Path('.').resolve()))
import main as M  # noqa: E402
import runtime_config as RC  # noqa: E402


def check(name, ok, extra=""):
    print(("ok   " if ok else "FAIL ") + name + (f" {extra}" if extra else ""))
    return 0 if ok else 1


def main():
    failures = 0
    tmp = Path(tempfile.mkdtemp(prefix="qqbot-lifecycle-"))
    config = tmp / "config.json"
    original_runtime = RC.RuntimeConfig
    original_supervise = M.supervise
    original_argv = list(sys.argv)

    class TempRuntimeConfig(original_runtime):
        def __init__(self, path=config):
            super().__init__(path)

    RC.RuntimeConfig = TempRuntimeConfig
    M.supervise = lambda: 77
    try:
        M.STATE_DIR.mkdir(parents=True, exist_ok=True)
        RC.RuntimeConfig().update({"desired_running": False})
        M.STOP_FLAG.write_text("stop", encoding="utf-8")
        failures += check("--start 强制 desired_running=true", M.request_start() == 77 and RC.RuntimeConfig().get_bool("desired_running") is True)
        failures += check("--start 清掉 stop.flag", not M.STOP_FLAG.exists())

        RC.RuntimeConfig().update({"desired_running": False})
        M.STOP_FLAG.write_text("stop", encoding="utf-8")
        sys.argv = ["main.py", "--start"]
        failures += check("CLI --start 走 request_start", M.main() == 77 and RC.RuntimeConfig().get_bool("desired_running") is True)
        failures += check("CLI --start 同样清 stop.flag", not M.STOP_FLAG.exists())
    finally:
        RC.RuntimeConfig = original_runtime
        M.supervise = original_supervise
        sys.argv = original_argv
    print("ALL PASS" if failures == 0 else f"{failures} FAILED")
    return 0 if failures == 0 else 1


if __name__ == "__main__":
    sys.exit(main())