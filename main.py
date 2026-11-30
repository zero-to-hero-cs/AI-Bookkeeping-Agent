# -*- coding: utf-8 -*-
"""
main.py —— AI 核心与意图识别

流程：
    读 data/input.txt → 识别意图 → 写 data/data.txt / query.txt / reply.txt

运行：python main.py
配置 Key：$env:DEEPSEEK_API_KEY="sk-xxx"（不配则用本地规则解析）
"""
import json
import math
import os
import re
import sys
import time
from datetime import date, timedelta
from pathlib import Path

# 控制台改用 UTF-8，避免 GBK 终端打印中文时报错
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass

try:
    import requests
except ImportError:
    requests = None

# 路径统一基于本文件所在目录
BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "data"

INPUT_TXT = DATA_DIR / "input.txt"        # UI 写 → 本程序读
REPLY_TXT = DATA_DIR / "reply.txt"        # 本程序写 → UI 读
QUERY_TXT = DATA_DIR / "query.txt"        # 本程序写 → calc.c 读
BUDGET_TXT = DATA_DIR / "budget.txt"      # UI 写 → calc.c 读
DATA_TXT = DATA_DIR / "data.txt"          # 本程序写 → calc.c 读
RESULT_TXT = DATA_DIR / "result.txt"      # calc.c 写 → UI 读
PENDING_JSON = DATA_DIR / "pending.json"  # 记录追问时缺的信息

CONFIG_TXT = BASE_DIR / "config.txt"      # 填 API Key 的地方（不进 Git）


def load_config_file():
    """读 config.txt，每行 key=value，# 开头是注释"""
    config = {}
    try:
        text = CONFIG_TXT.read_text(encoding="utf-8-sig")
    except (FileNotFoundError, OSError):
        return config
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        config[key.strip().lower()] = value.strip().strip('"').strip("'")
    return config


# 大模型配置，优先级：环境变量 > config.txt > 默认值
# 队里正常用法：在 ui.py 菜单里选「设置 API Key」，由它来写 config.txt
_CONFIG = load_config_file()
API_KEY = (os.environ.get("DEEPSEEK_API_KEY") or _CONFIG.get("api_key") or "").strip()
API_BASE = (os.environ.get("DEEPSEEK_BASE_URL") or _CONFIG.get("base_url")
            or "https://api.deepseek.com").rstrip("/")
API_URL = API_BASE + "/chat/completions"
API_MODEL = (os.environ.get("DEEPSEEK_MODEL") or _CONFIG.get("model")
             or "deepseek-chat").strip()
API_MAX_RETRY = 2

# Key 会放进 HTTP 头，只能有 ASCII 字符；全角或中文会让 requests 抛一个看不懂的 latin-1 错误
if API_KEY and not API_KEY.isascii():
    print("[main] API Key 里含非 ASCII 字符（全角或中文），已忽略，改用本地规则")
    API_KEY = ""

# 记录这次解析用了大模型还是本地规则，给 --test-api 用
LAST_SOURCE = "local"

CATEGORIES = ["餐饮", "交通", "购物", "娱乐", "其他"]

# reply.txt 格式：第 1 行 TYPE=xx，第 2 行起是正文
KIND_OK, KIND_ASK, KIND_QUERY, KIND_REFUSE, KIND_ERROR = "ok", "ask", "query", "refuse", "error"


# ======================================================================
# 文件读写
# ======================================================================
def ensure_data_dir():
    """确保 data 目录存在"""
    DATA_DIR.mkdir(parents=True, exist_ok=True)


def read_text(path):
    """读文本文件，不存在返回空串（utf-8-sig 自动吃掉 BOM）"""
    try:
        return path.read_text(encoding="utf-8-sig").strip()
    except (FileNotFoundError, OSError):
        return ""


def write_text(path, text):
    """写文本文件，UTF-8 + \\n 换行"""
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write(text if text.endswith("\n") else text + "\n")


def write_reply(text, kind=KIND_OK):
    """写回复文件，供 UI 读取"""
    write_text(REPLY_TXT, "TYPE=%s\n%s" % (kind, text))


def append_record(day, category, amount):
    """
    账本追加一条：日期,类别,金额。

    双写：
      · data/data.txt  —— CSV 快照，供 C 模块按行读取（跨语言文本协议）
      · data/ledger.db —— SQLite 数据库，带索引，供报表与 SQL 查询
    数据库写入失败不影响记账。
    """
    with open(DATA_TXT, "a", encoding="utf-8", newline="\n") as f:
        f.write("%s,%s,%.2f\n" % (day, category, amount))
    try:
        import store
        store.add_record(day, category, amount)
    except Exception:                       # noqa: BLE001
        pass


def write_query(keyword, start, end):
    """写查账条件：第 1 行类别（或 ALL），第 2 行开始日期，第 3 行结束日期"""
    write_text(QUERY_TXT, "%s\n%s\n%s" % (keyword, start, end))


# ======================================================================
# 多轮追问：记住上一轮缺什么
# ======================================================================
def load_pending():
    """读上一轮的追问，超过 10 分钟视为过期"""
    try:
        data = json.loads(PENDING_JSON.read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError, OSError):
        return {}
    if not isinstance(data, dict) or not data:
        return {}
    if time.time() - float(data.get("ts") or 0) > 600:
        clear_pending()
        return {}
    return data


