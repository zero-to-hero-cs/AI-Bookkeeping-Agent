# AI-Bookkeeping-Agent

> 一个用自然语言记账的智能体：大模型负责听懂人话，C 语言负责本地算账，终端 UI 负责展示和超支预警。

---

## 1. 项目简介

`AI-Bookkeeping-Agent` 是一个面向个人日常消费的智能记账助手，解决"知道该记账但坚持不下来"的问题——不用填表格、不用选分类，只要说一句话。

**做什么**：输入「昨天打车 32 块」，程序自动提取金额、类别、日期，写入账本；查账时输入「这个月交通花了多少」，直接给出区间统计和超支提醒。

**面向什么场景**：个人日常消费记录与月度预算管理。数据规模小、不需要联网协作、不涉及真实资金流转。

程序会：

1. 调用 DeepSeek 大模型识别金额、类别、日期（未配 Key 时自动降级为本地规则）；
2. 把账单追加写入 `data/data.txt`；
3. 调用 C 语言程序重新计算总金额和各分类金额；
4. 读取预算，判断是否超支；
5. 在终端界面展示结果，超支时用红色 `[WARNING]` 提醒。

核心设计是 **文件解耦**：Python 主程序、C 计算程序、终端 UI 之间不直接互相调用函数，而是通过 `data/` 下的文本文件交换数据。每个模块都可以单独替换、单独测试。

### 界面预览

![主菜单：启动即可看到六个功能，并提示"可以这样说"](assets/menu.png)

---

## 2. 技术栈与架构

### 2.1 技术栈

| 层 | 技术 | 用途 |
| --- | --- | --- |
| 大模型 | DeepSeek Chat API（`requests` 调用）| 自然语言 → 结构化记账数据 |
| 计算 | C（MSVC `cl` 或 `gcc` 编译）| 账目汇总、分类统计、超支判定 |
| 界面 | Python 终端菜单 | 交互、展示、饼图 |
| 可视化 | `matplotlib` | 消费分类饼图（可选依赖）|
| 存储 | **SQLite**（`data/ledger.db`）+ CSV 文本快照 | 账本持久化与模块间协议 |
| 部署 | Docker | 一键构建，构建时自动编译 C 模块 |

### 2.2 三层架构

```text
   用户
    │  一句话（"打车32" / "上个月交通花了多少"）
    ▼
┌──────────────┐  写 input.txt   ┌──────────────┐  写 data.txt / query.txt  ┌──────────┐
│    ui.py     │ ──────────────► │   main.py    │ ─────────────────────────► │ calc.exe │
│  终端交互层   │                 │  AI 意图识别  │                            │ C 计算层  │
└──────────────┘                 └──────────────┘                            └──────────┘
    ▲                                    │                                        │
    │        读 reply.txt                │  大模型 API（可选）                      │ 读 budget.txt
    └────────────────────────────────────┘                                        │
    ▲                                                                             │
    │                          读 result.txt                                      │
    └─────────────────────────────────────────────────────────────────────────────┘
```

| 模块 | 只做一件事 |
| --- | --- |
| `ui.py` | 收用户输入、调用下层、把结果打印出来 |
| `main.py` | 理解这句话想干什么，写入数据文件 |
| `calc.c` | 只算账：分类小计、超支判定 |

### 2.3 数据流与文件协议

| 文件 | 写入方 | 读取方 | 格式 |
| --- | --- | --- | --- |
| `data/input.txt` | `ui.py` | `main.py` | `昨天打车32块` |
| `data/reply.txt` | `main.py` | `ui.py` | 第 1 行 `TYPE=ok/ask/query/refuse/error`，第 2 行起为正文 |
| `data/data.txt` | `main.py` | `calc.exe` / `ui.py` | `日期,类别,金额`，如 `2026-11-27,交通,32.00` |
| `data/query.txt` | `main.py` | `calc.exe` | 三行：类别（或 `ALL`）/ 开始日期 / 结束日期 |
| `data/budget.txt` | `ui.py` | `calc.exe` | 一个数字，如 `1500` |
| `data/result.txt` | `calc.exe` | `ui.py` | `总计:1811.64, 交通:162.92, …, [WARNING]` |
| `data/pending.json` | `main.py` | `main.py` | 追问时暂存缺失字段，10 分钟过期 |
| `data/ledger.db` | `main.py` / `store.py` | `store.py` / `tools/report.py` | **SQLite 数据库**，表 `records(date, category, amount)`，带日期与分类索引 |

