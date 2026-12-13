# Submission Overview — `sci-multistep-data-analysis` (`agent-6aefb2fd`)

## 好任务（Why This Task Matters）

真实科研数据分析很少是单步编程题，而是一条高度耦合的多步骤链路：**多源数据/SQLite 导入与字段对齐 → 缺失/异常/重复清洗 → 假设前提校验与推断统计 → 图表选型与视觉核查 → 报告撰写与数字回填**。

基础 Agent 在该链路中普遍存在五类高发失效：
1. **口径断层与静默失真**：未读取数据字典即直接建模，把 `NA` / `-999` / `<LOD` 静默填成 `0` 或无记录删行，导致下游样本量与均值整体偏移；
2. **方法误用与只报 p 值**：跳过正态性与方差齐性检验，对偏态小样本硬套参数 t 检验/ANOVA，多组比较不做多重校正，且缺失效应量与 95% 置信区间；
3. **图文与正文脱节**：报告正文手写取整数字与底层计算结果不一致，或图表出现坐标轴无单位、标签重叠、边缘裁切；
4. **SQLite/多表过程黑盒**：查询语句、输入文件哈希、随机种子与包版本未留痕，他人无法复算核对；
5. **异常输入崩溃或编造**：遇到空表、缺列、零方差组或非数值混排时直接报错中断或硬凑结论。

本作品面向 Harbor 沙箱内受 `64 步 / 900 秒` 约束的执行 Agent，提供一套确定性、可审计、非阻塞的轻量多步骤分析工具包，让“算出来的数字、画出来的图、写进报告的结论”全程同源可复核。

---

## 好作品（Architecture, Workflow & Usage）

本 Skill 采用经过实战验证的 **5 脚本正交架构**（仅依赖标准库 + 沙箱预装 `numpy`/`pandas`/`scipy`/`matplotlib`/`sqlite3`），全链路遵循“确定性脏活进脚本、日志克制省步数、审计非阻塞（Advisory）”设计：

1. **`scripts/inspect_case.py`（输入探测与契约解析）**：
   - 自动解析 `/input/case.json`、`task.md` 及 `/input` 下全部 CSV/TSV/Excel/JSON/SQLite 文件（SQLite 采用只读 URI 模式 `mode=ro` 防篡改）；
   - 输出编码、分隔符、缺失哨兵分布、近似/精确重复数、DDL、环境版本及 `output_contract` 字段清单到 `/app/work/case_brief.json`。
2. **`scripts/clean_and_audit.py`（可逆清洗与字段级审计）**：
   - 按显式规则（或默认保守仅标记模式）执行列重命名、可逆单位换算、缺失/检出限（`<LOD`/`ND`）/真值 `0` 严格分流、精确与规范化主键去重、IQR/MAD/物理边界异常值**标记而非盲删**；
   - 输出 `cleaned_data.csv` 与 `cleaning_audit.json`（含原始与清洗后 SHA-256、行列变化明细与未解析异常值样本）。
3. **`scripts/run_analysis.py`（假设校验统计引擎与只读 SQL 留痕）**：
   - 支持单次 `--spec` 批量执行描述统计（含均数 t-CI 与中位数 bootstrap 95% CI）、两组/多组比较、相关性与 OLS 回归诊断；
   - 自动执行 Shapiro-Wilk / D'Agostino-Pearson 正态性检验、Brown-Forsythe Levene 方差齐性检验及零方差/小样本守卫，自动路由主检验（Welch t / Mann-Whitney U / ANOVA / Alexander-Govern / Kruskal-Wallis）并附灵敏度检验；
   - 多组两两比较同时给出 **Holm-Bonferroni** 与 **Benjamini-Hochberg FDR** 校正 p 值，并强制绑定匹配效应量（Hedges' $g$、Cliff's $\delta$、$\eta^2$、$\omega^2$、$\epsilon^2$、Pearson $r$ 95% CI / Spearman $\rho$）与 OLS 诊断（残差正态性、Breusch-Pagan 异方差检验、VIF 共线性）；
   - 所有关键数值自动注册到 `facts` 字典，供下游报告回填核对。
4. **`scripts/plot_and_check.py`（数据绑定出图与轻量视觉自检）**：
   - 直接从清洗数据绘制 300 DPI 色盲安全（Okabe-Ito）科研图（分组箱线+散点+均值±95% CI、散点+OLS 拟合置信带、相关性热图、分布直方图），自动标注样本量 `n=...` 与误差棒语义；
   - 内置 Canvas 文本边界框（Text bbox）重叠/越界扫描与保存后 PNG 像素空白率/边缘裁切密度自检，输出 `plot_audit.json`。
5. **`scripts/audit_output.py`（数字回填核对与非阻塞总审）**：
   - 校验 `/app/output/result.json` 对 `case_id`、`output_contract`、诚实声明（`status`/`sources`/`uncertainty`/`change_records`）的覆盖情况；
   - 扫描报告正文与 JSON 中的数字并与 `analysis_results.json` 的 `facts` 自动交叉比对，抓出取整漂移或占位符泄漏；始终以退出码 `0` 返回建议清单，不卡死 Agent 步数。

### 适用条件与边界
- **适用**：CSV/TSV/Excel/JSON/SQLite 形式的科研表格清洗、描述/推断统计、相关性与线性回归分析、科研静态图生成与可复核报告输出。
- **不适用**：前瞻性湿实验方案设计、先验样本量估算、复杂非线性/贝叶斯 MCMC 建模及图像/文献原始提取。

---

## 好效果（Verification & Evidence）

- **本地端到端多场景验证（不冒充官方隐藏案例评测分）**：
  - 在三类本地合成验证集上完成了完整 5 脚本闭环验证：
    1. **多缺陷实验宽表场景**：含编码差异、`-999`/`ND`/`<0.05`/空串混合缺失、大小写空格不一致的近似重复行、极端异常值与单位换算——成功区分 `missing`、`censored_below_lod` 与 `true_zero`，保留原始哈希并自动完成非参主检验、效应量/CI、图表绘制及报告数字 100% 回填对齐；
    2. **SQLite 多表联查与多组分析场景**：构造多表 `.sqlite` 数据库执行只读 `JOIN` 查询，自动记录 SQL 文本、耗时与结果哈希，完成三组正态/方差齐性校验、Kruskal-Wallis / ANOVA 路由及 Holm + BH-FDR 两两校正；
    3. **极端异常容错场景**：对空表、缺列、零方差分组、小样本（$n=2$）及写操作 SQL（`DROP TABLE`）均优雅降级或只读拦截，输出结构化 `limitations` 而不崩溃。
  - 全部导出 PNG 图表均经 `plot_audit.json` 自动检测与人工目视核验，确认无文本重叠、无标签截断、无边缘裁切。
- **Harbor 平台官方对照评测**：正式 3 案例 × 3 重复的基础 Agent / Skill Agent 对照分数由 Bohrium Playground 平台在提交后统一运行生成，本说明不预先编造任何基准得分。
