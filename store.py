# -*- coding: utf-8 -*-
"""
持久化层：SQLite 数据库（data/ledger.db）

设计说明
--------
账本采用"双写"：
    data/data.txt   ← CSV 快照，供 C 模块按行读取（跨语言文本协议，保持不变）
    data/ledger.db  ← SQLite 数据库，带索引，供报表与 SQL 查询

为什么要两条：
    · C 模块直接连数据库需要链接 sqlite3 库，构建复杂度显著上升；
    · 但文本文件没有索引，数据量变大后查询会退化为全表扫描。
    因此用"数据库做主存储 + 文本做模块间接口"，两边由同一个写入函数同步，
    并在启动时用文本快照补齐数据库，避免历史数据丢失。

所有函数在数据库不可用时都返回安全值，不抛异常、不影响主流程。
"""
import sqlite3
import sys
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "data"
DATA_TXT = DATA_DIR / "data.txt"
DB_PATH = DATA_DIR / "ledger.db"

SCHEMA = """
CREATE TABLE IF NOT EXISTS records (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    date       TEXT    NOT NULL,
    category   TEXT    NOT NULL,
    amount     REAL    NOT NULL,
    created_at TEXT    DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS idx_records_date ON records(date);
CREATE INDEX IF NOT EXISTS idx_records_category ON records(category);
"""


def _connect():
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(DB_PATH), timeout=5)
    conn.executescript(SCHEMA)
    return conn


def add_record(day, category, amount):
    """追加一条记录到数据库。失败只打印提示，不影响记账主流程。"""
    try:
        with _connect() as conn:
            conn.execute(
                "INSERT INTO records (date, category, amount) VALUES (?, ?, ?)",
                (str(day), str(category), float(amount)),
            )
        return True
    except Exception as exc:                     # noqa: BLE001
        print("[store] 写数据库失败（不影响记账）：%s" % exc, file=sys.stderr)
        return False


def count():
    """数据库里有多少条记录；不可用时返回 -1"""
    try:
        with _connect() as conn:
            return conn.execute("SELECT COUNT(*) FROM records").fetchone()[0]
    except Exception:                            # noqa: BLE001
        return -1


def import_from_txt(force=False):
    """
    用 data/data.txt 补齐数据库：
      · force=False：数据库为空时才导入（首次运行或数据库被删）
      · force=True ：清空后按文本快照重建
    返回导入条数；失败返回 -1。
    """
    try:
        if not DATA_TXT.exists():
            return 0
        with _connect() as conn:
            existing = conn.execute("SELECT COUNT(*) FROM records").fetchone()[0]
            if existing and not force:
                return 0
            if force:
                conn.execute("DELETE FROM records")
            rows = []
            for raw in DATA_TXT.read_text(encoding="utf-8-sig", errors="replace").splitlines():
                raw = raw.strip()
                if not raw or raw.startswith("#"):
                    continue
                parts = [p.strip() for p in raw.split(",")]
                if len(parts) >= 3:
                    day, category, amount = parts[0], parts[1], parts[2]
                elif len(parts) == 2:
                    day, category, amount = "", parts[0], parts[1]
                else:
                    continue
                try:
                    value = float(amount)
                except ValueError:
                    continue
                if value <= 0:
                    continue
                rows.append((day, category, value))
            conn.executemany(
                "INSERT INTO records (date, category, amount) VALUES (?, ?, ?)", rows
            )
        return len(rows)
    except Exception as exc:                     # noqa: BLE001
        print("[store] 导入数据库失败：%s" % exc, file=sys.stderr)
        return -1


def totals(start, end, keyword="ALL"):
    """按日期区间和分类汇总，返回 (总计, [(分类, 金额), ...])；不可用时返回 (None, [])"""
    try:
        sql = "SELECT category, SUM(amount) FROM records WHERE date >= ? AND date <= ?"
        params = [str(start), str(end)]
        if keyword and keyword != "ALL":
            sql += " AND category = ?"
            params.append(keyword)
        sql += " GROUP BY category ORDER BY SUM(amount) DESC"
        with _connect() as conn:
            rows = conn.execute(sql, params).fetchall()
        total = round(sum(amount for _c, amount in rows), 2)
        return total, [(c, round(a, 2)) for c, a in rows]
    except Exception:                            # noqa: BLE001
        return None, []


def monthly_stats(months=6):
    """近 N 个月按月汇总，返回 [(月份, 总计, 笔数), ...]"""
    try:
        with _connect() as conn:
            rows = conn.execute(
                """
                SELECT substr(date, 1, 7) AS month,
                       ROUND(SUM(amount), 2) AS total,
                       COUNT(*) AS n
                FROM records
                WHERE date <> ''
                GROUP BY month
                ORDER BY month DESC
                LIMIT ?
                """,
                (months,),
            ).fetchall()
        return list(reversed(rows))
    except Exception:                            # noqa: BLE001
        return []


if __name__ == "__main__":
    # 直接运行本文件：用文本快照重建数据库
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    n = import_from_txt(force=True)
    print("已从 data/data.txt 导入 %d 条记录到 data/ledger.db" % n)
    print("数据库现有 %d 条" % count())
