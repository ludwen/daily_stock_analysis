# 数据服务化改造：改造前后调用关系对比

本文说明 DSA 数据获取层从「碎片化直调」改造为「统一数据服务」前后的模块调用关系、职责边界与行为差异。供评审改造方案时对照确认。

## 一、当前状态（改造前）

```mermaid
flowchart TB
    subgraph consumers["业务消费方"]
        c1["个股分析 pipeline"]
        c2["大盘复盘 market_analyzer"]
        c3["选股 screening"]
        c4["回测 backtest"]
        c5["Agent tools"]
        c6["Web API"]
    end

    subgraph fetchlayer["数据获取层 碎片化"]
        m1["DataFetcherManager 实例 1"]
        m2["DataFetcherManager 实例 2"]
        m3["DataFetcherManager 实例 22"]
        b1["screening snapshot 直连"]
        b2["screening daily 直连"]
        b3["market_sentiment 直连"]
    end

    subgraph fetchers["Fetcher 14 个"]
        f1["东财系 efinance akshare_em"]
        f2["新浪 腾讯 单股"]
        f3["tushare pytdx baostock"]
        f4["yfinance longbridge futu"]
    end

    subgraph external["外部接口"]
        e1["push2.eastmoney 全市场"]
        e2["hq.sinajs 单股"]
        e3["qt.gtimg 单股"]
        e4["其他接口"]
    end

    c1 --> m1
    c2 --> m2
    c4 --> m3
    c5 --> m1
    c6 --> m2
    c3 --> b1
    c3 --> b2
    c1 --> b3
    c2 --> b3

    m1 --> f1
    m1 --> f2
    m1 --> f3
    m1 --> f4
    m2 --> f1
    m2 --> f2
    m3 --> f1

    b1 --> e1
    b2 --> e2
    b3 --> e1
    f1 --> e1
    f2 --> e2
    f2 --> e3
    f3 --> e4
    f4 --> e4
```

### 改造前的问题

| 问题 | 具体表现 | 代码位置 |
| --- | --- | --- |
| 实例碎片化 | `DataFetcherManager()` 全仓构造 22 处，无单例。实例级缓存（名称、基本面）每次冷启动 | `src/core/pipeline.py:455`、`src/market_analyzer.py:154`、`src/services/stock_service.py:47` 等 |
| 三套并行通路 | manager 方法 48 处调用；选股 `snapshot.py` / `daily.py` 与 `market_sentiment.py` 直接 `import requests`，完全绕过 manager | `src/services/screening/snapshot.py:20-22`、`src/services/screening/daily.py:19`、`data_provider/market_sentiment.py:32-60` |
| 无请求合并 | per-fetcher `RLock` 只做串行化：第二个并发调用等锁释放后**自己再发一次相同请求** | `data_provider/base.py:803-820` |
| 缓存覆盖不全 | 仅日 K、选股快照、选股日线有本地优先。筹码、板块排行、市场统计、指数、涨跌停池零缓存 | `data_provider/base.py:3029`（筹码）、`:5025`（板块）、`:3410`（指数） |
| 限流不可配 | 延迟硬编码在构造参数，无环境变量覆盖。新浪/腾讯共用一个 `_last_request_time` | `data_provider/akshare_fetcher.py:420`、`:431` |
| 无互斥 | `_enforce_rate_limit` 只有时间间隔判断，无锁。两线程同时进入会**都发请求** | `data_provider/akshare_fetcher.py:456-471` |
| 单股请求 | 新浪/腾讯接口支持批量（`list=sh600519,sz000001`），代码只拼单个 symbol | `data_provider/akshare_fetcher.py:1269`、`:1421` |
| 跨进程重复 | server 与 analyzer 两进程内存缓存不共享，同一股票同一时刻各拉一次 | `src/core/market_review_lock.py:151-153` 注释明示不做跨容器去重 |

## 二、改造后

