# SUBMISSION: `sci-stat-analysis-interpreter`（统计分析与结果解读 Skill）

- **赛题 ID**：`challenge-c0e1e220`（`ARMI:2611.000144v1`）
- **GitHub 公开仓库**：`https://github.com/hubuyao27-cpu/public/tree/main/challenge-c0e1e220`

---

## 一、好任务（为什么值得做）

科研人员面对的原始数据往往来自带脏数据的实验表格或 SQLite 数据库，痛点从来不是“算不出一个 $p$ 值”，而是**数字之外的可信度与可复核性缺失**：
1. 缺失哨兵（`"NA"`, `"-999"`, 空串）被静默转为 `0` 或无声整行删除；
2. 异常值未经标记和敏感性对照就直接拉偏均值与 Pearson 相关系数；
3. 重复记录不区分“主键录入重复”与“无 ID 表格中可能合法的相同测量值”；
4. 未先做正态性、方差齐性与样本量/零方差诊断就盲套参数检验，或三组比较错用两样本 $t$ 检验、事后多重比较不做校正；
5. 报告只丢出孤立的 $p$ 值，缺乏效应量、方向、95% 置信区间与单位口径，甚至将 $p < 0.05$ 误写成“证明有效”、将 95% CI 误读为个体取值范围；
6. SQLite 导出字段存在混合存储类型（数值与字符串混杂）、单位冲突（如 `mg` vs `ug`）或缺少环境/随机种子记录导致结果无法复算。

本 Skill 聚焦**描述统计、假设驱动的推断统计、效应量与 95% 置信区间、敏感性对照及科研结果解释**，将“数据字典与 SQLite 体检 → 非破坏留痕清洗 → 确定性统计计算 → 科研图表生成与版面自检 → 非阻塞式证据核查”封装为可被 Agent 直接调用的轻量工具链，让每一项统计结论都经得起复算与审稿核查。

---

## 二、好作品（方案架构、用法与适用边界）

### 1. 精简 5 脚本确定性架构

| 阶段 | 文件 | 核心职责 |
| :--- | :--- | :--- |
| Step 1 | `scripts/inspect_case.py` | 实读 `/input/case.json`（递归兼容 `required_fields`/`required`/`fields`（列表或字典）/`properties`/`schema` 并分离 `required_files`）、`/input/task.md` 与 `environment/resources.yaml` 预览，抽取 `case_id`、`output_contract`、文件 SHA256、环境依赖版本；对 CSV/TSV 支持多编码（UTF-8/GB18030/Latin-1）与分隔符探测，对 SQLite 自动执行 `sqlite_master`、`PRAGMA table_info`、`typeof(col)` 混合存储类型检测与元数据/数据字典表预览。 |
| Step 2 | `scripts/profile_and_clean.py` | 非破坏留痕体检与清洗：识别缺失哨兵（含 `pd.NA`/`pd.NaT`，避免误伤连续大值区间内的合法 `9999`，并默认保护 `--group-cols`/`--id-cols` 中的 `"None"`/`"NA"`/`"ND"` 组标签与 `"1A"`/`"1B"` 字母数字编码）、日期时间列、嵌入式单位与混合单位冲突（自动保留 `<col>__unit` 伴生单位列并跳过混量纲异常值误判）、区分主键 ID 重复/冲突 ID 重复与低基数外键（如 `species_id`）及无 ID 全行重复、并行输出 Tukey IQR + Modified-Z (MAD) 异常值标记（JSON 索引示例保留前 50 项，计数与 `no_outliers.csv` 保持全量不截断）；保留原始快照并同步输出 `clean`、`no_outliers`、`dedup_exact` 三套敏感性视图。 |
| Step 3 | `scripts/run_stats.py` | 固定随机种子（默认 `seed=42`）的确定性统计引擎：描述统计（$n=1$ 诚实输出 `sd=se=mean_ci95=null`）、前提假设与结值诊断（含 $n>5000$ D'Agostino-Pearson + 5000 抽样 Shapiro、大样本 $n>300$ Shapiro 过敏提示与 Brown-Forsythe + Bartlett 方差齐性）、自动选法与参数/非参数双轨交叉核验（Student/Welch $t$、Mann-Whitney U、宽表及长表 ID 对齐配对 $t$/Wilcoxon、One-way/Welch ANOVA + Tukey/Games-Howell、Kruskal-Wallis + 结值校正 Dunn 事后检验 + Holm/BH-FDR、Pearson/Spearman/Kendall、OLS + 自动分类编码/重复与零方差剔除/多重共线性与高杠杆 HC3→HC1 回退/Durbin-Watson/VIF/Cook's $D$、$\chi^2$/Fisher 精确检验/稀疏 $r \times c$ Monte Carlo 置换精确检验、单样本检验）、匹配效应量及 95% CI 与同口径效应量/方向一致性的自动敏感性对照（自动跳过与主集逐字节一致的冗余变体）。 |
| Step 4 | `scripts/make_figures.py` | 生成 300 DPI 科研级 PNG 诊断与结果图（组间箱线+散点+均值±95% CI、分布与 Q-Q 图、散点+OLS+95% CI 带、回归残差+Q-Q 诊断图、配对轨迹+差值分布图、列联表比例堆叠柱状图、效应量森林图），内置非阻塞版面自检（尺寸、非空白率、可见文本碰撞检查）。 |
| Step 5 | `scripts/audit_output.py` | 非阻塞建议式（Advisory）审计：核查 `case_id`、`output_contract` 全字段与 `required_files`、`status`/`sources`/`uncertainty`/`change_records` 完整性、绝对/相对产物路径、与 `stats_results.json` 的数值回填一致性、基于 `json.loads(..., parse_constant=...)` 的真非有限数值常量检测（不误报字符串中的 `"NaN"` 日志）及否定语境感知的反模式表述预警。 |

