# Architecture Diagram Design Skill

> 设计清晰、准确、可读性强的系统架构图。不是"怎么画Mermaid"，是"怎么设计让人一眼看懂的架构"。

---

## 核心原则（5条）

1. **关系诚实** — 禁止纵向1:1对齐暗示不存在的因果关系
2. **共享服务用总线** — N×M条箭头 → 一条总线
3. **告警/监控独立** — 横切关注点，不是任何业务的子模块
4. **复杂度控制** — 单层≤7节点，整图≤15节点（Miller's Law）
5. **对比度优先** — 深色背景+白字，WCAG AA 4.5:1

---

## 结构（分层按需加载）

```
architecture-diagram-skill/
├── SKILL.md                          # 主orchestrator + 决策树
├── guides/                           # 按需加载的指南
│   ├── principles.md                 # 核心设计原则（详细版）
│   ├── layout-patterns.md            # 5种布局模式
│   ├── color-contrast.md             # 颜色与对比度
│   └── anti-patterns.md              # 7种反模式与修复
├── scripts/                          # 实用脚本
│   ├── contrast_check.py             # WCAG对比度检查
│   └── complexity_check.py           # Mermaid复杂度检查
├── examples/                         # 完整示例
│   └── event-driven-system.md        # 事件驱动系统
└── templates/                        # 模板
    └── architecture-template.md      # 填空式模板
```

**Token优化**：只加载需要的guide（2-5KB），不加载整个skill。

---

## 快速开始

```bash
# 1. 检查你的架构图复杂度
python scripts/complexity_check.py your-diagram.md

# 2. 检查颜色对比度
python scripts/contrast_check.py --bg "#21262d" --fg "#c9d1d9"

# 3. 阅读反模式清单
python -c "print(open('guides/anti-patterns.md', encoding='utf-8').read())"

# 4. 使用模板填空
cp templates/architecture-template.md my-architecture.md
```

---

## 决策树

```
用户请求
  ├── "帮我设计一个XX系统的架构图"
  │     → 读 guides/principles.md
  │     → 读 guides/layout-patterns.md
  │     → 读 templates/architecture-template.md
  │
  ├── "这个架构图哪里有问题"
  │     → 读 guides/anti-patterns.md
  │     → 运行 scripts/complexity_check.py
  │
  ├── "这个颜色在GitHub上能看清吗"
  │     → 读 guides/color-contrast.md
  │     → 运行 scripts/contrast_check.py
  │
  └── "我想看一个事件驱动系统的例子"
        → 读 examples/event-driven-system.md
```

---

## 设计教训

| 常见做法 | 潜在问题 | 工程结论 |
|----------|----------|----------|
| PIL 直接绘制复杂架构图 | 字体、对齐与多分辨率适配成本高 | 优先使用结构化图形描述与渲染器 |
| 纵向 1:1 对齐平级模块 | 读者误判为父子或触发关系 | 平级处理器并排，共享服务用总线 |
| 只写 `fill` 不写 `color` | 深色主题继承白字导致对比度不足 | 同时显式指定填充色与文字色并实测 |
| 把告警嵌套在业务任务下 | 横切关注点被误读为子功能 | 告警与消息、定时任务平级作为事件源 |
| 单图堆砌超过 15 个节点 | 超出工作记忆负荷 | 用 `subgraph` 分组、抽象或拆图 |
