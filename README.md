# AI Agent Showcase — 从需求到可验证系统

> 从模糊业务需求出发，完成方案设计、工程实现、故障约束与离线验证。这里展示可公开的工程核心，不公开生产凭据、账户信息或内部运维配置。

## 重点项目

### 1. 多市场自治交易 Agent：QQQ 与加密货币

一套共享决策内核，通过市场配置隔离加密货币与美股指数映射合约，支持多模型独立组合。重点不是预测收益率，而是让模型判断在真实执行边界中保持可审计、可恢复、可停止。

- **多市场证据**：加密货币使用自身多周期行情；QQQUSDT 使用实际合约行情，并将 NQ 期货作为独立参考证据。
- **完整入场工作流**：区域等待、收盘确认、突破跟随、失败反抽；最多两批，共享同一风险包络。
- **事件驱动复核**：入场到价、持仓关键位、一次性定时复核、连续短窗口和官方宏观数据发布。
- **崩溃恢复**：模型请求、原始响应、校验结果与执行交接分阶段持久化；未知结果失败关闭，不盲目重放。
- **事实分离**：计划布置、到价唤醒、复核通过、委托接受、实际成交分别记录，不把“布置”当成“开仓”。

[项目说明](projects/04-autonomous-trading/README.md) · [架构图](projects/04-autonomous-trading/architecture.md) · [公开核心代码](src/trading_agent/) · [离线测试](tests/)

### 2. A 股盘前研究流水线

每个交易日生成盘前研究报告：全市场连涨候选筛选、五源新闻证据分析、模型评分与风险闸门、盘后回填结算。

- **版本化数据集**：历史基线与每日增量分离，读取附回执哈希，数据可追溯到供应商响应。
- **新闻证据链**：双条件时间窗口、发布时间核验分级、跨源转载重叠测量；缺失信息必须明示。
- **模型调用纪律**：一次性无状态请求，输入 packet hash 可追溯；独立复核减少锚定。
- **回填统计纪律**：未到期样本为 `pending`，无法解析样本为 `unresolved`，不置零、不混入已结算结果。
- **失败规则**：输出 `partial/failed` 并保留现场，禁止把缺失数据包装成完整结果。

代码导览：[报告主链路](src/financial/preopen_report.py) · [新闻窗口](src/financial/news_window.py) · [冻结量表预评](src/financial/score_prescreen.py) · [逐只评审](src/financial/p0a8_review.py) · [回填结算](src/financial/p1a3_backfill.py) · [公开架构边界](src/financial/FINANCE_RUNTIME_INDEX.md)

> 早期金融信号系统已经退役，仅保留作演进对照；历史收益数字不再作为当前项目能力或业绩证明。

## 其他工程示例

| 项目 | 场景 | 展示重点 | 边界 |
|---|---|---|---|
| [社区学习 Agent](src/community/) | 社区内容生成与互动 | 动态素材、质量门、限流、A/B 实验 | 需要自行配置平台接口 |
| [Agent 调度器](src/agent-orchestration/) | 事件驱动任务调度 | 路由、优先级、状态机、插件注册 | 教学演示，非生产调度保证 |
| [持续学习 Agent](src/self-improving/) | 从用户纠正提取规则 | 模式聚类、置信度门槛、规则演进 | 本地文件演示 |
| [RAG 知识库](src/rag-knowledge-base/) | 本地向量检索 | Embedding、FAISS、Top-K 评测 | 模型需另行下载 |
| [数据清洗流水线](src/dataset-cleaning/) | 数据质量处理 | 分阶段规则与质量评分 | 示例数据集 |
| [模型评测框架](src/model-evaluation/) | 多模型对比 | 质量、幻觉、延迟、成本记录 | 结果为演示数据 |

## 技术栈

- **数据工程**：PostgreSQL、SQLite WAL、Parquet、BaoStock、回执哈希。
- **AI / 检索**：可配置 LLM API、Sentence-Transformers、FAISS。
- **架构**：深模块、端口适配、配置即代码、失败关闭、幂等恢复。
- **验证**：标准库单元测试、合成对抗样本、确定性金样、离线冒烟测试。

## 快速运行

多市场交易作品只依赖 Python 标准库，不访问网络，也不会提交订单：

```bash
python3 -m unittest \
  tests/test_trading_contract.py \
  tests/test_trading_lifecycle.py \
  tests/test_trading_market_evidence.py \
  tests/test_trading_entry_workflow.py \
  tests/test_trading_timed_review.py

python3 src/trading_agent/demo.py
```

其他离线测试：

```bash
python3 tests/test_news_window.py
python3 tests/test_trade_calendar.py
python3 tests/test_preopen_guard.py
python3 src/agent-orchestration/scheduler.py
```

完整依赖仅在其他示例需要时安装：

```bash
python3 -m pip install -r requirements.txt
```

## 公开与验证边界

- 本仓库是可公开阅读的作品集，不包含生产数据库、真实账户配置、API Key、Cookie、通知地址或内部调度凭据。
- 金融生产链路依赖外部数据库和调度环境；展示代码用于说明核心契约，不代表 clone 后即可恢复完整生产系统。
- 交易示例使用合成数据；不展示未经独立核验的收益，不构成投资建议，也不保证交易所规则或接口持续可用。
- 文档中的“生产验证”只描述对应日期的工程验收，不等于未来可用性、盈利能力或无故障承诺。
