# 多市场自治交易 Agent 架构

```mermaid
graph LR
    subgraph Evidence[证据与事件]
        C[加密货币行情]
        Q[QQQUSDT 执行行情]
        N[NQ 只读参考]
        M[官方宏观发布]
        T[价格与时间触发器]
    end

    subgraph Core[共享决策内核]
        P[证据准备与时间门禁]
        L[持久化决策生命周期]
        D[动作契约与字段校验]
        R[最新结构复核]
    end

    subgraph Boundary[确定性执行边界]
        W[入场工作流与风险包络]
        A[账户与最小下单量检查]
        E[订单执行端口]
        O[委托与成交回执]
    end

    C --> P
    Q --> P
    N --> P
    M --> P
    T --> P
    P --> L --> D --> R --> W --> A --> E --> O
    O --> P
```

## 五类事实不能合并

```text
计划已布置
  ≠ 到价或定时事件已触发
  ≠ Agent 已复核并允许执行
  ≠ 交易所已接受委托
  ≠ 委托已真实成交
```

通知、恢复和绩效统计必须读取对应事实，不能用前一个事实推断后一个事实。

## 决策恢复

```mermaid
stateDiagram-v2
    [*] --> requesting: 证据与请求先落库
    requesting --> response_received: 原始响应落库
    requesting --> failed: 中断或结果未知，禁止盲重试
    response_received --> validated: 离线校验通过
    response_received --> failed: 校验失败
    validated --> completed: 执行结果明确
    validated --> failed: 执行失败关闭
```

## 依赖策略

- **纯进程内**：字段校验、状态迁移、风险包络、时间预算和价格映射。
- **本地可替代**：SQLite 保存计划、事件、租约和恢复状态；测试使用内存或临时数据库。
- **端口适配**：模型、行情、账户和执行器通过接口注入，核心模块不直接访问网络。
- **外部服务**：生产适配器保持私有；公开测试使用可编程 Mock 和合成事件。

## 非目标

不引入通用微服务、消息队列或事件溯源框架；不把风控规则改写成模型自我声明；不通过公开展示仓提供一键实盘能力。
