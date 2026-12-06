# -*- coding: utf-8 -*-
"""
生成演示账本（日期相对"今天"），由 灌演示数据.bat 调用。

为什么不用固定日期的示例文件：
    账本里的日期一旦写死（比如都是 2026-11），评审在下个月打开程序时，
    "本月"就会是空的一个月，查账显示 0 元、超支告警也不出现。
    这里按运行当天生成，保证任何时候都"本月有数据、且有超支"。

用法：
    python tools/gen_demo_data.py
"""
import calendar
import random
import sys
from datetime import date, timedelta
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = BASE_DIR / "data"
DATA_TXT = DATA_DIR / "data.txt"
BUDGET_TXT = DATA_DIR / "budget.txt"

# 固定随机种子：每次生成的结构、金额都一样，方便复现
random.seed(2026_11_27)

# 各分类的金额范围（元）和出现权重：餐饮高频，购物娱乐偶发
RANGES = {
    "餐饮": (15, 45),
    "交通": (3, 30),
    "购物": (50, 260),
    "娱乐": (40, 150),
    "其他": (20, 120),
}
WEIGHTS = {"餐饮": 10, "交通": 5, "购物": 2, "娱乐": 2, "其他": 1}
CATS = list(RANGES)


def month_start(day, back=0):
    """back 个月前的 1 号"""
    year, month = day.year, day.month - back
    while month <= 0:
        month += 12
        year -= 1
    return date(year, month, 1)


def month_end(day, back=0):
    """back 个月前的最后一天"""
    start = month_start(day, back)
    last = calendar.monthrange(start.year, start.month)[1]
    return date(start.year, start.month, last)


def gen(start, end, count):
    """在 [start, end] 里随机生成 count 条记录"""
    span = max((end - start).days, 0)
    rows = []
    for _ in range(count):
        day = start + timedelta(days=random.randint(0, span))
        cat = random.choices(CATS, [WEIGHTS[c] for c in CATS])[0]
        low, high = RANGES[cat]
        rows.append((day, cat, round(random.uniform(low, high), 2)))
    return rows


def ensure_coverage(rows, start, end):
    """
    保证某个月里 5 个分类都至少有一条记录。
    随机生成可能漏掉权重低的分类（比如「其他」），
    饼图就会少一个扇形，演示时看着像功能不全。
    """
    limit = min(end, date.today())          # 不能补到未来，否则本月统计看不到
    present = {c for d, c, _a in rows if start <= d <= limit}
    span = max((limit - start).days, 1)
    for cat in CATS:
        if cat in present:
            continue
        low, high = RANGES[cat]
        day = start + timedelta(days=random.randint(0, span))
        rows.append((day, cat, round(random.uniform(low, high), 2)))


def main():
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    today = date.today()
    rows = []
    rows += gen(month_start(today, 2), month_end(today, 2), 16)   # 上上个月
    rows += gen(month_start(today, 1), month_end(today, 1), 18)   # 上个月
    rows += gen(month_start(today), today, 24)                    # 本月

    # 几笔特殊的：大额支出、极端小数，用来看饼图和精度
    rows.append((month_start(today), "购物", 699.00))
    rows.append((today, "娱乐", 168.00))
    rows.append((today, "餐饮", 0.01))
    rows.append((month_end(today, 1), "餐饮", 0.01))

    # 每月补齐缺失的分类，保证饼图有 5 个扇形
    for offset in (2, 1, 0):
        ensure_coverage(rows, month_start(today, offset), month_end(today, offset))

    rows.sort(key=lambda item: (item[0], item[1]))

    DATA_DIR.mkdir(parents=True, exist_ok=True)

    if DATA_TXT.exists():
        (DATA_DIR / "data.txt.bak").write_bytes(DATA_TXT.read_bytes())
        print("[NOTE] 原有账本已备份为 data/data.txt.bak")

    lines = ["%s,%s,%.2f" % (day.isoformat(), cat, amount) for day, cat, amount in rows]
    DATA_TXT.write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")

    # 预算设成本月实际花费的 80%，保证一定触发超支告警，
    # 而且数字看起来是"人设的"（取整到十位）
    this_month = sum(a for d, _c, a in rows if d.year == today.year and d.month == today.month)
    budget = max(int(this_month * 0.8 // 10 * 10), 10)
    BUDGET_TXT.write_text("%d\n" % budget, encoding="utf-8", newline="\n")

    last_month = sum(
        a for d, _c, a in rows
        if (d.year, d.month) == (month_start(today, 1).year, month_start(today, 1).month)
    )

    print()
    print("  演示数据已生成：%d 条" % len(rows))
    print("  本月（%d 年 %d 月）合计 %.2f 元" % (today.year, today.month, this_month))
    print("  上月合计 %.2f 元" % last_month)
    print("  本月预算设为 %d 元 → 会超支 %.2f 元（触发红色告警）" % (budget, this_month - budget))
    print()
    print("  账本条数分布：")
    for offset, label in ((2, "上上个月"), (1, "上个月"), (0, "本月")):
        start = month_start(today, offset)
        count = sum(1 for d, _c, _a in rows if (d.year, d.month) == (start.year, start.month))
        print("    %s %d-%02d   %d 条" % (label, start.year, start.month, count))

    # 同步重建 SQLite 数据库。
    # 账本采用"文本 + 数据库"双写：正常记账由 append_record() 同时写两处，
    # 但本脚本是直接覆写 data.txt，不会经过 append_record，
    # 所以必须在这里显式重建数据库，否则饼图与报表会读到旧数据。
    try:
        sys.path.insert(0, str(BASE_DIR))
        import store
        synced = store.import_from_txt(force=True)
        print()
        print("  已同步 %d 条记录到 data/ledger.db（饼图与报表从这里取数）" % synced)
    except Exception as exc:                 # noqa: BLE001
        print()
        print("  [警告] 同步数据库失败（不影响记账）：%s" % exc)
    return 0


if __name__ == "__main__":
    sys.exit(main())
