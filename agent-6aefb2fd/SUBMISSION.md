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
   - 自动解析 `/input/case.json`（兼容字典 `fields`/`required_fields`、JSON Schema `required`/`properties`、`list[str]` 与 `required_files`）、`task.md` 及 `/input` 下全部 CSV/TSV/Excel/JSON/JSONL/SQLite 文件（SQLite 采用只读 URI 模式 `mode=ro` 及只读挂载 `immutable=1` 回退，安全处理损坏库、空库、BLOB 及 `typeof()` 混合存储类型）；
   - 输出编码、分隔符、缺失哨兵分布、疑似混合单位列、精确重复数、DDL、环境版本及 `output_contract` 字段/文件清单到 `/app/work/case_brief.json`。
2. **`scripts/clean_and_audit.py`（可逆清洗与字段级审计）**：
   - 默认采用保守仅标记模式（`missing_strategy="flag_only"`、`dedup_keep="flag_only"`、`outlier_rules.action="flag"`，绝不静默删除合法重复行），按显式规则执行列重命名、可逆单位换算、缺失/检出限（`<LOD`/`ND`）/真值 `0` 严格分流、精确与冲突主键去重及 IQR/MAD/物理边界异常值处理；
   - 保护 `--group-cols`/`--id-cols`/`--preserve-tokens-cols` 中的合法 `"None"`/`"NA"`/`"ND"` 标签并在纯文本列默认保留 `"None"`；自动规范化 Unicode 负号/千分位/欧式小数逗号，并在发现单列混合单位时触发 `MIXED_UNITS_DETECTED` 保留 `<col>__unit` 且拒绝混算；支持二轮清洗复用已有 QC 列不重复破坏；
   - 输出 `cleaned_data.csv` 与严格 RFC 8259 JSON 格式的 `cleaning_audit.json`（含原始与清洗后 SHA-256、行列变化明细与未解析异常值样本）。
3. **`scripts/run_analysis.py`（假设校验统计引擎与只读 SQL 留痕）**：
   - 支持单次 `--spec` 批量执行描述统计（含分组描述与 bootstrap 95% CI）、独立两组/多组比较、配对比较（宽表与长表，含假值 `0` 水平守卫）、列联表检验（卡方 / Fisher 精确 + Cramér's $V$ + OR 95% CI）、单样本检验、相关性、OLS 回归诊断与灵敏度数据对比（`--sensitivity-data`）；
   - 自动执行 Shapiro-Wilk（含 $n > 300$ 敏感性提示与偏度/峰度）/ D'Agostino-Pearson 正态性检验、Brown-Forsythe Levene 方差齐性检验及零方差/全同值/小样本守卫，自动路由主检验并附灵敏度检验；
   - 多组两两比较与相关性矩阵仅对有效可检配对执行 **Holm-Bonferroni** 与 **BH-FDR** 校正，绑定匹配效应量与 95% CI，并对 OLS 回归执行 SVD 稳定化、共线性/常数列守卫、Breusch-Pagan 异方差检验、VIF、条件数及 Cook's $D$ 强影响点诊断；
   - 所有关键数值自动注册到 `facts` 字典，供下游报告回填核对。
4. **`scripts/plot_and_check.py`（数据绑定出图与轻量视觉自检）**：
   - 直接从清洗数据绘制 300 DPI 色盲安全（Okabe-Ito）科研图（分组箱线+散点+均值±95% CI、配对斜率图、散点+OLS 拟合置信带、相关性热图、分布直方图），支持长标签自动换行旋转与动态中文字体探测；
   - 内置 Canvas 文本边界框（Text bbox）重叠/越界扫描与保存后 PNG 像素空白率/边缘裁切密度自检，输出 `plot_audit.json`。
5. **`scripts/audit_output.py`（数字回填核对与非阻塞总审）**：
   - 以严格 JSON 解析（拒绝 `NaN`/`Infinity`）校验 `/app/output/result.json` 对 `case_id`、`output_contract` 必需字段/文件、文件引用存在性及诚实声明（`status`/`sources`/`uncertainty`/`change_records`）的覆盖情况；
   - 分别核对综合产物与 `report.md` 正文的数字回填对齐率，避免对科研正文中的普通词 `"placeholder"` 误报；始终以退出码 `0` 返回建议清单，不卡死 Agent 步数。

### 适用条件与边界
- **适用**：CSV/TSV/Excel/JSON/SQLite 形式的科研表格清洗、描述/推断统计、相关性与线性回归分析、科研静态图生成与可复核报告输出。
- **不适用**：前瞻性湿实验方案设计、先验样本量估算、复杂非线性/贝叶斯 MCMC 建模及图像/文献原始提取。

---

## 好效果（Verification & Evidence）

- **本地端到端多场景验证（不冒充官方隐藏案例评测分）**：
  - 在本地端到端与红蓝对抗合成验证集上完成了完整 5 脚本闭环验证：
    1. **多缺陷实验宽表与跨步保留场景**：覆盖 `-999`/`NA`/`<0.05`/`0` 混合缺失与检出限、大小写空格不一致的近似/冲突主键重复、IQR/MAD 异常值、单位换算，以及 GB18030 分号表、Unicode 负号、欧式小数逗号、混合单位检测与 `"None"`/`"NA"`/`"ND"` 组别标签跨 Step 2–4 保留——保留原始哈希并完成统计主检、效应量/CI、图表绘制及报告数字 100% 回填对齐；
    2. **SQLite 多表联查与多元统计场景**：构造多表 `.sqlite` 数据库执行只读 `JOIN` 查询，自动记录 SQL 文本、耗时与结果哈希，完成三组正态/方差齐性校验、配对/列联表/单样本检验、相关性 Holm+BH-FDR 校正、SVD 稳定化 OLS 回归诊断及 9×9/13×13 相关性热图无误报渲染；
    3. **极端异常容错与契约审计场景**：对空表、缺列、零方差/全同值分组、小样本（$n=2$）、损坏/空 SQLite 库、多语句写操作 SQL、空 `{}` 或含 `NaN` 的 `result.json` 均优雅降级或准确拦截，输出结构化 `limitations` 而不崩溃。
  - 全部导出 PNG 图表均经 `plot_audit.json` 自动检测与人工目视核验，确认无文本重叠、无标签截断、无边缘裁切。
- **Harbor 平台官方对照评测**：正式 3 案例 × 3 重复的基础 Agent / Skill Agent 对照分数由 Bohrium Playground 平台在提交后统一运行生成，本说明不预先编造任何基准得分。
