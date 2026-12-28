# A 股盘前研究：公开代码导览

[项目说明](../../projects/a-share-research/README.md) · [架构图](../../projects/a-share-research/architecture.md)

本文件列出公开展示的主链路源码。它是代码导览，不是生产部署手册；内部主机路径、数据库凭据、调度配置和交付地址不属于公开内容。

## 调用链

1. `trade_calendar` 验证交易日覆盖，`preopen_runs` 读取上一次有效运行的新闻截止点；
2. `news_window` 组织双条件新闻窗口并去重；
3. `rising_streak` 在点时历史数据上筛选候选并检查完整性；
4. `preopen_report` 生成输入快照并记录哈希；
5. `score_prescreen` 执行冻结量表预评，`p0a8_review` 执行逐只模型评审、条件复核与风险闸门；
6. `preopen_guard` 负责运行锁、报告回执与交付确认；
7. `p1a3_backfill` 按窗口、费用模型和不可成交状态回填样本。

## 核心模块

| 模块 | 职责 |
|---|---|
| [`trade_calendar.py`](trade_calendar.py) | 交易日历读取、年份覆盖与完整性校验 |
| [`news_window.py`](news_window.py) | 新闻时间窗口与条目去重 |
| [`rising_streak.py`](rising_streak.py) | 点时候选筛选与历史完整性检查 |
| [`preopen_report.py`](preopen_report.py) | 报告主链路、输入快照与证据整理 |
| [`score_prescreen.py`](score_prescreen.py) | 冻结量表纯脚本预评 |
| [`p0a8_review.py`](p0a8_review.py) | 无状态模型评审、复核与风险闸门 |
| [`preopen_guard.py`](preopen_guard.py) / [`preopen_runs.py`](preopen_runs.py) | 运行守卫、持久化运行记录与投递回执 |
| [`p1a3_backfill.py`](p1a3_backfill.py) / [`fee_model.json`](fee_model.json) | 前瞻回填、费用与样本状态 |

目录中其余 Python 文件是上述主链路直接依赖的数据、市场日历或证据辅助模块。

## 验证口径

离线测试使用临时文件、合成响应与 Mock，覆盖新闻窗口、交易日历和交付守卫。它们证明公开代码的契约行为，不替代生产数据验收，也不代表策略收益。
