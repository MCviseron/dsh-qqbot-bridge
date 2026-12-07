"""Offline regression for /截图 <序号>: -List has no CAPTURED contract.

The old code ran -List through _run_capture (which only returns ok=True on a
CAPTURED line). -List never prints CAPTURED, so ok was always False and
_window_title_by_index always returned None -> "/截图 N" always failed.
"""
import asyncio, sys, tempfile
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
import main as m

LISTING = "\n".join(f"{1000+i}\t窗口标题{i}" for i in range(1, 12))

class Stub:
    def __init__(self, listing=LISTING):
        self.listing = listing
        self.capture_args = None
    async def _capture_run(self, args, out=None):
        assert args == ["-List"], args
        return True, self.listing, ""
    async def _run_capture(self, args, out=None):
        self.capture_args = args
        return True, "C:\\shots\\x.png"

# borrow the real implementations under test
Stub._list_windows = m.DSHBot._list_windows
Stub._window_title_by_index = m.DSHBot._window_title_by_index
Stub.capture_shot = m.DSHBot.capture_shot

async def main():
    failures = 0
    def check(cond, label):
        nonlocal failures
        print(("ok   " if cond else "FAIL ") + label)
        if not cond: failures += 1

    s = Stub()
    titles = await s._list_windows()
    check(len(titles) == 11, "list returns all 11 full titles")
    check(titles[1] == "窗口标题2", "2nd title is full (not truncated)")
    check(await s._window_title_by_index(2) == "窗口标题2", "index 2 resolves to full title")
    for bad in (0, 12, -1):
        check(await s._window_title_by_index(bad) is None, f"index {bad} -> None")

    long_titles = [f"非常长的窗口标题编号{i}_" + "x"*40 for i in range(1, 9)]
    long_listing = "\n".join(f"{2000+i}\t{t}" for i, t in enumerate(long_titles, 1))
    s2 = Stub(long_listing)
    lt = await s2._list_windows()
    check(len(lt) == 8 and lt[-1] == long_titles[-1], "long listing (>300 chars) not truncated")
    check(await s2._window_title_by_index(8) == long_titles[-1], "last long title resolves fully")

    m.SHOT_DIR = Path(tempfile.mkdtemp())
    s3 = Stub()
    ok, _detail = await s3.capture_shot("2")
    check(ok and s3.capture_args == ["-Title", "窗口标题2"], "capture_shot(2) uses -Title with full title")

    print("ALL PASS" if failures == 0 else f"{failures} FAILED")
    return 0 if failures == 0 else 1

sys.exit(asyncio.run(main()))