```mermaid
flowchart TB
    subgraph consumers["业务消费方 不变"]
        c1["个股分析 pipeline"]
        c2["大盘复盘 market_analyzer"]
        c3["选股 screening"]
        c4["回测 backtest"]
        c5["Agent tools"]
        c6["Web API"]
    end

    subgraph clients["DataClient 容器内 HTTP"]
        dc1["HttpDataClient"]
        dc2["InProcessDataClient 仅测试"]
    end

    subgraph svc["data-service 独立容器 唯一出网进程"]
        s1["manifest 任务类型到数据清单"]
        s2["cache 进程内加 SQLite"]
        s3["coalescer 同 key 只发一次"]
        s4["queue 每渠道并发 1"]
        s5["router 数据项到渠道链"]
        s6["batch_quote 批量并行"]
        s7["rate_limiter 每渠道独立防封"]
    end

    subgraph fetchers["Fetcher 14 个 抓取逻辑不变"]
        f1["东财系 全市场"]
        f2["新浪 批量"]
        f3["腾讯 批量"]
        f4["其他 单股"]
    end

    subgraph external["外部接口"]
        e1["push2.eastmoney 全市场快照"]
        e2["hq.sinajs 100 只一次"]
        e3["qt.gtimg 100 只一次"]
        e4["其他接口"]
    end

    c1 --> dc1
    c2 --> dc1
    c3 --> dc1
    c4 --> dc1
    c5 --> dc1
    c6 --> dc1
    dc1 -.测试时.-> dc2

    dc1 --> s1
    s1 --> s2
    s2 --> s3
    s3 --> s4
    s4 --> s5
    s5 --> s6
    s6 --> s7

    s2 --> f1
    s6 --> f2
    s6 --> f3
    s3 --> f4

    f1 --> e1
    f2 --> e2
    f3 --> e3
    f4 --> e4
```

### 独立容器的部署拓扑

```mermaid
flowchart LR
    subgraph net["docker 容器网络"]
        srv["stock-server 8000"]
        ana["stock-analyzer"]
        ds["data-service 8100 不映射宿主机"]
    end

    host["宿主机 浏览器"]

    srv -->|HttpDataClient| ds
    ana -->|HttpDataClient| ds
    host -->|8000| srv
    ds -->|出网| ext["东财 新浪 腾讯 其他"]
```

`data-service` 是唯一出网进程，因此 `rate_limiter` 与 `coalescer` 只有一份实例，「同一渠道同时只调用一次」在全系统范围内成立，不再依赖「只跑一个容器」的部署约定。

## 三、关键差异对照

| 维度 | 改造前 | 改造后 |
| --- | --- | --- |
| 出网出入口 | 3 套并行通路（manager + 选股直连 + 限流池直连） | 1 个（data-service） |
| `DataFetcherManager` 实例 | 22 个，缓存各自冷启动 | 1 个（服务内单例） |
| 请求合并 | 无，`RLock` 只串行化，第二个请求重复发送 | `coalescer` 复用同一 Future |
| 同渠道并发 | 无锁，可能同时发 2 次 | `rate_limiter` 加锁，强制为 1 |
| 限流延迟配置 | 硬编码，不可改 | `*_RATE_LIMIT_MIN/MAX` 每渠道独立 |
| 新浪/腾讯请求方式 | 单股，每只 1 次请求 | 批量，100 只 1 次请求 |
| 30 只股票行情耗时 | 60-150 秒（30 次 × 2-5 秒防封） | 2-5 秒（2 渠道并行，各付一次防封） |
| 本地优先覆盖 | 日 K、选股快照、选股日线（3 类） | 全部 11 类数据类型 |
| 跨进程重复拉取 | 必然发生（两进程独立缓存） | 消失（单出网进程） |
| 缓存存储 | 无（仅内存 dict 与零散磁盘 JSON） | 独立 SQLite `data/data_cache.db`，与主库隔离 |
| Fetcher 抓取逻辑 | — | 完全不变 |
| 缓存污染风险 | 无（键值整体替换） | 无（沿用同一语义，按 DataKey 分区） |

## 四、改造不触碰的部分

