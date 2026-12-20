"""Tolerant [[join:N]] parsing/cleanup: malformed closers must never leak to QQ."""
import sys
from pathlib import Path
sys.path.insert(0, str(Path('.').resolve()))
import main as M  # noqa: E402


def main():
    failures = 0
    cases = [
        ('[[join:2]]', 2),
        ('[[join: 2)]]', 2),
        ('[[join:2)]', 2),
        ('[[join：2）]]', 2),
        ('[[join 2]]', 2),
        ('[[join:2]', 2),
        ('[[join:2))]]', 2),
        ('[[JOIN: 0 ]]', 0),
    ]
    for raw, score in cases:
        match = M.JOIN_MARK_RE.search(raw)
        ok = match is not None and int(match.group(1)) == score
        print(('ok   ' if ok else 'FAIL ') + f'解析 {raw} -> {score}')
        failures += 0 if ok else 1

    clean_cases = [
        ('[[join:2)]]' + chr(10) + '你好', '你好'),
        ('[[join: 2)]' + chr(10) + '你好', '你好'),
        ('[[join：2）]]' + chr(10) + '你好', '你好'),
        ('[[join:2]]' + chr(10) + '第二行', '第二行'),
        ('[[join:2' + chr(10) + '缺括号也要藏', '缺括号也要藏'),
        ('看正文 [[join:2)]] 后面', '看正文  后面'),
    ]
    for raw, expected in clean_cases:
        out = M.clean_marks(raw).strip()
        ok = out == expected and '[[join' not in out
        print(('ok   ' if ok else 'FAIL ') + f'清洗 {raw!r} -> {out!r}')
        failures += 0 if ok else 1

    normal = '正常聊天提到 join 不是标记 [[not_a_mark]]'
    ok = M.clean_marks(normal) == normal and M.JOIN_MARK_RE.search(normal) is None
    print(('ok   ' if ok else 'FAIL ') + '普通文本不被误删')
    failures += 0 if ok else 1

    bad = '[[join:5]]'
    ok = M.JOIN_MARK_RE.search(bad) is None
    print(('ok   ' if ok else 'FAIL ') + '越界分数不匹配')
    failures += 0 if ok else 1

    print('ALL PASS' if failures == 0 else f'{failures} FAILED')
    return 0 if failures == 0 else 1


if __name__ == '__main__':
    sys.exit(main())