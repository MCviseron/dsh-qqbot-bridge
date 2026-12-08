"""panel must freeze its code version at import so a stale supervisor is detectable."""
import importlib, sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
import panel
marker = Path(panel.__file__).resolve().parent / ".bridge-version"
old = marker.read_text(encoding="utf-8") if marker.exists() else None
failures = 0
def check(c, l):
    global failures
    print(("ok   " if c else "FAIL ") + l)
    if not c: failures += 1
try:
    marker.write_text("7.7.7\n", encoding="utf-8")
    importlib.reload(panel)
    check(panel.CODE_VERSION == "7.7.7", "CODE_VERSION frozen from marker at import")
    marker.write_text("8.8.8\n", encoding="utf-8")
    check(panel.CODE_VERSION == "7.7.7", "already-loaded process keeps its start version (stale detectable)")
finally:
    if old is None: marker.unlink(missing_ok=True)
    else: marker.write_text(old, encoding="utf-8")
    importlib.reload(panel)
print("ALL PASS" if failures == 0 else f"{failures} FAILED")
sys.exit(0 if failures == 0 else 1)