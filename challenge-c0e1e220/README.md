# `sci-stat-analysis-interpreter` — 统计分析与结果解读 Harbor Skill

面向 **Agentic Science Playground — 统计分析与结果解读（`challenge-c0e1e220` / `ARMI:2611.000144v1`）** 的可复现科研统计分析与结果解读 Skill。

## 核心能力
- **Schema 与 SQLite 优先体检（`scripts/inspect_case.py`）**：自动读取 `/input/case.json`、`/input/task.md`、数据字典表、SQLite `PRAGMA table_info` 与 `typeof(col)` 存储类型分布（捕获数值混杂字符串与损坏库），记录输入 SHA256 与运行环境版本。
- **非破坏留痕清洗（`scripts/profile_and_clean.py`）**：识别缺失哨兵（`NA` / `-999` / 空串等）、嵌入式单位与混合单位冲突、区分 ID 重复与无 ID 全行重复、并行输出 Tukey IQR + Modified-Z (MAD) 异常值标记；保存原始快照与 `clean` / `no_outliers` / `dedup_exact` 三套敏感性视图。
- **确定性统计引擎（`scripts/run_stats.py`）**：固定随机种子（`seed=42`），覆盖描述统计、正态性/Brown-Forsythe 方差齐性诊断、自动选法与参数/非参数交叉核验（Student/Welch $t$、Mann-Whitney U、配对 $t$/Wilcoxon、One-way/Welch ANOVA + Tukey/Games-Howell、Kruskal-Wallis + Holm/BH-FDR、Pearson/Spearman/Kendall、OLS + BP 异方差 HC3 稳健标准误/VIF/Cook's $D$、$\chi^2$/Fisher 精确检验）、匹配效应量与 95% 置信区间及自动敏感性对照。
- **科研图表与非阻塞版面自检（`scripts/make_figures.py`）**：导出 300 DPI PNG 诊断与结果图，自动校验分辨率、非空白率与可见标签碰撞。
- **建议式结果审计（`scripts/audit_output.py`）**：校验 `case_id`、`output_contract`、`status`/`sources`/`uncertainty`/`change_records` 与统计解读护栏，不卡死执行流。

## 目录结构
- [SKILL.md](./SKILL.md)：Agent 主指令与 5 步标准工作流
- [SUBMISSION.md](./SUBMISSION.md)：赛题提交说明（好任务 / 好作品 / 好效果）
- [GITHUB_URL.txt](./GITHUB_URL.txt)：公开作品链接声明
- [resources/method_decision_matrix.json](./resources/method_decision_matrix.json)：检验方法、效应量、CI 与解读护栏矩阵
- [examples/minimal_example.md](./examples/minimal_example.md)：最小可复现调用示例（合成示意）
- `scripts/`：5 个确定性 Python 工具脚本（依赖 `numpy`, `scipy`, `pandas`, `statsmodels`, `matplotlib`, `sqlite3`）
