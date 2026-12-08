"""Per-group per-minute judge archive feeds the dashboard range/group view.
It must live in state/metrics/judge/<day>.jsonl and never touch metrics.json."""
import asyncio, json, sys, tempfile, time
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
import main as m

class RT:
    def get_float(self, k, d=0.0): return d
    def get_int(self, k, d=0): return d
    def get_bool(self, k, d=True): return d
    def get_str(self, k, d=""): return d

async def main():
    failures = 0
    def check(c, l):
        nonlocal failures
        print(("ok   " if c else "FAIL ") + l)
        if not c: failures += 1
    tmp = Path(tempfile.mkdtemp())
    m.JUDGE_DAILY_FILE = tmp / "judge_daily.json"
    m.JUDGE_SERIES_DIR = tmp / "metrics" / "judge"
    m.METRICS_FILE = tmp / "metrics.json"
    bot = m.DSHBot.__new__(m.DSHBot); bot.rt = RT()
    bot._bump_judge_daily("group:A", "calls")
    bot._bump_judge_daily("group:A", "spoke")
    bot._bump_judge_daily("group:B", "calls")
    # force the current minute to be "completed" so it archives
    bot._archive_judge(time.time() + 120)
    files = list(m.JUDGE_SERIES_DIR.glob("*.jsonl"))
    check(len(files) == 1, "one per-day judge file written")
    rows = [json.loads(l) for l in files[0].read_text(encoding="utf-8").splitlines() if l.strip()]
    a = [r for r in rows if r["conv"] == "group:A"]
    b = [r for r in rows if r["conv"] == "group:B"]
    check(a and a[0]["calls"] == 1 and a[0]["spoke"] == 1, "group A minute row calls=1 spoke=1")
    check(b and b[0]["calls"] == 1 and b[0]["spoke"] == 0, "group B independent")
    check(not m.METRICS_FILE.exists(), "metrics.json untouched")
    print("ALL PASS" if failures == 0 else f"{failures} FAILED")
    return 0 if failures == 0 else 1

sys.exit(asyncio.run(main()))