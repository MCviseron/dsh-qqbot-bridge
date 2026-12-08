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
    # pin to a fixed second inside the current minute so bucket boundaries never race
    now = float(int(time.time() // 60) * 60 + 30)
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
    # dense zero-filled axis for every range: no gaps, full window, base keys present
    base = set(("c2c_msgs", "group_msgs", "judge_calls", "judge_spoke", "streams"))
    for rg in ("1h", "3h", "12h", "1d", "3d", "7d", "all"):
        s = panel._range_stats(md, jd, live, rg, now, 30)
        step = s["step"]
        current = int(now // step) * step
        expected = (current - s["start"]) // step + 1
        dense = len(s["series"]) == expected
        filled = all(base <= set(p.keys()) for p in s["series"])
        check(dense and filled, f"{rg} dense zero-filled axis ({len(s['series'])} pts)")
    s1 = panel._range_stats(md, jd, live, "1h", now, 30)
    check(s1["judge_range"]["calls"] == sum(p.get("judge_calls", 0) for p in s1["series"]) and s1["judge_range"]["calls"] >= 1, "1h all-group judge_calls equals chart sum (from global)")
    check(s1["judge_groups"].get("A", {}).get("calls") == 3, "group A 1h calls=3 (raw openid key)")
    check("B" not in s1["judge_groups"], "group B (2h ago) excluded from 1h")
    s3 = panel._range_stats(md, jd, live, "3h", now, 30)
    check(s3["judge_range"]["calls"] == sum(p.get("judge_calls", 0) for p in s3["series"]) and s3["judge_range"]["calls"] >= 2, "3h all-group judge_calls equals chart sum")
    check(s3["judge_groups"]["B"]["calls"] == 2, "group B present in 3h (raw openid key)")
    # old key alias still works
    check(panel._range_stats(md, jd, live, "hour", now, 30)["range"] == "1h", "hour alias -> 1h")
    # retention boundary for all
    write_minute(md, int((now - 40 * 86400) // 60) * 60, c2c_msgs=99)
    sa = panel._range_stats(md, jd, live, "all", now, 30)
    check(all(p.get("c2c_msgs", 0) != 99 for p in sa["series"]), "all respects keep_days=30")
    # dedupe: same minute in archive AND live must count once; all-group judge from global
    md2 = tmp / "m2"; jd2 = md2 / "judge"
    t0 = int((now - 60) // 60) * 60
    write_minute(md2, t0, c2c_msgs=5, judge_calls=2, judge_spoke=1)
    live2 = {str(t0): {"c2c_msgs": 5, "judge_calls": 2, "judge_spoke": 1},
             str(int((now - 10) // 60) * 60): {"c2c_msgs": 1}}
    sd = panel._range_stats(md2, jd2, live2, "1h", now, 30)
    check(sum(p.get("c2c_msgs", 0) for p in sd["series"]) == 6, "archive+live same minute not double counted (5+1)")
    check(sd["judge_range"]["calls"] == 2 and sd["judge_range"]["spoke"] == 1, "all-group judge_rate from global archive even when judge dir empty")
    # today includes recent live minute and archived today minutes, no dup
    st = panel._range_stats(md2, jd2, live2, "today", now, 30)
    check(sum(p.get("c2c_msgs", 0) for p in st["series"]) >= 5, "today includes archived+live activity")
    # per-group key normalized to raw openid (matches dropdown/group_names)
    md3 = tmp / "m3"; jd3 = tmp / "j3"
    write_minute(jd3, int((now - 60) // 60) * 60, conv="group:G1", calls=4, spoke=2)
    sg = panel._range_stats(md3, jd3, {}, "1d", now, 30)
    check(sg["judge_groups"].get("G1", {}).get("calls") == 4, "judge_groups keyed by raw openid (selecting the group works)")
    # rolling 1d excludes activity older than 24h
    md4 = tmp / "m4"
    write_minute(md4, int((now - 2 * 86400) // 60) * 60, c2c_msgs=7)
    write_minute(md4, int((now - 60) // 60) * 60, c2c_msgs=1)
    s1d = panel._range_stats(md4, tmp / "none", {}, "1d", now, 30)
    check(all(p.get("c2c_msgs", 0) != 7 for p in s1d["series"]), "1d is rolling 24h (excludes 2d ago)")
    check(panel._range_stats(md4, tmp / "none", {}, "today", now, 30)["range"] == "1d", "today alias -> 1d")
    print("ALL PASS" if failures == 0 else f"{failures} FAILED")
    return 0 if failures == 0 else 1

sys.exit(main())