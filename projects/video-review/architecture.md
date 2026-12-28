# 视频校对架构：事实、候选与决定的边界

## 数据流与不可跨越的边界

```mermaid
graph TD
    subgraph 本地证据准备
        A[原始音视频] --> B[本地 ASR 转写]
        A --> C[关键帧抽取与画面 OCR]
    end

    subgraph 离线规划
        B --> P[确定性批次计划]
        C --> P
        P --> P1[目标段与只读上下文分离]
        P --> P2[证据状态与预算上限]
    end

    subgraph 独立对照执行
        P --> R1[纯文本复核组]
        P --> R2[文本与关键帧复核组]
    end

    subgraph 证据与人工闭环
        R1 --> V[候选 Schema 与证据白名单校验]
        R2 --> V
        V --> L[候选账本与按模式 stale 判定]
        L --> D[人工回听与决定记录]
        D --> W[仅最新 accepted 或 edited 可应用]
        W --> O[受保护的正式校订与溯源记录]
    end
```

## 模块职责

| 层 | 隐藏的内部复杂度 | 对外暴露的最小接口 |
|---|---|---|
| `planning.py` | 窗口与行数分组、前后容差配帧、帧去重与字节上限、稳定批次 ID、硬预算门控 | `ReviewPlanner.build(...)` 与 `BudgetLedger.begin_attempt(...)` |
| `evidence.py` | 严格字段白名单、证据归属与 CID 校验、人工决定优先级、过期隔离与冲突保护 | `validate_response(...)` 与 `ReviewLedger` |
| 生产外部适配（未公开） | 图像 EXIF 校正与派生、文件锁与原子落盘、SSE 流式拼接、端点身份核验 | 只向规划与账本层返回不可变对象 |

## 关键状态迁移

1. **运行与候选**：`planned → running → completed / partial_failed`；批次成功回执重复到达时幂等返回原结果，不重复写入候选。
2. **人工决定**：`accepted` 使用候选文本，`edited` 使用审核者改写文本（必须附理由），`rejected` 仅留痕不可应用；同一候选只认序号最新的决定。
3. **应用前置检查**：`stale == false`、`superseded == false`、运行未过期、当前素材指纹一致、原文 SHA-256 一致、与既有校订不冲突，任一失败即整体抛错关闭。