所有文件统一 **UTF-8** 编码（读取时兼容 BOM），一行一条记录。

### 2.4 设计取舍

- **不让模型算日期**：模型只输出"上个月"这类时间词，日期由 Python 换算，避免模型算错日期。
- **`temperature = 0`**：这是结构化抽取任务，必须保证同一句话稳定输出同一结果。
- **断网自动降级**：无 Key、超时、返回非法 JSON 时退回本地关键词规则，保证演示不中断。
- **SQLite + CSV 双写**：账本同时写入 `data/ledger.db`（SQLite，带索引，供报表和 SQL 查询）
  和 `data/data.txt`（CSV 快照，供 C 模块按行读取）。C 直接连数据库需要链接 sqlite3 库、
  构建复杂度大幅上升，所以让数据库做持久化与查询、文本做跨语言接口。详见 `docs/项目文档.md`。

---

## 3. 目录结构

```text
AI-Bookkeeping-Agent/
├── main.py                    # 大模型 API、意图识别与多轮追问
├── store.py                   # SQLite 持久化层（与 data.txt 双写）
├── ui.py                      # 终端菜单、预算设置、调用下层、饼图
├── calc.c                     # C 语言账目计算、分类统计与超支判定
├── run.bat                    # 一键启动界面（自动找 Python、设 UTF-8）
├── 设置APIKey.bat             # 一键填写 API Key（写入 config.txt，不进 Git）
├── 灌演示数据.bat             # 一键灌入演示账本 + 预设预算
├── requirements.txt           # Python 依赖
├── Dockerfile                 # 容器部署（构建时自动编译 C 模块）
├── .dockerignore              # 不打包进镜像的文件
├── .gitattributes             # 统一换行符
├── .gitignore                 # 防泄漏与忽略运行时文件
├── README.md                  # 本文件
├── docs/
│   └── 项目文档.md            # 方案设计、踩坑记录、未完成说明
├── examples/
│   └── 示例账本.txt           # 静态示例（固定日期的快照，供参考）
├── tools/
│   ├── check_calc.py          # C 模块对答案自检（6 个场景）
│   ├── test_llm.py            # 大模型链路自检（14 项断言，不联网）
│   ├── gen_demo_data.py       # 按当天日期生成演示账本（灌数据脚本调用）
│   └── report.py              # 纯 SQL 报表：月度对比 + 分类占比
└── data/                      # 运行时数据（不提交 Git）
    ├── .gitkeep               # 占位，保证目录存在
    ├── input.txt              # 用户输入中转
    ├── reply.txt              # 回复中转
    ├── data.txt               # 账本
    ├── query.txt              # 查账条件
    ├── budget.txt             # 预算
    ├── result.txt             # 统计结果
    └── pending.json           # 追问状态
```

> `data/` 下的运行数据、`config.txt`（含 Key）、`calc.exe` 均已被 `.gitignore` 忽略，不会提交。

---

## 4. 功能清单与验证方式

| # | 功能 | 怎么验证 |
| --- | --- | --- |
| 1 | **自然语言记账**：一句话提取金额、类别、日期 | 选 1 输入 `打车32` → 提示"记账成功：交通 32.00" |
| 2 | **多笔一句话**：`午饭28元，打车32元` → 记两笔 | 选 1 输入该句 → 提示"记账成功 2 笔" |
| 3 | **多轮追问**：缺金额时反问 | 选 1 输入 `买衣服` → 反问金额 → 回 `十块钱` → 记账成功 |
| 4 | **中文数字**：`买菜二十五`、`十块五`、`五毛` | 选 1 输入 `买菜二十五` → 餐饮 25.00 |
| 5 | **自动分类统计**：5 个固定分类 | 选 2 回车 → 总支出 + 各分类小计 |
| 6 | **自然语言查账**：支持本月/上个月/昨天/最近 N 天/分类 | 选 2 输入 `上个月交通花了多少` → 区间 + 分类统计 |
| 7 | **预算与超支提醒** | 选 3 输一个较小的金额 → 选 2 回车 → 红色 `[!!] 已超出预算` |
| 8 | **分类饼图**：matplotlib | 选 4 → 生成 `消费分类饼图.png` 并打开 |
| 9 | **越界拦截**：借钱、闲聊、收入类 | 选 1 输入 `借我500块` → "抱歉，我只负责记账" |
| 10 | **断网降级**：无 Key 或断网仍可用 | 不配 Key 直接跑，记本地规则模式 |
| 11 | **自检脚本** | `python tools\check_calc.py`、`python tools\test_llm.py` |
| 12 | **SQL 报表**（SQLite） | `python tools\report.py` → 近 6 个月对比条、本月分类占比、最近 10 条 |
| 13 | **Docker 一键跑通** | `docker build -t jizhang .` + `docker run` |

