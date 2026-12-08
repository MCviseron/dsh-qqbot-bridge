"""Dashboard range aggregation + per-group judge sums (0.6.1 fixes).

#1 开口率 0: judge archive must be summed over the selected range (and flushed
   periodically by the bot). #2 ranges: every range must return data from archive+live.
"""
import json, sys, tempfile, time
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
import panel

def write_minute(folder, t, **kv):
    day = time.strftime("%Y-%m-%d", time.localtime(t))
    folder.mkdir(parents=True, exist_ok=True)
    with (folder / f"{day}.jsonl").open("a", encoding="utf-8") as f:
        f.write(json.dumps({"minute": int(t), **kv}) + "\n")

def main():
    failures = 0
    def check(c, l):
        nonlocal failures
        print(("ok   " if c else "FAIL ") + l)
        if not c: failures += 1
    tmp = Path(tempfile.mkdtemp())
    md = tmp / "metrics"; jd = md / "judge"
    now = time.time()
    # global per-minute activity spread across ranges
    for t in (now - 60, now - 2 * 3600, now - 5 * 3600, now - 2 * 86400, now - 6 * 86400):
        write_minute(md, int(t // 60) * 60, c2c_msgs=1, group_msgs=2, judge_calls=1, judge_spoke=1)
    # per-group judge minutes
    write_minute(jd, int((now - 120) // 60) * 60, conv="group:A", calls=3, spoke=1)
    write_minute(jd, int((now - 2 * 3600) // 60) * 60, conv="group:B", calls=2, spoke=0)
    live = {str(int((now - 30) // 60) * 60): {"c2c_msgs": 1, "judge_calls": 1, "judge_spoke": 1}}

    for rg in ("1h", "3h", "12h", "today", "3d", "7d", "all"):
        s = panel._range_stats(md, jd, live, rg, now, 30)
        check(len(s["series"]) > 0, f"range {rg} returns data")
    s1 = panel._range_stats(md, jd, live, "1h", now, 30)
    check(s1["judge_range"]["calls"] >= 3, "1h judge calls includes group A")
    check(s1["judge_groups"].get("group:A", {}).get("calls") == 3, "group A 1h calls=3")
    check("group:B" not in s1["judge_groups"], "group B (2h ago) excluded from 1h")
    s3 = panel._range_stats(md, jd, live, "3h", now, 30)
    check(s3["judge_range"]["calls"] == 5, "3h judge calls = A3 + B2")
    check(s3["judge_groups"]["group:B"]["calls"] == 2, "group B present in 3h")
    # old key alias still works
    check(panel._range_stats(md, jd, live, "hour", now, 30)["range"] == "1h", "hour alias -> 1h")
    # retention boundary for all
    write_minute(md, int((now - 40 * 86400) // 60) * 60, c2c_msgs=99)
    sa = panel._range_stats(md, jd, live, "all", now, 30)
    check(all(p.get("c2c_msgs", 0) != 99 for p in sa["series"]), "all respects keep_days=30")
    print("ALL PASS" if failures == 0 else f"{failures} FAILED")
    return 0 if failures == 0 else 1

sys.exit(main())