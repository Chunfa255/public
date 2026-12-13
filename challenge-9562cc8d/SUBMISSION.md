# `sci-data-viz` — 科研数据可视化 Skill（`challenge-9562cc8d`）

## 好任务

科研数据可视化并非“套模板画图”，而是一条从原始数据表/数据库到可投稿图件的严谨证据链：

- **常见失效痛点**：直接忽略数据字典、单位与 SQLite 表结构；将缺失哨兵（`-999`、`NA`、`<LOD`）静默填为 `0` 或未记录去重；在非正态或小样本分组比较中仍滥用“裸柱状图 + 误差线”掩盖真实分布，甚至不标明误差线是 SD、SEM 还是 95% CI；使用 `jet`/`rainbow` 彩虹色板导致灰度打印和色觉障碍读者无法分辨；导出分辨率不足、中文缺字乱码、PDF 嵌入 Type 3 点阵字体，以及图表标注数字与源表脱节、无法复跑。
- **核心价值**：在 Harbor 64 步 / 900 秒预算约束下，把“数据口径探测 → 原则化选型 → 发表级出图 → 视觉与色盲自检 → 溯源清单交付”固化为轻量、确定性、非阻塞的工具链，让科研人员和 Agent 一次交付即可直接核验、复跑并进入论文或正式报告。

## 好作品

`sci-data-viz` 由 **5 个职责正交的轻量脚本** + **2 份结构化规则/契约资源** 组成，全程无阻塞重门禁、严控控制台日志体积，兼容 CSV/TSV/JSON/Excel/Parquet 及 **SQLite** 数据库：

1. `scripts/inspect_case.py`：自动解析 `/input/case.json`、`task.md`、数据字典及所有表格/SQLite 数据表，统计缺失/哨兵值（区分原生 NULL、文本缺失、`<LOD` 与数值哨兵）、精确/近似重复、IQR 异常值、偏度、量纲单位线索及系统可用中英文字体。
2. `scripts/plan_viz.py`：结合数据结构与分析目标输出可视化蓝图（推荐主图型、备选图型、明确拒绝的反模式及理由、参数/非参数统计与误差线建议、对数轴/分面判定、期刊栏宽规格）。
3. `scripts/viz_kit.py`：可复用的发表级 Matplotlib 工具库，内置 `nature_single`（85 mm）至 `acs_double`（178 mm）等 7 套期刊预设、Okabe-Ito 色盲安全配色 + 冗余标记/线型、非破坏性清洗、中英文字体与 `dejavusans` 数学上下标安全配置，以及原子化导出（`≥300 DPI PNG` + TrueType 嵌入 `PDF`/`SVG` + `*_manifest.json` 溯源清单 + 独立图注草稿）。
4. `scripts/inspect_figure.py`：仅依赖 `PIL` + `numpy` 的非阻塞视觉与可访问性质检器，自动检查图像 DPI/目标栏宽、外框 2px 裁切、留白拥挤度、灰度亮度差与 Viénot 红绿色觉障碍（Deuteranopia / Protanopia）区分度、彩虹色板误用、PDF Type 3 字体与 SVG 缺字，以及 Manifest 样本量/误差线口径一致性。
5. `scripts/audit_output.py`：非阻塞交付物审计，核查 `result.json` 的 `case_id`、`output_contract` 字段、溯源信封与所有产出图件/代码/清单路径是否真实存在。

- **输入**：`/input/case.json`、`/input/task.md` 与实际数据文件（表格或 SQLite 数据库）。
- **输出**：`/app/output/` 下的发表级图件（`.png` + `.pdf`/`.svg`）、可独立复跑的绘图脚本（`.py`）、`*_manifest.json` 与 `/app/output/result.json`。
- **适用条件与边界**：面向科研数据分析中的图表选型、编码、标注、可读性与发表级导出；不涵盖实验方案设计、样本量估算或手工修图。

## 好效果

> 注：正式隐藏案例与基础 Agent 的官方对照评测由 Harbor 平台统一执行，本节仅报告本地端到端验证实测结果，不虚构任何平台分数。

- **本地 3 组代表性端到端实测全部通过（`0` 错误、`0` Matplotlib 字体告警）**：
  1. **多变量材料 CSV（含重复行、`-999`、`<LOD`、`NA` 哨兵）**：自动识别 3 条重复与 5 处哨兵，输出 `nature_double` 双面板图（`2088×1058 px`, `300 DPI`，散点+OLS 95% CI 回归 + `PuOr` Spearman 相关热图），`inspect_figure.py` 与 `audit_output.py` 均通过（`deut=0.147`, `prot=0.180`, `gray_dY=0.106`, `edge_ink=0.0`）。
  2. **真实 SQLite 三组偏态分布库**：自动发现并查询 SQLite 表，识别右偏非正态特征后自动切换 Kruskal-Wallis H + `ε²` 非参数方案，输出 `nature_single` 单栏箱线+个体散点+均值 95% CI 图（`1027×907 px`, `300 DPI`），`inspect_figure.py` 与 `audit_output.py` 均为 `0 error / 0 warning`。
  3. **中文双语趋势 CSV + 缺陷注入反测**：正确识别 `cjk_required=True` 并配合 `dejavusans` 数学上下标渲染无缺字双语趋势图（`1438×1012 px`, `300 DPI`）；同时对人为注入的 `jet` 彩虹色板、`72 DPI`、边框裁切与缺失误差线定义图件，`inspect_figure.py` 精准捕获全部 9 项缺陷（含 `forbidden_rainbow_colormap`、`low_dpi_metadata`、`possible_edge_clipping`、`unspecified_error_bar_definition`）。
- **视觉人工核验**：三组本地实测导出的 PNG 均经人工目视复查，确认无文字截断、无图例遮挡、无中文或上下标方框乱码。
