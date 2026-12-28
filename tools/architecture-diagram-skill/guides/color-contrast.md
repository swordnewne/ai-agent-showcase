# 颜色与对比度

> 颜色不是装饰，是信息。对比度不够=信息丢失。

---

## 核心规则

### 规则1：深色背景+浅色文字（GitHub Dark Mode）

GitHub默认Dark Mode的阅读环境：
- 背景：`#0d1117`
- 默认文字：白色

**所以**：
```
❌ 只写 fill 不写 color = 文字颜色继承主题，深色模式下白字落在浅色方块上
✅ classDef / style 同时显式指定 fill 与 color，并核对两者对比度
```

### 规则2：WCAG 2.1 对比度标准

| 等级 | 对比度 | 用途 |
|------|--------|------|
| AA | 4.5:1 | 正文文字（最小标准） |
| AAA | 7:1 | 小号文字（最佳标准） |

**计算公式**：
```
对比度 = (L1 + 0.05) / (L2 + 0.05)
其中 L = 相对亮度
```

### 规则3：色盲友好

不要只用颜色区分状态，要配合：
- 形状（圆角/直角）
- 边框样式（实线/虚线）
- 文字标注

```
❌ 红色=失败，绿色=成功（红绿色盲看不清）
✅ 红色+❌=失败，绿色+✅=成功
```

---

## 推荐配色（GitHub Dark Mode优化）

### 主色调

| 用途 | 背景色 | 文字色 | 对比度 |
|------|--------|--------|--------|
| 事件/输入 | `#1f6feb` (蓝) | `#ffffff` | 4.63:1（AA） |
| 处理/路由 | `#f0883e` (橙) | `#000000` | 8.30:1（AAA） |
| 业务模块 | `#3fb950` (绿) | `#000000` | 8.27:1（AAA） |
| 数据服务 | `#a371f7` (紫) | `#000000` | 6.26:1（AA） |
| 数据服务（白字版） | `#6d28d9` (深紫) | `#ffffff` | 7.10:1（AAA） |
| 基础设施 | `#484f58` (灰) | `#ffffff` | 8.28:1（AAA） |
| 存储 | `#21262d` (深灰) | `#c9d1d9` | 9.86:1（AAA） |

### Mermaid classDef定义

```mermaid
classDef event fill:#1f6feb,stroke:#fff,color:#fff
classDef router fill:#f0883e,stroke:#fff,color:#000
classDef business fill:#3fb950,stroke:#fff,color:#000
classDef data fill:#a371f7,stroke:#fff,color:#000
classDef infra fill:#484f58,stroke:#fff,color:#fff
classDef storage fill:#21262d,stroke:#8b949e,color:#c9d1d9
```

---

## 禁用颜色

| 颜色 | 问题 | 替代 |
|------|------|------|
| 浅色填充但不指定 `color` | 深色主题继承白字时对比度不足 2:1 | 显式写 `color:#000000` 或换深底白字 |
| 中间亮度填充配白字（如 `#a371f7`） | 白字对比度 3.35:1，未达 AA | 改用 `#000000`（6.26:1）或 `#6d28d9` 底白字 |
| `#ffff00` (纯黄) | 刺眼 | `#d29922` (琥珀) |
| 纯红 `#ff0000` | 警告感过强 | `#f85149` (GitHub红) |

---

## 对比度检查工具

### 在线工具
- [WebAIM Contrast Checker](https://webaim.org/resources/contrastchecker/)
- [Coolors Contrast Checker](https://coolors.co/contrast-checker)

### 本地脚本

```bash
# 检查两个颜色的对比度
python scripts/contrast_check.py --bg "#21262d" --fg "#c9d1d9"
```

---

## 实测教训

| 错误写法 | 原因 | 修复 |
|------|------|------|
| `style C fill:#f9f`（不写 `color`） | GitHub Dark Mode 继承白字 `#ffffff`，与 `#f9f` 对比度仅 1.87:1 | 改为 `fill:#f9f,color:#000000`（11.25:1）或深底白字 |
| `classDef data fill:#a371f7,color:#fff` | 白字与 `#a371f7` 对比度仅 3.35:1，低于 AA 的 4.5:1 | 改为 `color:#000`（6.26:1） |