def save_pending(pending):
    """保存追问内容，带时间戳"""
    pending = dict(pending)
    pending["ts"] = time.time()
    with open(PENDING_JSON, "w", encoding="utf-8", newline="\n") as f:
        json.dump(pending, f, ensure_ascii=False)


def clear_pending():
    """删除追问记录"""
    try:
        PENDING_JSON.unlink()
    except (FileNotFoundError, OSError):
        pass


# ======================================================================
# 日期处理
# ======================================================================
def today_str():
    """今天的日期字符串"""
    return date.today().isoformat()


def _shift_month(year, month, delta):
    """把年月前后移动 delta 个月，返回 (年, 月)"""
    total = year * 12 + (month - 1) + delta
    return total // 12, total % 12 + 1


def _month_range(year, month):
    """某个月的 1 号到最后一天"""
    start = date(year, month, 1)
    ny, nm = _shift_month(year, month, 1)
    return start, date(ny, nm, 1) - timedelta(days=1)


WEEKDAY_INDEX = {"一": 0, "二": 1, "三": 2, "四": 3, "五": 4, "六": 5, "日": 6, "天": 6}


def _parse_date_text(raw):
    """从一句话里认出具体是哪天，认不出返回 None"""
    today = date.today()
    text = str(raw or "").strip()
    if not text:
        return None

    # 2026-11-05 / 2026年11月5日
    m = re.search(r"(20\d{2})[-/年](\d{1,2})[-/月](\d{1,2})", text)
    if m:
        try:
            return date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        except ValueError:
            return None

    # 11月5日 / 11月5号
    m = re.search(r"(\d{1,2})月(\d{1,2})[日号]", text)
    if m:
        try:
            return date(today.year, int(m.group(1)), int(m.group(2)))
        except ValueError:
            return None

    # 上个月25号 / 上上个月3号 / 下个月1号 —— 必须放在"裸 25 号"前面
    m = re.search(r"(上上个月|上个月|上月|下个月|下月|这个月|本月)\s*(\d{1,2})\s*[日号]", text)
    if m:
        shift = {"上上个月": -2, "上个月": -1, "上月": -1,
                 "下个月": 1, "下月": 1}.get(m.group(1), 0)
        ny, nm = _shift_month(today.year, today.month, shift)
        try:
            return date(ny, nm, int(m.group(2)))
        except ValueError:
            return None

    # 5号 / 5日（本月）—— 但要排除"2号线""3号口""5号电池"这类量词
    m = re.search(r"(\d{1,2})[日号](?![线口楼层车床机院班房梯台])", text)
    if m:
        try:
            return date(today.year, today.month, int(m.group(1)))
        except ValueError:
            return None

    # "大前天"里含"前天"，必须先判
    if "大前天" in text:
        return today - timedelta(days=3)
    if "前天" in text:
        return today - timedelta(days=2)
    if "昨天" in text or re.search(r"昨儿|昨个|昨晚|昨晚上|昨夜", text):
        return today - timedelta(days=1)
    if "今天" in text or "今儿" in text:
        return today

    # "两天前""三天以后""一周前""半个月前""一个月前"——数量 + 时间单位 + 前/后
    # 之前只认"前天/昨天"这些固定词，说"N天前"会静默落到"今天"，日期就错了
    m = re.search(r"([0-9]+|[一二两三四五六七八九十]+|半)\s*个?\s*"
                  r"(天|日|周|星期|礼拜|月|年)\s*(?:以)?(前|后)", text)
    if m:
        raw, unit, direction = m.group(1), m.group(2), m.group(3)
        sign = -1 if direction == "前" else 1
        n = 0.5 if raw == "半" else cn_to_number(raw)
        if n:
            if unit in ("天", "日"):
                return today + timedelta(days=int(n) * sign)
            if unit in ("周", "星期", "礼拜"):
                return today + timedelta(days=int(n * 7) * sign)
            if n == 0.5:
                days = 15 if unit == "月" else 182
                return today + timedelta(days=days * sign)
            months = int(n) * (12 if unit == "年" else 1)
            ny, nm = _shift_month(today.year, today.month, months * sign)
            return date(ny, nm, min(today.day, _month_range(ny, nm)[1].day))

    # 月初 / 月底 / 上个月底
    if "月底" in text or "月末" in text:
        shift = -1 if ("上个月" in text or "上月" in text) else 0
        ny, nm = _shift_month(today.year, today.month, shift)
        return _month_range(ny, nm)[1]
    if "月初" in text or "月头" in text:
        return date(today.year, today.month, 1)

    # 上周三 / 这周五 / 下周一 / 上上周日 / 星期天 / 礼拜一
    m = re.search(r"(上上|上|这|本|下)(?:周|星期|礼拜)([一二三四五六日天])", text)
    if m:
        monday = today - timedelta(days=today.weekday())
        if m.group(1) == "上":
            monday -= timedelta(days=7)
        elif m.group(1) == "上上":
            monday -= timedelta(days=14)
        elif m.group(1) == "下":
            monday += timedelta(days=7)
        return monday + timedelta(days=WEEKDAY_INDEX[m.group(2)])
    # 光说"星期天/礼拜一"：取最近的一个（含今天）
    m = re.search(r"(?:星期|礼拜)([一二三四五六日天])", text)
    if m:
        delta = (today.weekday() - WEEKDAY_INDEX[m.group(1)]) % 7
        return today - timedelta(days=delta)

    return None


