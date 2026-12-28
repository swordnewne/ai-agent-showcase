# Repository Guide for Agents

- 本仓库是简历/作品集性质的公开工程展示仓，主内容位于 `projects/`、`src/` 与 `tests/`；`tools/architecture-diagram-skill/` 为独立的可复用架构图 Skill。
- 修改前阅读对应项目的 README 与架构说明，不要从 Git 历史恢复已清理的旧社区页或运维脚本。
- 公开代码默认只依赖 Python 标准库、离线运行，不访问网络，不写真实平台。
- 禁止提交凭据、账户信息、客户音频/词表、任务 ID、内部路径与生产数据库。
- 不新增收益、胜率或准确率宣传；测试数不得表述为业务准确率。
- 文档遵循中文全角标点，代码标识使用反引号，事实边界集中放在各页末尾“验证与公开边界”小节。
- 修改代码或文档后运行：
  `python3 -m unittest discover -s tests -p "test_*.py"`
