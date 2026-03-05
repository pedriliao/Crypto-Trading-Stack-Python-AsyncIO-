<div align="center">

# 加密货币量化交易基础设施 — Python AsyncIO

### 生产级加密货币量化交易基础设施与实时风险控制系统

*计算机科学综合实践项目 — 从 CS 基础到生产级交易基础设施*

---

![Python](https://img.shields.io/badge/Python-3.12-3776AB?style=flat-square&logo=python&logoColor=white)
![AsyncIO](https://img.shields.io/badge/AsyncIO-并发-009688?style=flat-square&logo=python&logoColor=white)
![TimescaleDB](https://img.shields.io/badge/TimescaleDB-时序数据库-FDB515?style=flat-square&logo=postgresql&logoColor=white)
![FastAPI](https://img.shields.io/badge/FastAPI-REST%20API-009688?style=flat-square&logo=fastapi&logoColor=white)
![Streamlit](https://img.shields.io/badge/Streamlit-仪表盘-FF4B4B?style=flat-square&logo=streamlit&logoColor=white)
![Docker](https://img.shields.io/badge/Docker-Compose-2496ED?style=flat-square&logo=docker&logoColor=white)
![License](https://img.shields.io/badge/License-MIT-green?style=flat-square)

</div>

---

## 为什么要做这个项目

大学两年里，我积累了很多相互独立的知识点——操作系统课上的并发与 I/O 多路复用、数据结构课上的哈希表与滑动窗口、数据库课上的事务与索引、计算机网络课上的 WebSocket，以及自学的 Docker、AsyncIO 和 Pandas/NumPy。

这些知识始终孤立存在。我从未有机会把它们组合起来，去解决一个真实的、非平凡的工程问题。

**这个项目是我给自己出的综合考试。**

大二末，我对**量化交易**产生了兴趣——不是为了炒币，而是因为它作为一个系统真的很难做好：

- 需要处理**实时、高并发的数据流**（每秒数千条 WebSocket 消息）
- 需要**低延迟决策**（毫秒级风险检查）
- 需要**时序数据库**高效存储和查询海量历史行情数据
- 需要将**金融数学**（VaR、Delta、夏普比率）深度融入工程层
- 整个系统必须足够健壮，能够**从网络中断和进程崩溃中自动恢复**

这正是一个能让我所学知识同时发挥作用的问题。

---

## 系统架构

```
[ 交易所 WebSocket × N ]
        │  非阻塞异步 I/O，epoll 驱动，单线程处理 10k+ 连接
        ↓
[ asyncio.Queue(maxsize=1000) ]  ← 背压控制，防止 OOM
        │
        ↓
[ 策略引擎 ]                      ← deque(maxlen=N) 滑动窗口，无未来数据泄露
        │  事件驱动：on_candle() / on_ticker()
        ↓
[ RiskEngine.pre_trade_check() ] ← 核心风险门，纯内存，< 1ms
        │  模拟执行 → 校验 Delta / VaR / 集中度 / 日亏损
        ├── ❌ 拒绝 → 拒绝日志 + 前端告警
        └── ✅ 通过
                │
                ↓
        [ VirtualLedger ]        ← 含手续费 + 滑点模拟的模拟交易
                │
                ↓
        [ TimescaleDB ]          ← Hypertable 分区，幂等 UPSERT 写入
                │
                ↓
        [ FastAPI REST API ]     ← 实时风险快照端点
                │
                ↓
        [ Streamlit 仪表盘 ]     ← 权益曲线 / 风险仪表 / 信号日志
```

---

## CS 基础知识的应用

> 以下每一项均直接对应代码库中的具体实现。

### 操作系统与并发

| 课堂概念 | 实现 |
|----------|------|
| I/O 多路复用 / epoll | `asyncio` 事件循环 — 单线程维持 10,000+ WebSocket 连接 |
| 用户态 vs 内核态上下文切换 | 协程（~0.1μs 切换）优于线程（~10μs）— 开销降低 100 倍 |
| 内存管理 / OOM 预防 | `asyncio.Queue(maxsize=1000)` — 背压实现硬性内存上限 |
| 原子写操作 | JSON 持久化通过 `写 .tmp → os.rename()` — 模拟 WAL 日志原子性 |
| 竞态条件 | `asyncio.Lock()` 保护写操作；非 `await` 代码块天然原子 |

### 数据结构与算法

| 课堂概念 | 实现 |
|----------|------|
| 哈希表 O(1) 查找 | `Dict[str, float]` 存储实时价格快照 — 微秒级风险读取 |
| 双端队列 | `collections.deque(maxlen=N)` 滑动窗口 — O(1) 追加与淘汰，零内存泄漏 |
| 有界队列 / 背压 | `asyncio.Queue(maxsize)` — 生产者满载时挂起而非丢数据 |
| 滑动窗口最大值 | `equity.cummax()` — O(n) 实时最大回撤计算 |
| 矩阵乘法 | `log_returns @ weights` — NumPy 向量化组合收益分布计算 |

### 数据库

| 课堂概念 | 实现 |
|----------|------|
| 时序分区 | TimescaleDB Hypertable — 7 天分块，分区裁剪带来 70 倍查询加速 |
| 幂等写入 | `ON CONFLICT DO UPDATE`（UPSERT）— 重连不产生重复 K 线 |
| 连接池 | `asyncpg.Pool(size=10)` — 复用连接，消除握手开销 |
| 索引设计 | 复合索引 `(symbol, open_time DESC)` — 覆盖最高频查询模式 |
| 缺口检测与修复 | 启动时对比数据库时间戳与预期序列，通过 REST API 自动补全 |

### 计算机网络

| 课堂概念 | 实现 |
|----------|------|
| WebSocket 全双工 | 交易所行情数据摄入 — 持久连接含 Ping/Pong 心跳保活 |
| 背压 / 流量控制 | 有界队列模拟 TCP 接收窗口 — 防止数据堆积 |
| 超时检测 | `asyncio.wait_for(timeout=60)` 检测静默断连并强制重连 |

### 金融数学（边做边学）

| 金融概念 | 数学实现 |
|----------|----------|
| **Delta 风险** | `Σ (持仓量 × 实时价格)` — 向量化，< 100μs |
| **VaR 95%** | 历史模拟法：90 天对数收益 → 加权组合 P&L → 第 5 百分位 |
| **Component VaR** | 协方差矩阵按资产风险归因 |
| **夏普比率** | `(mean_return - Rf) / σ × √252` — 年化 |
| **最大回撤** | `(equity - equity.cummax()) / equity.cummax()` — 滚动 O(n) |

---

## 技术栈

```
后端引擎         Python 3.12 · AsyncIO · FastAPI · ccxt · ccxt.pro · asyncpg
数据存储         TimescaleDB (PostgreSQL) · JSON 原子持久化
数据处理         Pandas · NumPy
前端仪表盘       Streamlit · Plotly
容器化           Docker Compose
测试             pytest · pytest-asyncio
```

---

## 项目结构

```
crypto-trading-stack/
├── src/
│   ├── analytics.py           # RiskEngine：Delta、VaR、夏普比率、最大回撤
│   ├── api_server.py          # FastAPI REST 端点，供仪表盘获取数据
│   ├── config.py              # 配置加载（settings.toml）
│   ├── dashboard.py           # Streamlit 交易终端仪表盘
│   ├── dashboard_state.py     # 沙箱与 API 之间的共享状态桥接
│   ├── data_fetcher.py        # MarketDataClient（同步）+ MarketStreamer（异步 WS）
│   ├── data_store.py          # StorageManager：TimescaleDB UPSERT、批处理、缺口补全
│   ├── demo_streamer.py       # 演示模式合成 K 线流
│   ├── execution.py           # 风险门预交易检查 + 看门狗开关
│   ├── paper_trading.py       # VirtualLedger：复式记账 + 滑点
│   ├── sandbox.py             # TradingSandbox：编排所有组件
│   ├── sizer.py               # 固定风险仓位规模模型
│   ├── storage.py             # MarketDataStorage：CSV/SQLite 持久化层
│   ├── strategy_base.py       # StrategyBase 抽象类 + 预热 + 去重
│   └── strategies/
│       ├── ema_cross.py       # 双 EMA 金叉/死叉策略
│       └── bollinger_rsi.py   # 布林带 + RSI 均值回归策略
├── tests/
│   ├── test_async_backpressure.py      # 队列背压 + 风险门并发
│   ├── test_risk_engine_math.py        # VaR / Delta / 夏普 / MaxDD 数学验证
│   ├── test_virtual_ledger_and_fees.py # 手续费公式 + 持久化 + 边界情况
│   ├── test_startup_sequence.py        # 完整 5 阶段启动序列验证
│   ├── test_startup_orchestrator.py    # 编排器阶段单元测试
│   ├── test_warm_up_and_gap_fill.py    # 预热 + 缺口补全正确性验证
│   └── stress_test_sandbox.py          # 高频沙箱压力测试
├── scripts/
│   ├── startup_orchestrator.py         # 5 阶段系统启动（Docker → 上线）
│   ├── run_demo.py                     # 演示模式（合成 K 线）
│   ├── run_full_e2e.py                 # 完整端到端集成测试
│   └── run_backend_with_sandbox.py     # 后端 + 沙箱联合启动
├── docs/
│   ├── SEGFAULT_FIX.md                 # macOS numpy/Accelerate 段错误修复
│   ├── STRESS_TEST_AND_FIX_REPORT.md   # 压力测试结果与修复报告
│   ├── TESTING_GUIDE.md                # 完整测试指南
│   ├── FRONTEND_STARTUP_GUIDE.md       # 仪表盘启动与退出说明
│   └── BACKEND_FRONTEND_DOCKER_GUIDE.md # Docker + 后端 + 前端集成说明
├── engineering_guides/                  # 逐日实现指南
├── proj_guide/                          # 项目回顾与快速上手指南
├── config/
│   ├── settings.toml                   # 当前配置
│   └── settings_example.toml           # 配置模板
├── data/
│   └── virtual_account.json            # 虚拟账户持久化状态
├── system_logic_chain.html             # 交互式系统运行逻辑链图
├── docker-compose.yml                  # TimescaleDB + 服务编排
├── requirements.txt
├── .env.example
├── README.md                           # 英文版说明
└── README_CN.md                        # 中文版说明（本文件）
```

---

## 核心模块

### `RiskEngine` — 实时风险门（`src/analytics.py`）

最关键的模块。在任何信号到达执行层之前，它会对当前组合副本执行**模拟交易**，并在内存中重新计算所有风险指标：

```python
# execution.py 中的预交易检查流程
current_delta = risk_engine.get_total_delta()
new_delta = current_delta + order_value  # 模拟该笔交易
if new_delta > config_risk.max_delta:
    return (False, f"新 Delta ({new_delta:,.0f}) > 上限 ({config_risk.max_delta:,.0f})")
```

支持的指标：Delta、流动性调整后 Delta、历史 VaR（95%）、Component VaR、夏普比率、最大回撤。

### `VirtualLedger` — 影子记账（`src/paper_trading.py`）

多资产模拟交易的复式记账，含滑点与手续费：

```python
# 买入：扣除现金 = 名义价值 × (1 + 手续费率) + 滑点
# 卖出：收到现金 = 名义价值 × (1 - 手续费率) - 滑点
exec_price = price * (1 + slippage_bps / 10_000)  # 买入方向
```

每笔交易后 JSON 持久化。能从进程崩溃和重启中恢复。

### `MarketStreamer` — 异步 WebSocket（`src/data_fetcher.py`）

共享单一 `ccxt.pro` 连接。超时或错误时自动重连。通过 `asyncio.wait_for(timeout=60)` 检测静默断连——普通异常处理无法捕捉此类情况。

### `asyncio.Queue` — 背压控制

```python
queue = asyncio.Queue(maxsize=1000)
await queue.put(candle)   # 队列满时生产者挂起 — 不丢数据，不 OOM
candle = await queue.get() # 队列空时消费者挂起 — 不忙等
```

### `StorageManager` — TimescaleDB UPSERT（`src/data_store.py`）

```sql
INSERT INTO ohlcv_data (time, symbol, timeframe, open, high, low, close, volume)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8)
ON CONFLICT (time, symbol, timeframe) DO UPDATE SET
    high = GREATEST(ohlcv_data.high, EXCLUDED.high),
    close = EXCLUDED.close,
    volume = ohlcv_data.volume + EXCLUDED.volume;
```

网络断连后重连，不会产生重复行。

### `StrategyBase` — 事件驱动接口（`src/strategy_base.py`）

所有策略仅消费滑动 `deque(maxlen=N)` 窗口——无未来数据泄露，无直接数据库访问。内置信号去重：已持多仓时忽略买入信号。

预热：启动时从 TimescaleDB 拉取最近 N 根 K 线预填窗口——第一个信号立即生效，无需等待 N 根实时 K 线。

---

## 快速上手

```bash
# 1. 克隆并配置环境
git clone https://github.com/ljq/__Crypto-Trading-Stack-Python-AsyncIO__.git
cd __Crypto-Trading-Stack-Python-AsyncIO__
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt

# 2. 配置
cp config/settings_example.toml config/settings.toml
# 编辑 config/settings.toml — 设置交易所名称，可选配置代理

# 3a. 演示模式（无需网络或数据库 — 合成 K 线）
DEMO_MODE=1 python scripts/run_demo.py

# 3b. 完整模式（需要 Docker 运行 TimescaleDB）
docker-compose up -d
python scripts/startup_orchestrator.py

# 4. 启动仪表盘（新终端）
source .venv/bin/activate
streamlit run src/dashboard.py

# 5. 启动 API 服务（新终端，可选）
uvicorn src.api_server:app --host 0.0.0.0 --port 8000
```

**启动时系统自动完成：**
1. ✅ 通过 Docker Compose 启动 TimescaleDB
2. ✅ 等待数据库就绪（asyncpg 连接池）
3. ✅ 缺口补全 — 检测并通过 REST API 回填缺失 K 线
4. ✅ 策略预热 — 从数据库预填指标窗口
5. ✅ 启动 WebSocket 监听 — 系统上线

---

## 运行测试

```bash
# 完整测试套件
pytest tests/ -v

# 指定测试模块
pytest tests/test_risk_engine_math.py -v
pytest tests/test_virtual_ledger_and_fees.py -v
pytest tests/test_async_backpressure.py -v
pytest tests/test_startup_sequence.py -v

# 压力测试
python tests/stress_test_sandbox.py
```

所有测试均 Mock 外部依赖（交易所、数据库），无需网络连接即可运行。

---

## 系统特性

| 特性 | 实现 | 效果 |
|------|------|------|
| **高并发数据摄入** | AsyncIO 事件循环 + 共享 WS 连接 | 单线程，10k+ 交易对 |
| **背压控制** | `asyncio.Queue(maxsize=1000)` | 生产者自动挂起，内存硬上限 |
| **幂等写入** | PostgreSQL `ON CONFLICT DO UPDATE` | 重连不产生重复 K 线 |
| **时序查询** | TimescaleDB Hypertable 分区裁剪 | 大数据集查询加速 70 倍 |
| **实时风险门** | 内存哈希表 + 模拟执行 | 预检延迟 < 1ms |
| **精确模拟** | 手续费 0.1% + 可配置滑点 | 模拟 P&L 与实盘偏差最小化 |
| **崩溃恢复** | 原子 JSON 写入 + 启动时缺口补全 | 状态自动恢复，零数据丢失 |
| **静默断连检测** | `asyncio.wait_for(timeout=60)` + 强制重连 | 不再有僵尸连接 |

---

## 关键设计决策

每个架构选择都有具体的工程原因：

- **AsyncIO 优于多线程** — GIL 竞争和每线程内存开销（约 8MB/线程）使线程在规模上不可行；协程的上下文切换约 0.1μs
- **`deque(maxlen)` 优于 list** — Python list 的 `popleft()` 是 O(n)，在高频场景中是真实瓶颈；deque 两端均为 O(1)
- **UPSERT 而非 INSERT** — 重连测试中发现了真实的重复行 Bug，切换到 `ON CONFLICT DO UPDATE` 后修复
- **先模拟后检查，不后检查** — 执行后风险检查不是风险检查，此时仓位已建立
- **上线前预热** — 不预填指标窗口，首个有效信号需等待 N 根实时 K 线（1h 策略可能要等数小时）
- **`asyncio.wait_for` 超时** — 交易所 WebSocket 有时停止发数据却不关闭连接；简单的 `try/except` 循环永远检测不到这种情况；显式超时 + 强制重连是唯一可靠方案

---

## 参考资料

项目开发过程中研究的概念：

- *Designing Data-Intensive Applications* — Martin Kleppmann（背压、幂等性、原子写入）
- TimescaleDB 文档（Hypertable 内部原理、分块设计、压缩）
- Python AsyncIO 文档 + PEP 3156（事件循环机制）
- *Options, Futures, and Other Derivatives* — John Hull（VaR、Delta、金融数学）
- ccxt / ccxt.pro 文档（交易所 API 统一抽象）

---

<div align="center">

**由一名计算机系学生独立构建，目的是验证两年所学基础知识能否构建出真实可用的系统。**

</div>