def to_date_str(raw):
    """把日期说法转成 YYYY-MM-DD，认不出就用今天"""
    parsed = _parse_date_text(raw)
    return (parsed or date.today()).isoformat()


def to_time_range(text):
    """把查账语句里的时间词转成 (开始日期, 结束日期, 标签)"""
    today = date.today()
    y, m = today.year, today.month

    # 顺序很重要："上上个月"必须先于"上个月"判断，否则会被当成上个月
    if "上上个月" in text or "上上月" in text or "前个月" in text:
        sy, sm = _shift_month(y, m, -2)
        start, end = _month_range(sy, sm)
        return start.isoformat(), end.isoformat(), "上上个月"

    if "上个月" in text or "上月" in text:
        sy, sm = _shift_month(y, m, -1)
        start, end = _month_range(sy, sm)
        return start.isoformat(), end.isoformat(), "上个月"

    if "去年" in text:
        return date(y - 1, 1, 1).isoformat(), date(y - 1, 12, 31).isoformat(), "去年"
    if "今年" in text or "本年" in text:
        return date(y, 1, 1).isoformat(), today.isoformat(), "今年"

    if "最近一周" in text or "近一周" in text or "最近7天" in text or "近7天" in text:
        return (today - timedelta(days=6)).isoformat(), today.isoformat(), "最近 7 天"
    if "最近" in text or "近一个月" in text or "近30天" in text:
        return (today - timedelta(days=29)).isoformat(), today.isoformat(), "最近 30 天"

    if "大前天" in text:
        d = (today - timedelta(days=3)).isoformat()
        return d, d, "大前天"
    if "前天" in text:
        d = (today - timedelta(days=2)).isoformat()
        return d, d, "前天"
    if "昨天" in text:
        d = (today - timedelta(days=1)).isoformat()
        return d, d, "昨天"
    if "今天" in text:
        return today.isoformat(), today.isoformat(), "今天"

    if "上周" in text:
        monday = today - timedelta(days=today.weekday() + 7)
        return monday.isoformat(), (monday + timedelta(days=6)).isoformat(), "上周"
    if "这周" in text or "本周" in text:
        monday = today - timedelta(days=today.weekday())
        return monday.isoformat(), today.isoformat(), "本周"

    # 具体某个月：2026-10 / 10月
    m2 = re.search(r"(20\d{2})[-/年](\d{1,2})月?", text)
    if m2:
        try:
            start, end = _month_range(int(m2.group(1)), int(m2.group(2)))
            return start.isoformat(), end.isoformat(), "%s年%s月" % (m2.group(1), m2.group(2))
        except ValueError:
            pass
    m3 = re.search(r"(\d{1,2})月", text)
    if m3 and 1 <= int(m3.group(1)) <= 12:
        start, end = _month_range(y, int(m3.group(1)))
        last = end if end < today else today
        return start.isoformat(), last.isoformat(), "%s月" % m3.group(1)

    if "下个月" in text or "下月" in text:
        sy, sm = _shift_month(y, m, 1)
        start, end = _month_range(sy, sm)
        return start.isoformat(), end.isoformat(), "下个月"

    if "前年" in text:
        return date(y - 2, 1, 1).isoformat(), date(y - 2, 12, 31).isoformat(), "前年"

    # 默认本月 1 号到今天
    return date(y, m, 1).isoformat(), today.isoformat(), "本月"


# ======================================================================
# 结果校验
# ======================================================================
def normalize_amount(raw):
    """转成合法的金额数字，非法返回 None"""
    if raw is None:
        return None
    try:
        value = float(str(raw).replace("元", "").replace("块", "").strip())
    except (TypeError, ValueError):
        return None
    value = round(value, 2)
    # nan / inf 必须挡掉：它们和任何数比较都是 False，能绕过下面两个判断
    if not math.isfinite(value) or value <= 0 or value > 10_000_000:
        return None
    return value


def normalize_category(raw):
    """转成 5 个分类之一，认不出就归到「其他」"""
    text = str(raw or "").strip()
    if text in CATEGORIES:
        return text
    guess = guess_category(text)
    return guess if guess else "其他"


# ======================================================================
# 本地规则解析（没 Key 或断网时使用）
# ======================================================================
# 数字必须整体匹配（\d+ 而不是 \d{1,2}），否则 "12.999元" 会被截成 999
NUM_RE = re.compile(r"\d+(?:\.\d+)?")
# 匹配金额时必须带货币单位，用来区分"时间里的数字"和"钱"
MONEY_UNIT_RE = re.compile(r"(?:元|块|块钱|毛|角|¥)")
# 科学计数法（1e999）当非法输入，别从里面抠出 999
SCI_RE = re.compile(r"\d\s*[eE]\s*[+-]?\d")
AMOUNT_UNIT_RE = re.compile(r"(\d+(?:\.\d+)?)\s*(?:元|块|块钱|¥)")

