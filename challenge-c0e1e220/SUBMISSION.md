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
| Step 1 | `scripts/inspect_case.py` | 实读 `/input/case.json` 与 `/input/task.md`，抽取 `case_id`、`output_contract`、文件 SHA256、环境依赖版本；对 SQLite 自动执行 `sqlite_master`、`PRAGMA table_info`、`typeof(col)` 混合存储类型检测与元数据/数据字典表预览。 |
| Step 2 | `scripts/profile_and_clean.py` | 非破坏留痕体检与清洗：识别缺失哨兵、嵌入式单位与混合单位冲突、区分 ID 重复与无 ID 全行重复、并行输出 Tukey IQR + Modified-Z (MAD) 异常值标记；保留原始快照并同步输出 `clean`、`no_outliers`、`dedup_exact` 三套敏感性视图。 |
| Step 3 | `scripts/run_stats.py` | 固定随机种子（默认 `seed=42`）的确定性统计引擎：描述统计、前提假设诊断（含大样本 $n>300$ Shapiro 过敏提示与 Brown-Forsythe 方差齐性）、自动选法与参数/非参数双轨交叉核验（Student/Welch $t$、Mann-Whitney U、配对 $t$/Wilcoxon、One-way/Welch ANOVA + Tukey/Games-Howell、Kruskal-Wallis + Holm/BH-FDR、Pearson/Spearman/Kendall、OLS + BP 异方差自动切换 HC3/VIF/Cook's $D$、$\chi^2$/Fisher 精确检验）、匹配效应量（Hedges' $g$、Cliff's $\delta$/rank-biserial $r$、Hodges-Lehmann、$\omega^2$/$\eta^2$/$\epsilon^2$、Cramér's $V$、OR）及 95% CI 与自动敏感性对照。 |
| Step 4 | `scripts/make_figures.py` | 生成 300 DPI 科研级 PNG 诊断与结果图（组间箱线+散点+均值±95% CI、分布与 Q-Q 图、散点+OLS+95% CI 带、效应量森林图），内置非阻塞版面自检（尺寸、非空白率、可见文本碰撞检查）。 |
| Step 5 | `scripts/audit_output.py` | 非阻塞建议式（Advisory）审计：核查 `case_id`、`output_contract` 全字段、`status`/`sources`/`uncertainty`/`change_records` 完整性、NaN/占位符排查及反模式表述预警（如“证明有效”“个体取值范围”）。 |

配套文本资源：
- `SKILL.md`：精简清晰的 5 步执行手册与诚实/边界规范；
- `resources/method_decision_matrix.json`：机器可读的方法选型、效应量、CI、图表与解读护栏矩阵；
- `examples/minimal_example.md`：标明为示意的完整合成输入→调用→结构化输出示例。

### 2. 适用条件与不适用边界
- **适用**：表格文件（CSV/TSV/JSON/JSONL/Excel/Parquet）与 SQLite 数据库的探索性描述统计、组间/配对推断、相关与线性回归、分类列联表分析、敏感性分析与科研级结果解读。
- **不适用（主动声明限制，不编造输出）**：实验方案设计、先验样本量/效能估算、论文正文代写；当出现 $n < 3$、组内零方差、单位冲突未确认或数据库损坏时，脚本与规范均要求诚实降级并在 `uncertainty` 中列出需人工确认项。

---

## 三、好效果（本地端到端多场景实测验证）

*(以下均为本地独立测试夹具上的真实执行记录，非平台隐藏正式案例或官方榜单成绩；正式对照增益由平台在 3 个固定隐藏案例上统一盲测生成。)*

1. **场景 1 — SQLite 脏数据 + 3 组比较 + 相关性（基于 178 行 UCI Wine 注入脏数据构造的 181 行 SQLite 库）**：
   - `inspect_case.py` 准确识别 `data_dictionary` 元数据表及 `wine_measurements` 中的 SQLite 混合存储类型问题（`issues=2`）；
   - `profile_and_clean.py` 自动去重 3 条 `sample_id` 重复记录（`181 → 178`），定位 `alcohol` 2 个缺失哨兵（`"NA"`, `-999`）及 1 条带单位字符串（`"13.45 %vol"`），保留主集中的 11 行异常值并自动生成 `no_outliers` 敏感性视图；
   - `run_stats.py` 检测到异常值破坏正态性后自动选用 Kruskal-Wallis $H$ + Holm/BH-FDR 事后校正，同时给出 $\omega^2$ / $\epsilon^2$ 与 Bootstrap 95% CI，敏感性分析自动验证剔除异常值后结论方向与显著性一致；相关性分析同步揭示异常值如何将 Pearson $r$ 拉低至 `0.213` 而 Spearman $\rho$ 维持稳健 `0.605`；
   - `make_figures.py` 生成 6 张 300 DPI PNG 图表且版面自检 `all_passed=True`（经目视核查无文字重叠与截断）；`audit_output.py` 返回 `passed=True, errors=0, warnings=0`。
2. **场景 2 — 大样本（1,030 行）异方差回归 + 配对比较 + 复现性核验**：
   - Breusch-Pagan 检验自动触发 `HC3_heteroscedasticity_robust` 稳健标准误，并完整输出 VIF、残差正态性与 Cook's $D$ 强影响点计数；
   - 相同 `--seed 42` 两次独立运行产出 JSON 的 SHA256 **逐字节完全一致**，验证确定性可复算。
3. **场景 3 — 极端边界与异常输入压力测试**：
   - 损坏 SQLite 文件被优雅标记为 `status="db_error"` 而非崩溃；混合单位（`mg` vs `ug`）、60% 高缺失率与零方差列均触发显式告警；稀疏 2×2 列联表（期望频数 `< 5`）自动切换至 Fisher 精确检验，全量输出零 `NaN`/`Infinity` 非法字面量。
4. **提交包 Preflight 合规检查**：全包纯 UTF-8 文本文件（11 个文件，总计约 142 KB，远低于 50 文件 / 2 MB 限制），零二进制文件、零非白名单裸数据后缀、零凭证泄露。