### 演示流程（30 秒看完所有功能）

```powershell
# 第 0 步：编译 C 模块（只需做一次；跳过这步就看不到查账和超支告警）
gcc calc.c -o calc.exe -Wall -O2
# 没有 gcc：在「x64 开发者命令提示符」里执行  cl /utf-8 /O2 calc.c
# 用 Docker 的不用编，镜像构建时已自动编译

灌演示数据.bat        # 双击：按当天日期生成演示账本 + 自动设定预算
run.bat              # 双击：启动界面
```

> **必须先编译 `calc.exe`**，否则「查账」和「超支告警」这两个功能都看不到
> （界面会提示"没有找到 calc.exe"并给出编译方法）。

进去后依次：

```text
选 2 + 回车        → 本月总账（约 2000 元）+ 5 个分类 + 红色超支告警
选 2 + 输入 交通    → 只看交通一类
选 4               → 分类饼图
选 1 + 输入 打车32  → 再记一笔
选 3 + 输入更大的金额 → 再看查账，告警消失
```

实际效果：

![查账：本月总支出、五个分类小计，以及红色超支告警（示例截图）](assets/query.png)

![消费分类饼图：五类占比，中文标签正常显示](assets/pie.png)

---

## 5. 团队分工

| 成员 | 负责文件 | 主要职责 |
| --- | --- | --- |
| 莫非 | `main.py`、`requirements.txt`、`.gitignore`、`.gitattributes` | 大模型 API、意图识别、多轮追问、越界拦截、断网降级 |
| 潘宇晴 | `calc.c` | 读取账本与预算，计算总额/分类金额，判定超支并写 `result.txt` |
| 李韶昕 | `ui.py`、`run.bat`、`设置APIKey.bat` | 终端菜单、预算设置、调用下层、结果展示、饼图 |
| 方悦鑫 | `examples/示例账本.txt`、测试用例设计 | 测试数据构造、边界用例、自检脚本执行与验收 |
| 李中正 | `README.md`、`Dockerfile`、`docs/项目文档.md` | 环境说明、运行文档、容器部署、方案设计文档 |

---

## 6. 环境要求

| 依赖 | 版本 / 说明 |
| --- | --- |
| Python | 3.8 及以上（开发环境实测 3.11 / 3.14）|
| C 编译器 | Windows：VS 的 `cl` 或 MinGW 的 `gcc`；Linux/macOS：`gcc` |
| DeepSeek API Key | 可选，<https://platform.deepseek.com> 申请；不配也能用（走本地规则）|
| Docker | 可选，用于容器部署 |
| matplotlib | 可选，仅"消费分类饼图"用到 |

Python 依赖见 `requirements.txt`（只有两项，`matplotlib` 可选）：

```text
requests>=2.31,<3          # 调用大模型 API，必需
matplotlib>=3.8,<4         # 生成消费分类饼图，可选
```

---

## 7. 快速开始

### 7.1 获取代码

```bash
git clone https://github.com/zero-to-hero-cs/AI-Bookkeeping-Agent.git
cd AI-Bookkeeping-Agent
```

### 7.2 安装 Python 依赖

```bash
pip install -r requirements.txt
```

国内网络慢可加镜像：

```bash
pip install -r requirements.txt -i https://pypi.tuna.tsinghua.edu.cn/simple
```