# 中文数字：十块、二十五、一百二、两百五
CN_DIGITS = {"零": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4,
             "五": 5, "六": 6, "七": 7, "八": 8, "九": 9}
CN_UNITS = {"十": 10, "百": 100, "千": 1000}
CN_CHARS = "零一二两三四五六七八九十百千万"

CN_YUAN_RE = re.compile(r"([%s]+)\s*(?:元|块钱|块)" % CN_CHARS)
YUAN_JIAO_RE = re.compile(r"(\d+(?:\.\d+)?)\s*(?:元|块)\s*([%s\d])(?![%s])" % (CN_CHARS, CN_CHARS))
JIAO_RE = re.compile(r"([%s]+|\d+(?:\.\d+)?)\s*(?:毛|角)" % CN_CHARS)

# 万/千/百 的倍数，处理 "1.2万""1万2""3千5""1万2千" 这类写法
CN_MULT = {"万": 10000, "千": 1000, "百": 100}
MIXED_RE = re.compile(r"(\d+(?:\.\d+)?)\s*([万千百])(?:\s*(\d+(?:\.\d+)?)\s*([万千百])?)?")
# "5块半""十块半"
HALF_RE = re.compile(r"(?:(\d+(?:\.\d+)?)|([%s]+))\s*(?:元|块|钱)\s*半" % CN_CHARS)
# "30元零5毛"
ZERO_JIAO_RE = re.compile(r"(?:元|块)\s*零\s*([%s\d])\s*(?:毛|角)" % CN_CHARS)

# 具体名词优先（"药""包子""手机"），"买""吃"这类泛动词放到第二档，
# 否则"买药"会被"买"抢成购物、"买了个苹果手机"会被"苹果"抢成餐饮。
STRONG_RULES = [
    ("交通", ["交通", "打车", "打的", "打车费", "叫车", "网约车", "滴滴", "出租车",
              "地铁", "公交", "高铁", "火车", "机票", "加油", "停车", "油费",
              "单车", "共享单车", "路费"]),
    ("购物", ["购物", "网购", "电商", "淘宝", "京东", "拼多多", "超市", "衣服", "鞋",
              "数码", "耳机", "手机", "电脑", "日用品"]),
    ("娱乐", ["娱乐", "电影", "游戏", "演唱会", "门票", "旅游", "唱歌", "唱k", "k歌",
              "KTV", "健身", "健身房", "剧本杀", "展览", "游泳", "打球", "爬山"]),
    ("餐饮", ["餐饮", "吃饭", "早饭", "午饭", "晚饭", "早餐", "午餐", "夜宵", "外卖",
              "咖啡", "星巴克", "瑞幸", "奶茶", "聚餐", "食堂", "火锅", "烧烤",
              "麻辣烫", "包子", "买菜", "水果", "零食", "苹果", "香蕉", "橘子",
              "葡萄", "西瓜", "中午"]),
    ("其他", ["其他", "话费", "水电", "电费", "水费", "燃气", "宽带", "房租", "物业",
              "医疗", "看病", "挂号", "门诊", "体检", "快递", "药", "烟酒", "理发",
              "剪头发"]),
]
# 泛动词兜底：只有在没命中任何具体名词时才用
WEAK_RULES = [("购物", ["买"]), ("餐饮", ["吃"])]

CATEGORY_RULES = STRONG_RULES + WEAK_RULES      # 兼容旧代码/工具的引用

QUERY_WORDS = ["多少", "花了多少", "一共", "总共", "合计", "统计", "汇总",
               "查", "账单", "支出", "花销"]
INCOME_WORDS = ["工资", "到账", "收入", "退款", "报销", "退款到", "进账", "收到退款"]
REFUSE_WORDS = ["借钱", "贷款", "借我", "算命", "写代码", "帮我写", "天气",
                "新闻", "讲个笑话", "聊天", "你是谁", "股票", "基金"]


def guess_category(text):
    """按关键词猜分类：先查具体名词，再查"买/吃"这类泛动词"""
    text = str(text or "").lower()
    for cat, words in STRONG_RULES:
        for w in words:
            if w.lower() in text:
                return cat
    for cat, words in WEAK_RULES:
        for w in words:
            if w in text:
                return cat
    return None


