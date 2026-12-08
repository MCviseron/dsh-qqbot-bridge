"""Prompt judge stats must be per-group AND per-day; dashboard metrics stay global.

The old line read global cumulative _metrics but claimed "今天/这个群".
Now a separate judge_daily.json holds per-conv per-day counters; metrics.json
(the dashboard source) is never written by this path.
"""
import asyncio, json, sys, tempfile, time
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
import main as m

class RT:
    def get_float(self, key, default=0.0): return default
    def get_int(self, key, default=0): return default
    def get_bool(self, key, default=True): return default
    def get_str(self, key, default=""): return default

def make_bot():
    bot = m.DSHBot.__new__(m.DSHBot)
    bot.rt = RT()
    return bot

async def main():
    failures = 0
    def check(cond, label):
        nonlocal failures
        print(("ok   " if cond else "FAIL ") + label)
        if not cond: failures += 1

    tmp = Path(tempfile.mkdtemp())
    m.JUDGE_DAILY_FILE = tmp / "judge_daily.json"
    m.METRICS_FILE = tmp / "metrics.json"

    bot = make_bot()
    for _ in range(4): bot._bump_judge_daily("group:A", "calls")
    bot._bump_judge_daily("group:A", "spoke")
    for _ in range(9): bot._bump_judge_daily("group:B", "calls")

    lineA = bot._judge_stats_line("group:A")
    check("判断 4 次、开口 1 次" in lineA, "group A today = 4 calls / 1 spoke")
    check("25%" in lineA, "group A ratio 25%")
    lineB = bot._judge_stats_line("group:B")
    check("判断 9 次、开口 0 次" in lineB, "group B independent (9/0)")

    # dashboard source untouched by the daily path
    check(not m.METRICS_FILE.exists(), "metrics.json (dashboard) not written by daily path")
    check(m.JUDGE_DAILY_FILE.exists(), "judge_daily.json persisted")

    # survives restart within same day
    bot2 = make_bot()
    check("判断 4 次" in bot2._judge_stats_line("group:A"), "same-day restart keeps tally")

    # day rollover resets: age the persisted file, then a fresh process loads it
    m.JUDGE_DAILY_FILE.write_text(json.dumps({"day": "2000-01-01", "convs": {"group:A": {"calls": 4, "spoke": 1}}}), encoding="utf-8")
    bot3 = make_bot()
    check("判断 0 次" in bot3._judge_stats_line("group:A"), "new day resets to 0")

    print("ALL PASS" if failures == 0 else f"{failures} FAILED")
    return 0 if failures == 0 else 1

sys.exit(asyncio.run(main()))