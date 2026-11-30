# -*- coding: utf-8 -*-
"""
账本报表（纯 SQL 查询）

用法：
    python tools/report.py            # 近 6 个月对比 + 本月分类占比 + 最近 10 条
    python tools/report.py --import   # 先用 data/data.txt 重建数据库，再出报表

数据库：data/ledger.db（表 records：date / category / amount）
"""
import sys
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE_DIR))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

import store  # noqa: E402


def line(width=58):
    print("-" * width)


def main():
    if "--import" in sys.argv:
        n = store.import_from_txt(force=True)
        print("已从 data/data.txt 重建数据库，导入 %d 条" % n)
        print()

    total_count = store.count()
    if total_count <= 0:
        print("数据库里还没有记录。先记账，或执行：python tools/report.py --import")
        return 1

    print("数据库：data/ledger.db    共 %d 条记录" % total_count)

    # ── 近 6 个月按月对比
    print()
    line()
    print("近 6 个月支出对比")
    line()
    monthly = store.monthly_stats(6)
    peak = max((t for _m, t, _n in monthly), default=1) or 1
    for month, total, n in monthly:
        bar = "#" * max(1, int(total / peak * 32))
        print("  %s  %9.2f 元  %2d 笔  %s" % (month, total, n, bar))

    # ── 本月分类占比
    today = __import__("datetime").date.today()
    start = today.replace(day=1).isoformat()
    month_total, rows = store.totals(start, today.isoformat())
    print()
    line()
    print("本月（%s）分类占比" % today.strftime("%Y-%m"))
    line()
    if not rows:
        print("  本月还没有记录")
    else:
        for category, amount in rows:
            share = amount / month_total * 100 if month_total else 0
            print("  %-4s %9.2f 元  %5.1f%%" % (category, amount, share))
        print("  %-4s %9.2f 元" % ("合计", month_total))

    # ── 最近 10 条
    print()
    line()
    print("最近 10 条记录（SQL：ORDER BY date DESC, id DESC LIMIT 10）")
    line()
    try:
        with store._connect() as conn:
            recent = conn.execute(
                "SELECT date, category, amount FROM records "
                "ORDER BY date DESC, id DESC LIMIT 10"
            ).fetchall()
        for day, category, amount in recent:
            print("  %s  %-4s %8.2f" % (day, category, amount))
    except Exception as exc:                  # noqa: BLE001
        print("  查询失败：%s" % exc)

    print()
    line()
    print("以上统计全部由 SQL 聚合得出（GROUP BY / SUM / substr 按月分组）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