def cn_to_number(text):
    """把"二十五""十""一百二"转成数字，认不出返回 None"""
    text = str(text or "").strip()
    if not text:
        return None
    if re.fullmatch(r"\d+(?:\.\d+)?", text):
        return float(text)

    total = 0.0        # 已经结算到"万"的部分
    section = 0.0      # 当前这一段
    number = 0
    last_unit = 1
    saw_zero = False

    for ch in text:
        if ch in CN_DIGITS:
            if CN_DIGITS[ch] == 0:
                saw_zero = True
                number = 0
            else:
                number = CN_DIGITS[ch]
        elif ch in CN_UNITS:
            unit = CN_UNITS[ch]
            if number == 0:
                number = 1          # "十五"里的"十"前面其实是 1
            section += number * unit
            last_unit = unit
            number = 0
            saw_zero = False
        elif ch == "万":
            section = (section + number) * 10000
            total += section
            section = 0
            number = 0
            last_unit = 10000
            saw_zero = False
        else:
            return None

    if number:
        if saw_zero or last_unit < 10:
            section += number                      # 一百零二 → 102
        else:
            section += number * (last_unit // 10)  # 一百二 → 120
    return round(total + section, 2)


def guess_amount(text, loose=False):
    """
    从文字里取金额，认不出来返回 None。
    支持：32 / 32.5 / 奶茶18块 / 十八块 / 十块五 / 五毛 / 一百二
    loose=True 时额外接受光杆中文数字（"二十五"），只在追问金额时用，
    避免"买了五个苹果"里的"五"被当成金额。
    """
    text = str(text or "")
    # 千分位："1,200" / "12,000.50"（全角逗号也算）
    text = re.sub(r"(?<=\d)[,，](?=\d{3}(?!\d))", "", text)
    # 负数（退款/报销）本项目不支持，直接当认不出；但日期里的连字符不算负号
    probe = re.sub(r"\d{4}-\d{1,2}-\d{1,2}|\d{1,2}-\d{1,2}", " ", text)
    if re.search(r"(?<![\d年月日])-\s*\d", probe):
        return None
    # "1e999" 这类科学计数法直接拒绝，不然会被截出 999
    if SCI_RE.search(text):
        return None
    # 0) "5块半"、"十块半" —— 半
    m = HALF_RE.search(text)
    if m:
        base = cn_to_number(m.group(1)) if m.group(1) else cn_to_number(m.group(2))
        if base is not None:
            return normalize_amount(base + 0.5)

    # 0.5) "30元零5毛"
    m = ZERO_JIAO_RE.search(text)
    if m:
        head = AMOUNT_UNIT_RE.search(text[:m.start() + 1])
        jiao = cn_to_number(m.group(1))
        if head is not None and jiao is not None:
            return normalize_amount(float(head.group(1)) + jiao / 10)

    # 0.6) "1.2万" / "1万2" / "3千5" / "1万2千" —— 阿拉伯数字 + 万/千/百
    m = MIXED_RE.search(text)
    if m:
        value = float(m.group(1)) * CN_MULT[m.group(2)]
        tail, tail_unit = m.group(3), m.group(4)
        if tail:
            if tail_unit:
                value += float(tail) * CN_MULT[tail_unit]
            else:
                value += float(tail) * CN_MULT[m.group(2)] / 10
        return normalize_amount(value)

    # 1) "10块5"、"一块五" —— 角
    m = YUAN_JIAO_RE.search(text)
    if m:
        yuan = cn_to_number(m.group(1))
        jiao = cn_to_number(m.group(2))
        if yuan is not None and jiao is not None:
            return normalize_amount(yuan + jiao / 10)

    # 2) 阿拉伯数字 + 元/块
    m = AMOUNT_UNIT_RE.search(text)
    if m:
        return normalize_amount(m.group(1))

    # 3) 中文数字 + 元/块
    m = CN_YUAN_RE.search(text)
    if m:
        value = cn_to_number(m.group(1))
        if value is not None:
            tail = text[m.end():]
            m2 = JIAO_RE.search(tail)
            if m2:
                jiao = cn_to_number(m2.group(1))
                if jiao:
                    value += jiao / 10
            else:
                m3 = re.match(r"\s*([一二两三四五六七八九])(?![%s])" % CN_CHARS, tail)
                if m3:
                    value += CN_DIGITS[m3.group(1)] / 10
            return normalize_amount(value)

    # 4) 只有"五毛""5角"
    m = JIAO_RE.search(text)
    if m:
        value = cn_to_number(m.group(1))
        if value is not None:
            return normalize_amount(value / 10)

    # 5) 兜底：取最后一个阿拉伯数字
    nums = NUM_RE.findall(text)
    if nums:
        return normalize_amount(nums[-1])

    # 6) 光杆中文数字，只在追问金额时接受
    if loose:
        m = re.search(r"[%s]+" % CN_CHARS, text)
        if m:
            value = cn_to_number(m.group(0))
            if value:
                return normalize_amount(value)
    return None


# 用来把"吃饭30，游泳195"这种句子拆成几段
CLAUSE_SPLIT_RE = re.compile(r"[，,、；;。\n]+|还有|另外|以及")


def split_clauses(text):
    """把一句话按标点拆成若干小段"""
    return [p.strip() for p in CLAUSE_SPLIT_RE.split(str(text or "")) if p and p.strip()]


def parse_multi(text):
    """
    一句话里有多笔消费时，拆成多条记录。
    只认"既有金额又有类别"的段，凑够 2 笔才返回，否则返回 None（走单笔流程）。
    """
    parts = split_clauses(text)
    if len(parts) < 2:
        # 没有标点时，试试空格分隔（"打车32 午饭28"），要求每段都自带金额+类别
        words = [p for p in re.split(r"\s+", str(text or "").strip()) if p]
        if len(words) >= 2 and all(
                guess_amount_money(w) is not None and guess_category(w) is not None
                for w in words):
            parts = words
    if len(parts) < 2:
        return None

    records = []
    current_day = None
    for part in parts:
        parsed_day = _parse_date_text(part)
        if parsed_day is not None:
            current_day = parsed_day          # 这一段说了日期，后面没说的沿用它

        amount = guess_amount_money(part)
        category = guess_category(part)
        if amount is not None and category is not None:
            records.append({
                "amount": amount,
                "category": category,
                "date": current_day.isoformat() if current_day else "",
            })
    return records if len(records) >= 2 else None


def guess_amount_money(text):
    """
    自由语句里的金额：先走严格规则，再允许中文数字，
    但只认带"十/百/千/万"的（"二十五""三十""一百二"），
    排除"三个""两杯"这种数量词，避免把数量当金额。
    """
    amount = guess_amount(text)
    if amount is not None:
        return amount
    for match in re.finditer(r"[%s]+" % CN_CHARS, text):
        token = match.group(0)
        if any(unit in token for unit in "十百千万"):
            value = cn_to_number(token)
            if value:
                return normalize_amount(value)
    return None


def is_query(text):
    """是否在查账"""
    return any(w in text for w in QUERY_WORDS)


def is_refuse(text):
    """是否属于要拦截的无关话题"""
    return any(w in text for w in REFUSE_WORDS)


CANCEL_WORDS = ["算了", "取消", "不用了", "不记了", "别记了", "不要了", "算了算了"]


def is_cancel(text):
    """
    只有"整句就是一个取消语"才算取消。
    以前用 `len(plain) <= 10 and w in plain`，会把"取消会员费30"这种正常账单吞掉。
    """
    plain = re.sub(r"[\s，,。.!！~、]+", "", str(text or ""))
    if plain in CANCEL_WORDS:
        return True
    # "算了不记了""取消吧"这种语气词叠加
    return len(plain) <= 8 and plain.startswith(("算了", "取消", "不记了")) \
        and not re.search(r"\d", plain)


def is_income(text):
    """是否是收入/退款（本项目只记支出，不能静默当成支出）"""
    return any(w in text for w in INCOME_WORDS)



def looks_like_answer(text):
    """短句 / 纯数字 / 就是一个分类词，才算"在回答上一轮追问" """
    plain = re.sub(r"[\s，,。.!！~、]+", "", str(text or ""))
    if not plain or len(plain) > 8:
        return False
    # 在问"花了多少"这类查账句，绝不能当作对追问的回答，
    # 否则会把上一轮的金额记到这句话上，凭空多一笔假账
    if is_query(text) or is_refuse(text) or is_income(text):
        return False
    if re.fullmatch(r"[\d.]+", plain):
        return True
    if plain in CATEGORIES:
        return True
    if guess_amount(plain, loose=True) is not None:
        return True
    return guess_category(plain) is not None


def local_parse(text, pending=None):
    """不用大模型的解析，返回 action 字典"""

    # 用户换了话题（不像在回答追问），丢掉上一轮的 pending
    if pending and not looks_like_answer(text):
        clear_pending()
        pending = None

    # 1. 在回答上一轮的追问
    if pending:
        # 但如果这句本身就是一笔完整的账，说明用户换了话题，按新记录处理
        fresh_amount = guess_amount(text)
        fresh_category = guess_category(text)
        if fresh_amount is not None and fresh_category is not None:
            return {"action": "record", "amount": fresh_amount,
                    "category": fresh_category, "date": text}

        draft = dict(pending.get("draft") or {})
        if not draft.get("amount"):
            amount = guess_amount(text, loose=True)
            if amount:
                draft["amount"] = amount
        if not draft.get("category"):
            cat = guess_category(text) or (text if text in CATEGORIES else None)
            if cat:
                draft["category"] = cat

        if draft.get("amount") and draft.get("category"):
            return {"action": "record", "amount": draft["amount"],
                    "category": draft["category"], "date": text}

        missing = "金额" if not draft.get("amount") else "类别"
        return {"action": "ask", "draft": draft,
                "message": "还差%s，能补充一下吗？" % missing}

    amount = guess_amount_money(text)
    category = guess_category(text)

    # 2. 无关话题，直接拒绝
    if is_refuse(text):
        return {"action": "refuse", "message": "抱歉，我只负责记账和查账哦。"}

    # 2.5 收入 / 退款：不能静默当成支出
    if is_income(text):
        return {"action": "refuse",
                "message": "我现在只记支出，收入/退款暂时不记。可以记成「其他」类别。"}

    # 2.6 查账句里的"裸数字"：只有紧挨着时间单位（7天/30天/11月/去年）才算时间。
    #     否则"今天一共打车32""总共吃饭150"会被当成查账，钱就丢了。
    if (is_query(text) and not MONEY_UNIT_RE.search(text)
            and re.search(r"\d+\s*(天|日|周|月|年)", text)):
        amount = None

    # 3. 查账（没有金额、有查询词）
    if amount is None and is_query(text):
        keyword = category or "ALL"
        return {"action": "query", "keyword": keyword, "time_text": text}

    # 4. 信息不全，反问
    if amount is None and category is not None:
        return {"action": "ask", "draft": {"category": category},
                "message": "这笔%s大概花了多少钱？直接回个数字就行。" % category}
    if amount is None:
        return {"action": "ask", "draft": {},
                "message": "这笔花了多少钱？说清「做了什么 + 多少钱」我就能记。"}
    if category is None:
        return {"action": "ask", "draft": {"amount": amount},
                "message": "%.2f 元这笔记到哪类？餐饮/交通/购物/娱乐/其他" % amount}

    # 5. 记账
    return {"action": "record", "amount": amount, "category": category,
            "date": text}


# ======================================================================
# 大模型解析
# ======================================================================
SYSTEM_PROMPT = """你是一个记账助手的语义解析器。你只输出 JSON，不输出任何解释，不加 markdown 代码块。

今天的日期是：{today}

你要把用户的一句话解析成下面四种 JSON 之一：

1) 用户提供了完整的记账信息（金额 + 消费内容）：
{"action":"record","amount":32,"category":"交通","date":"昨天"}
2) 用户想记账，但缺少金额或类别：
{"action":"ask","message":"请问这顿火锅花了多少钱？"}
   message 要像人说话，不超过 30 个字。
3) 用户想查账：
{"action":"query","keyword":"交通","time_text":"上个月"}
   - keyword 只能是 餐饮/交通/购物/娱乐/其他 之一；用户没说类别就填 "ALL"
   - time_text 原样抄用户的时间说法（上个月/这个月/昨天/上周/今年），没说就填 ""
4) 与记账无关（借钱、贷款、闲聊、写代码、问天气）：
{"action":"refuse","message":"抱歉，我只负责记账和查账哦。"}

【类别限制】category 只能是下面 5 个词之一，绝对不能自创：
- 餐饮：吃饭、买菜、零食、奶茶、火锅、食堂、外卖
- 交通：打车、公交、地铁、加油、高铁、火车、停车
- 购物：买衣服、电子产品、日用品、淘宝、超市
- 娱乐：看电影、唱歌、游戏、旅游、门票
- 其他：话费、水电费、房租、医疗、无法归类的

【金额】amount 必须是纯数字（不带"元"），不能是负数。
【日期】date 只填用户原话里的时间词（昨天/今天/前天/上周），用户没说就填空字符串。
如果用户是在回答你上一轮的追问，请结合上下文直接给出结果。"""


def _extract_json(content):
    """模型有时会包一层 ```json ... ```，剥掉再解析"""
    text = str(content or "").strip()
    if text.startswith("```"):
        text = re.sub(r"^```[a-zA-Z]*\s*", "", text)
        text = re.sub(r"```\s*$", "", text).strip()
    start, end = text.find("{"), text.rfind("}")
    if start >= 0 and end > start:
        text = text[start:end + 1]
    return json.loads(text)


def chat_with_ai(user_text, pending=None):
    """调大模型解析，失败或返回结构不对就退回本地规则"""
    global LAST_SOURCE
    LAST_SOURCE = "local"

    if requests is None:
        print("[main] 没有安装 requests，使用本地规则解析")
        return local_parse(user_text, pending)
    if not API_KEY:
        print("[main] 没有配置 DEEPSEEK_API_KEY，使用本地规则解析")
        return local_parse(user_text, pending)

    # 带上上一轮的追问，模型才知道这句话在回答什么
    user_content = user_text
    if pending:
        user_content = "（上一轮你问过：%s）\n用户现在回答：%s" % (
            pending.get("question", ""), user_text)

    payload = {
        "model": API_MODEL,
        "temperature": 0,                      # 要稳定结果，不做创作
        "max_tokens": 200,
        "response_format": {"type": "json_object"},
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT.replace("{today}", today_str())},
            {"role": "user", "content": user_content},
        ],
    }
    headers = {"Content-Type": "application/json",
               "Authorization": "Bearer %s" % API_KEY}

    last_error = ""
    for attempt in range(API_MAX_RETRY):
        try:
            resp = requests.post(API_URL, headers=headers, json=payload, timeout=15)
            resp.raise_for_status()
            content = resp.json()["choices"][0]["message"]["content"]
            data = _extract_json(content)
            if isinstance(data, dict) and data.get("action"):
                LAST_SOURCE = "llm"
                return data
            last_error = "模型返回的结构不对：%s" % str(content)[:80]
        except Exception as exc:               # noqa: BLE001
            last_error = str(exc)
            if attempt + 1 < API_MAX_RETRY:
                time.sleep(1)                  # 等 1 秒再试一次

    print("[main] 大模型调用失败（%s），改用本地规则" % last_error)
    return local_parse(user_text, pending)