### 7.3 编译 C 计算模块

**装了 MinGW / gcc：**

```bash
gcc calc.c -o calc.exe -Wall -O2
```

**装了 Visual Studio**，在「x64 开发者命令提示符」里执行：

```powershell
cl /utf-8 /O2 calc.c
```

> **不编译也能启动**：记账、追问、预算、饼图都不受影响；
> 但「查账统计」和「超支告警」依赖 `calc.exe`，没编译时会提示缺少文件。
> **正式演示/评审前请务必完成这一步。**

### 7.4 配置 API Key（可选）

任选一种：

- **推荐**：双击 `设置APIKey.bat`，按提示粘贴 `sk-` 开头的 Key，写入 `config.txt`（已被 gitignore）
- 或设置环境变量：`set DEEPSEEK_API_KEY=sk-xxx`（PowerShell：`$env:DEEPSEEK_API_KEY="sk-xxx"`）

**优先级**：环境变量 > `config.txt` > 默认（空 → 走本地规则）。

不配 Key 完全可用，只是分类准确度略低。

### 7.5 灌入演示数据（推荐，用于快速看效果）

双击 **`灌演示数据.bat`**，它会调用 `tools/gen_demo_data.py`，**按当天日期**生成演示账本：

- 生成本月、上月、上上个月共约 60 条记录，覆盖 5 个分类
- 本月预算自动设为「本月实际花费的 80%」，**保证一定触发超支告警**
- 原有账本自动备份为 `data/data.txt.bak`

> 为什么要按当天生成：如果账本里全是固定日期（比如都是 11 月），
> 换个月份评审时「本月」就成了空月份，查账显示 0 元、超支告警也不出现。

### 7.6 启动

**Windows（推荐）**：双击 **`run.bat`**。它会自动切到脚本所在目录、设置 UTF-8、查找可用的 Python。

**命令行**：

```bash
python ui.py
```

**Docker（不需要本地装 Python 和编译器）**：

```bash
docker build -t jizhang .
docker run -it --rm -v "%cd%/data:/app/data" jizhang
```

macOS / Linux：

```bash
docker build -t jizhang .
docker run -it --rm -v "$(pwd)/data:/app/data" jizhang
```

---

## 8. 亮点功能：基于文件解耦的实时超支拦截

### 8.1 解决的问题

传统记账程序把"记账、计算、展示"写在一个函数里，改一处就要动全身，也无法并行开发。本项目拆成三个独立模块，用 `data/` 下的文本文件通信，任何一层都能单独替换、单独测试。

### 8.2 实时拦截流程

1. 用户选"记账"，输入一句话；
2. `ui.py` 写入 `data/input.txt`，调用 `main.py`；
3. `main.py` 识别出账单，追加到 `data/data.txt`，回复写入 `data/reply.txt`；
4. `ui.py` 再调用 `calc.exe`；
5. `calc.exe` 读 `data/data.txt`、`data/budget.txt`，算出总额、各分类小计、是否超预算；
6. 超支则在 `data/result.txt` 末尾写 `[WARNING]`；
7. `ui.py` 读到 `[WARNING]` 就用红色打印告警，并给出超支金额。

每次记账后都会重新核算，而不是月底算一次。

### 8.3 为什么用 C 算

- 启动快、运行快，适合频繁调用；
- 本地计算不消耗 API 额度，也不依赖网络；
- 读写固定格式的文本文件，逻辑简单、便于独立验证（`tools/check_calc.py` 用 Python 独立算一遍对答案）。

---

## 9. Docker 部署说明

| 项 | 值 |
| --- | --- |
| 基础镜像 | `python:3.11-slim` |
| 镜像内已装 | `gcc`、`libc6-dev`、`fonts-noto-cjk`（饼图中文显示）|
| 构建时执行 | `RUN gcc calc.c -o calc.exe` ← **C 模块在镜像构建阶段自动编译** |
| 数据持久化路径 | 容器内 `/app/data`，已声明为 `VOLUME` |
| 挂载方式 | `-v "%cd%/data:/app/data"` |
| 环境变量 | `DEEPSEEK_API_KEY`（可选，不传则走本地规则）|
| 端口 | 无。终端菜单程序，不监听端口，必须用 `-it` 交互 |