- `data_provider/*_fetcher.py` 的 `_fetch_raw_data` / `_normalize_data`
- 现有熔断器（`_realtime_circuit_breaker` 等），key 已按渠道区分，沿用
- 报告结构、通知、Web UI
- LLM 配置链路
- 分析历史表结构与既有索引

## 五、共享状态边界

| 状态 | 位置 | 跨进程 |
| --- | --- | --- |
| `rate_limiter` 锁与时间戳 | data-service 进程内 | 唯一，无需共享 |
| `coalescer` inflight Future | data-service 进程内 | 唯一，无需共享 |
| 数据缓存 | **独立 SQLite** `data/data_cache.db` | 共享，与主库隔离 |
| 分析历史 / 日 K | 主库 `data/stock_analysis.db` | 共享 |
| LLM 配置 | `data/runtime.env` | 共享（挂载卷） |

### 缓存库与主库分离

缓存使用独立 SQLite 文件，**不复用主库的 `DatabaseManager`**：

| 项 | 主库 | 缓存库 |
| --- | --- | --- |
| 文件 | `data/stock_analysis.db` | `data/data_cache.db` |
| 配置项 | `DATABASE_PATH` | `DATA_CACHE_DB_PATH` |
| 连接管理 | `src/storage.py` 的 `DatabaseManager` | `src/data_service/cache.py` 自管 |
| `busy_timeout` | `SQLITE_BUSY_TIMEOUT_MS`（5000） | `DATA_CACHE_BUSY_TIMEOUT_MS`（3000） |
| WAL | 独立 | 独立 |

分离的收益：

- 缓存高频写入不与主库分析历史写锁竞争
- 缓存库损坏可直接删除重建，主库不受影响
- 两边可独立调 PRAGMA，互不牵连
- 主库 WAL 不会因缓存写入而膨胀

代价：多一个文件纳入持久化范围。已由既有 `../data:/app/data` 卷覆盖，无需额外挂载。

## 六、回滚路径

把 `DATA_SERVICE_MODE` 改回 `inproc`，删除 compose 中的 `data-service` 服务，重启 `stock-server` 与 `stock-analyzer`。业务代码无需改动，因为消费方只依赖 `DataClient` 接口。

`data/data_cache.db` 可保留或直接删除，主库 `data/stock_analysis.db` 完全不受影响。

## 七、已落地的实现

| 阶段 | 产出 | 验证 |
| --- | --- | --- |
| 配置持久化 | `docker-compose.ghcr.yml` 注入 `ENV_FILE=/app/data/runtime.env`，配置迁至挂载卷 | 重建容器后 `glm-5.1` 仍在，`/app/.env` 消失 |
| 契约与缓存 | `src/data_service/{contracts,cache,coalescer,queue,rate_limiter}.py` | `tests/test_data_service_core.py` 50 项 |
| 批量行情 | `src/data_service/batch_quote.py` | 实测 100 只一次请求 0.046s（新浪）/ 0.122s（腾讯） |
| 服务内核 | `src/data_service/{service,router,manifest,default_fetchers}.py` | `tests/test_data_service_orchestrator.py` 31 项 |
| 绕过链路 | 涨跌停池缓存、选股快照与日线合并去重 | 并发 2 次只触发 1 次上游拉取 |
| 客户端与端点 | `src/data_client.py`、`/api/v1/data/{query,batch,describe}` | `tests/test_data_client.py` 22 项 |
| 独立容器 | `src/data_service/server.py`、compose 第三服务 | `tests/test_data_service_deployment.py` 34 项 |

实测数据（容器内真实接口）：

| 场景 | 耗时 | 说明 |
| --- | --- | --- |
| 串行单股 10 只 | 0.390s | 39ms/只，未启用防封延迟 |
| 新浪批量 10 只 | 0.039s | 10 倍加速 |
| 新浪批量 100 只 | 0.046s | 100 条回包，响应 20KB |
| 带默认防封（2-5s） | 2.81s | 单渠道单次批量只付一次延迟 |
