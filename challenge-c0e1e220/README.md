# `sci-stat-analysis-interpreter` — 统计分析与结果解读 Harbor Skill

面向 **Agentic Science Playground — 统计分析与结果解读（`challenge-c0e1e220` / `ARMI:2611.000144v1`）** 的可复现科研统计分析与结果解读 Skill。

## 核心能力
- **Schema 与 SQLite 优先体检（`scripts/inspect_case.py`）**：自动读取 `/input/case.json`（递归兼容 `required_fields`/`required`/`fields`（列表或字典）/`properties`/`schema` 契约并区分 `required_files`）、`/input/task.md`、`environment/resources.yaml` 预览、数据字典表、SQLite `PRAGMA table_info` 与 `typeof(col)` 存储类型分布（捕获数值混杂字符串与损坏库），支持 UTF-8/GB18030/Latin-1 编码与分隔符探测，记录输入 SHA256 与运行环境版本。
- **非破坏留痕清洗（`scripts/profile_and_clean.py`）**：识别缺失哨兵（含 `pd.NA`/`pd.NaT`，避免误伤连续大值区间内的合法 `9999`，并默认保护 `--group-cols`/`--id-cols` 中的 `"None"`/`"NA"`/`"ND"` 合法组标签与 `"1A"`/`"1B"` 字母数字编码）、日期时间列、嵌入式单位与混合单位冲突（自动保留 `<col>__unit` 逐行单位伴生列并跳过混量纲异常值误判）、区分主键 ID 重复/冲突 ID 重复与低基数外键（如 `species_id`）及无 ID 全行重复、并行输出 Tukey IQR + Modified-Z (MAD) 异常值标记（JSON 索引示例展示前 50 项，计数与 `no_outliers.csv` 全量不截断）；保存原始快照与 `clean` / `no_outliers` / `dedup_exact` 三套敏感性视图。
- **确定性统计引擎（`scripts/run_stats.py`）**：固定随机种子（`seed=42`），覆盖描述统计（$n=1$ 诚实输出 `sd=se=mean_ci95=null`）、正态性（含 $n>5000$ D'Agostino-Pearson + 5000 抽样 Shapiro）/Brown-Forsythe + Bartlett 方差齐性/结值（ties）诊断、自动选法与参数/非参数交叉核验（Student/Welch $t$、Mann-Whitney U、宽表及长表 ID 对齐配对 $t$/Wilcoxon、One-way/Welch ANOVA + Tukey/Games-Howell、Kruskal-Wallis + 结值校正 Dunn 事后检验 + Holm/BH-FDR、Pearson/Spearman/Kendall、OLS + 自动分类编码/重复与零方差剔除/多重共线性与高杠杆 HC3→HC1 回退/Durbin-Watson/VIF/Cook's $D$、$\chi^2$/Fisher 精确检验/稀疏 $r \times c$ Monte Carlo 置换精确检验、单样本检验）、匹配效应量与 95% 置信区间及同口径效应量/方向一致性的敏感性对照（自动跳过与主集逐字节相同的冗余变体）。
- **科研图表与非阻塞版面自检（`scripts/make_figures.py`）**：导出 300 DPI PNG 诊断与结果图（组间箱线+散点+均值±95% CI、分布与 Q-Q 图、散点+OLS+95% CI 带、回归残差+Q-Q 诊断图、配对轨迹+差值分布图、列联表比例堆叠柱状图、效应量森林图），自动校验分辨率、非空白率与可见标签碰撞。
- **建议式结果审计（`scripts/audit_output.py`）**：校验 `case_id`、`output_contract` 全字段与 `required_files`、`status`/`sources`/`uncertainty`/`change_records`、相对/绝对产物路径、基于 `json.loads(..., parse_constant=...)` 的真 JSON `NaN`/`Infinity` 数值常量检测（不误报字符串中的 `"NaN"` 清洗日志）、与 `stats_results.json` 的数值回填一致性及否定语境感知的统计解读护栏，不卡死执行流。

## 目录结构
- [SKILL.md](./SKILL.md)：Agent 主指令与 5 步标准工作流
- [SUBMISSION.md](./SUBMISSION.md)：赛题提交说明（好任务 / 好作品 / 好效果）
- [GITHUB_URL.txt](./GITHUB_URL.txt)：公开作品链接声明
- [resources/method_decision_matrix.json](./resources/method_decision_matrix.json)：检验方法、效应量、CI 与解读护栏矩阵
- [examples/minimal_example.md](./examples/minimal_example.md)：最小可复现调用示例（合成示意）
- `scripts/`：5 个确定性 Python 工具脚本（依赖 `numpy`, `scipy`, `pandas`, `statsmodels`, `matplotlib`, `sqlite3`）