不进镜像的内容由 `.dockerignore` 控制：`.git/`、`data/*`、`*.exe`、`config.txt`、`__pycache__/`。

---

## 10. 测试与自检

### 10.1 自动化自检（评审可直接运行）

```powershell
python tools\check_calc.py     # C 模块：6 个场景，自己算标准答案再比对
python tools\test_llm.py       # 大模型链路：14 项断言，起本地假模型，不联网不花钱
```

两者都会输出 `[PASS]` / `[FAIL]` 明细和总结论。

### 10.2 手工验收要点

| 场景 | 输入 | 期望 |
| --- | --- | --- |
| 正常记账 | `打车32` | 交通 32.00 |
| 缺金额追问 | `买衣服` | 反问金额，补充后入库 |
| 中文数字 | `买菜二十五` | 餐饮 25.00 |
| 多笔一句 | `午饭28元，打车32元` | 记 2 笔 |
| 跨天多笔 | `昨天打车32，今天午饭28` | 两条各自日期正确 |
| 查账 | `上个月交通花了多少` | 只统计上月交通 |
| 越界拦截 | `借我500块` | 明确拒绝，不入库 |
| 收入类 | `工资到账8000` | 明确拒绝（只记支出）|
| 超支告警 | 预算设得比本月花费低 | 红色 `[!!]` 告警 + 超支金额 |
| 坏数据 | 账本中混入 `abc`、空行、注释行 | 跳过坏行，不崩溃 |

---

## 11. 常见问题

**Q1：双击 `run.bat` 一闪而过**  
多半在压缩包里直接双击。先全部解压，进入解压后的文件夹再双击。

**Q2：提示 `Python not found`**  
重装 Python，安装时勾选 **Add Python to PATH**；或改用 `python -m pip` 形式。

**Q3：查账提示"没有找到 calc.exe"**  
按 7.3 编译；或改用 Docker（构建时自动编译）。

**Q4：调用大模型返回 401**  
Key 无效或已过期。双击 `设置APIKey.bat` 重填；注意 Key 只含英文数字，粘进全角字符会报错。

**Q5：中文乱码**  
统一用 UTF-8。`run.bat` 已自动 `chcp 65001` 并设置 `PYTHONUTF8=1`；手工运行时先执行 `chcp 65001`。

**Q6：饼图中文变方块**  
本机缺中文字体（Docker 镜像已内置 `fonts-noto-cjk`）。Windows 一般正常。

**Q7：`gcc` 不是内部或外部命令**  
装 MinGW-w64 并把 `bin` 加入 PATH；或改用 Visual Studio 的 `cl`。

---

## 12. 开发约定

- 每个文件只有一个主要修改人，避免多人同时改同一文件。
- 提交前先 `git pull --rebase origin main`，减少冲突。
- 不要提交 `config.txt`、`data/` 下的运行数据、`calc.exe`、`__pycache__/`。
- 文件协议字段顺序一旦确定不要随意改：C 模块和 UI 都依赖它。
- 提交信息格式：`feat:` / `fix:` / `docs:` / `chore:` / `test:` + 中文说明。

---

## 13. 完成情况

| 模块 | 状态 |
| --- | --- |
| `main.py` AI 意图识别、多轮追问、降级 | ✅ 完成 |
| `calc.c` 本地核算、分类统计、超支判定 | ✅ 完成，6 项自检通过 |
| `ui.py` 终端 UI、预算、饼图 | ✅ 完成 |
| `tools/` 自检脚本 | ✅ 完成，14 项链路断言通过 |
| `Dockerfile` 容器化 | ✅ 完成 |
| `docs/项目文档.md` 设计文档 | ✅ 完成 |
| 小票 / 截图 OCR 录入 | ⬜ 未做（需要视觉 API，成本与稳定性考量）|
| SQLite 结构化存储（`store.py` + `tools/report.py`）| ✅ 完成，与 CSV 双写 |
| 在线 Demo | ⬜ 未做 |

未完成项的原因与替代方案详见 `docs/项目文档.md` 第三节。

---

## 14. 说明

本项目为广东金融学院清远校区人工智能工作室项目，仅用于课程学习与团队协作。