配套文本资源：
- `SKILL.md`：精简清晰的 5 步执行手册与诚实/边界规范；
- `resources/method_decision_matrix.json`：机器可读的方法选型、效应量、CI、图表与解读护栏矩阵；
- `examples/minimal_example.md`：标明为示意的完整合成输入→调用→结构化输出示例。

### 2. 适用条件与不适用边界
- **适用**：表格文件（CSV/TSV/JSON/JSONL/Excel/Parquet）与 SQLite 数据库的探索性描述统计、组间/配对推断、相关与线性回归、分类列联表分析、敏感性分析与科研级结果解读。
- **不适用（主动声明限制，不编造输出）**：实验方案设计、先验样本量/效能估算、论文正文代写；当出现 $n < 3$、组内零方差、单位冲突未确认或数据库损坏时，脚本与规范均要求诚实降级并在 `uncertainty` 中列出需人工确认项。

---

## 三、好效果（本地端到端与红蓝对抗多场景实测验证）

*(以下均为本地独立测试套件 `local_tests/test_suite.py`（共 9 组测试场景，通过 `python -B` 实际执行）上的真实记录，非平台隐藏正式案例或官方榜单成绩；正式对照增益由平台在 3 个固定隐藏案例上统一盲测生成。)*

1. **场景 1 — SQLite 脏数据 + 3 组比较 + 多对相关性（基于 178 行 UCI Wine 注入脏数据构造的 181 行 SQLite 库）**：
   - `inspect_case.py` 准确识别 `data_dictionary` 元数据表及混合 SQLite 存储类型问题；`profile_and_clean.py` 去重 3 条 `sample_id` 重复记录（`181 → 178`），定位缺失哨兵与嵌入式单位并保留异常值于主集；
   - `run_stats.py` 检测到异常值破坏正态性后自动选用 Kruskal-Wallis $H$ + 结值校正 Dunn 事后检验（含 Holm / BH-FDR）与 Games-Howell 对照，并对全部相关对输出含效应量与方向一致性的 `no_outliers` 敏感性对照；
   - `make_figures.py` 产出 300 DPI PNG 且 `all_passed=True`（经目视核查无重叠与截断）；`audit_output.py` 验证否定式免责表述零误报及数值回填命中，返回 `passed=True, errors=0, warnings=0`。
2. **场景 2 — 大样本（1,030 行）异方差回归 + 配对比较 + 单样本检验 + 复现性核验**：
   - Breusch-Pagan 自动切换至 `HC3_heteroscedasticity_robust`，输出 VIF、Durbin-Watson、Cook's $D$、回归残差/Q-Q 诊断图及配对轨迹图；同种子（`--seed 42`）两次运行产出 JSON 的 SHA256 **逐字节完全一致**。
3. **场景 3 — 契约 Schema 与反模式护栏验证**：
   - 验证 JSON Schema 风格 `output_contract` 解析、占位符硬报错、裸 $p$ 值缺效应量预警、未否定过声明（`proves efficacy` / `证明有效`）捕获与合法否定式免责表述零误报。
4. **场景 4–6 — 极端统计边界与数据清洗陷阱压测**：
   - 覆盖 $n < 3$（含 $n=3$ Fisher-$z$ CI 返回 `null` 而非零宽假区间）、同值/异值零方差组（`Hedges' g = null`、3 组全相同不触发 `kruskal ValueError`）、高结值（Likert 1–3）Dunn 校正、非均衡异方差正态 3 组自动选 Welch ANOVA + Games-Howell、完全共线性 + 常量预测变量 + 分类因子 + 高杠杆异常点 OLS（含经典同方差 OLS 修复 Pandas Series 索引问题）、长表 `subject_id` 配对对齐（含脱落与重复单元格标记）、稀疏 $3 \times 3$ 列联表确定性 Monte Carlo 置换精确检验（2000 次置换同种子 SHA256 一致）、低基数外键（`species_id`）防误去重、ISO 日期防误判带单位数值、分号 UTF-8-BOM 编码、冲突 ID 重复告警、>50 异常行全量不截断敏感性视图、损坏 SQLite 优雅降级及数值回填失配预警。
5. **场景 7–9 — 预算防冗余、CLI 一致性、EGM 边界回归与 Preflight 合规检查**：
   - 验证与主集逐字节相同的敏感性文件自动跳过（`identical_to_primary_skipped`）、缺失敏感性文件优雅记录不崩溃、正文出现普通英文单词 `"placeholder"` 或清洗日志中 `"coerced to NaN"` 不误报、真实非有限 JSON 常量报错、5 个脚本全部 CLI 参数与 `SKILL.md` / `minimal_example.md` 100% 匹配；
   - 专项回归覆盖混单位 `<col>__unit` 保留并跳过混量纲异常值、字典型 `output_contract.fields` / 嵌套 `schema` / `required_files` 解析、`--group-cols`/`--id-cols` 保护 `"None"`/`"NA"`/`"ND"` 组标签与 `"1A"`/`"1B"` 编码、`pd.NA`/`pd.NaT` 识别、空表 SQLite 优雅报错、配对长表 `level_b=0` 零值不丢失、敏感性分析同口径效应量对照、$n=1$ 描述统计 `sd/se/ci=null`、OLS 重复/目标/名为 `const`/非 RangeIndex 预测变量防御、`n>5000` D'Agostino-Pearson 与 Bartlett 齐性检验；
   - 全包 11 个纯 UTF-8 文本文件（远低于 50 文件 / 2 MB 限制），零二进制/非白名单后缀、零 `__pycache__`/`.pyc`、零凭证泄露。