# ======================================================================
# 主流程
# ======================================================================
LOCK_FILE = DATA_DIR / ".lock"


def acquire_lock(timeout=5.0):
    """抢文件锁，防止两个实例同时读写 data/（超过 30 秒的锁视为残留）"""
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            fd = os.open(str(LOCK_FILE), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            os.write(fd, str(os.getpid()).encode())
            os.close(fd)
            return True
        except FileExistsError:
            try:
                if time.time() - LOCK_FILE.stat().st_mtime > 30:
                    LOCK_FILE.unlink()
                    continue
            except OSError:
                pass
            time.sleep(0.2)
        except OSError:
            return True        # 锁机制不可用就放行，不能把主流程卡死
    return False


def release_lock():
    """释放文件锁"""
    try:
        LOCK_FILE.unlink()
    except OSError:
        pass


def run():
    """读输入 → 解析意图 → 写结果文件（带锁，同一时刻只处理一个请求）"""
    ensure_data_dir()

    if not acquire_lock():
        write_reply("上一条还在处理，请稍等一秒再试。", KIND_ERROR)
        print("[main] 另一个 main.py 正在处理，本次跳过")
        return 1
    try:
        try:
            return _run_flow()
        except Exception as exc:               # noqa: BLE001
            # 兜底：任何意外都要给 UI 一个答复，不能静默退出
            write_reply("程序内部出错了：%s" % exc, KIND_ERROR)
            print("[main] 未捕获异常：%s" % exc)
            return 1
    finally:
        release_lock()


def _run_flow():
    # 1. 读 UI 写入的输入
    user_text = read_text(INPUT_TXT)
    if not user_text:
        write_reply("请先输入一句话，比如「昨天打车32块」。", KIND_ERROR)
        print("[main] data/input.txt 是空的")
        return 1
    print("[main] 收到输入：%s" % user_text)

    pending = load_pending()

    if is_cancel(user_text):
        was_waiting = bool(pending)
        clear_pending()
        msg = "好的，这次不记了。" if was_waiting else "好，有需要再叫我。"
        write_reply(msg, KIND_OK)
        print("[main] " + msg)
        return 0

    # 2. 先看这一句里是不是有多笔消费（"吃饭30，游泳195"）
    multi = None
    if not pending:
        multi = parse_multi(user_text)

    if multi:
        result = {"action": "records", "items": multi}
    else:
        result = chat_with_ai(user_text, pending)
    if not isinstance(result, dict):
        result = local_parse(user_text, pending)
    action = result.get("action")

    # 3. 按意图写对应文件
    if action == "record":
        amount = normalize_amount(result.get("amount"))
        category = normalize_category(result.get("category"))
        day = to_date_str(result.get("date"))

        # 金额不合法就转成追问
        if amount is None:
            save_pending({"question": "这笔花了多少钱？", "draft": {}})
            write_reply("这个金额我没看懂，能再报一次吗？比如「32」或「32.5」。", KIND_ASK)
            print("[main] 金额不合法，转追问")
            return 0

        append_record(day, category, amount)
        clear_pending()
        msg = "记账成功：%s %.2f 元（%s）" % (category, amount, day)
        write_reply(msg, KIND_OK)
        print("[main] " + msg)
        return 0

    if action == "records":
        items = result.get("items") or []
        fallback_day = to_date_str(user_text)
        saved = []
        for item in items:
            amount = normalize_amount(item.get("amount"))
            if amount is None:
                continue
            category = normalize_category(item.get("category"))
            day = item.get("date") or fallback_day
            append_record(day, category, amount)
            saved.append((category, amount, day))

        if not saved:
            write_reply("这几笔我都没看懂，换种说法试试？", KIND_ERROR)
            print("[main] 多笔解析失败")
            return 1

        clear_pending()
        days = set(d for _c, _a, d in saved)
        if len(days) == 1:
            detail = "；".join("%s %.2f 元" % (c, a) for c, a, _d in saved)
            msg = "记账成功 %d 笔：%s（%s）" % (len(saved), detail, days.pop())
        else:
            detail = "；".join("%s %.2f 元（%s）" % (c, a, d) for c, a, d in saved)
            msg = "记账成功 %d 笔：%s" % (len(saved), detail)
        write_reply(msg, KIND_OK)
        print("[main] " + msg)
        return 0

    if action == "query":
        keyword = result.get("keyword") or "ALL"
        keyword = keyword if (keyword in CATEGORIES or keyword == "ALL") else "ALL"
        start, end, label = to_time_range(result.get("time_text") or "")
        write_query(keyword, start, end)
        clear_pending()
        who = "全部消费" if keyword == "ALL" else keyword
        msg = "查询条件：%s，时间：%s" % (who, label)
        write_reply(msg, KIND_QUERY)
        print("[main] " + msg)
        return 0

    if action == "ask":
        message = result.get("message") or "能再说详细一点吗？"
        save_pending({"question": message, "draft": result.get("draft") or {}})
        write_reply(message, KIND_ASK)
        print("[main] 追问：" + message)
        return 0

    if action == "refuse":
        message = result.get("message") or "抱歉，我只负责记账和查账哦。"
        clear_pending()
        write_reply(message, KIND_REFUSE)
        print("[main] 越界拦截：" + message)
        return 0

    # 其他意外情况
    clear_pending()
    detail = result.get("message") or "未知原因"
    write_reply("解析失败了，换个说法试试？(%s)" % detail, KIND_ERROR)
    print("[main] 未知 action：%s" % action)
    return 1


def test_api():
    """自检：拿一句话试一下大模型通不通"""
    if requests is None:
        print("[自检] 没有安装 requests，先执行：pip install requests")
        return 1
    if not API_KEY:
        print("[自检] 还没有配置 API Key")
        print("[自检] 打开界面 python ui.py，选「5. 设置 API Key」；或者手写 config.txt")
        return 1

    print("[自检] 接口：%s" % API_BASE)
    print("[自检] 模型：%s" % API_MODEL)
    result = chat_with_ai("打车32")
    if LAST_SOURCE != "llm":
        print("[自检] 失败：没连上大模型，已经退回本地规则")
        print("[自检] 请检查：Key 是否正确、网络通不通、base_url 有没有写错")
        return 1
    print("[自检] 成功！模型返回：%s" % json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    if "--test-api" in sys.argv:
        sys.exit(test_api())
    sys.exit(run())
