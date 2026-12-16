# 学术 PPT 模板与格式适配（`ppt-710fbc72`）作品说明

## 好任务

在科研组会、学位答辩与学术会议准备中，“将论文或旧演示稿迁入指定学术 PPT 模板”是高频刚需，但通用 AI Agent 产出往往存在以下真实痛点：
1. **母版、主题与版式失真**：把论文段落直接塞进空白页（Blank），破坏目标模板的 `slideMaster`、`slideLayout`、主题配色（`clrScheme` / `clrMap` / `clrMapOvr`）与机构 Logo/页眉页脚；或清理模板样例页时遗留断裂的 `<p14:sectionLst>` XML 引用导致 PowerPoint 报修复警告；在暗色会议模板或“暗色封面 + 亮色正文”混合模板上强行写死深色文字导致文字不可见。
2. **排版越界、双项目符号与图表变形**：在原生占位符里硬拼 `"• "` 又未抑制母版 `<a:buChar>` 导致双圆点风险；双栏回退到单栏版式或 `Comparison`/`Picture with Caption` 版式时发生占位符重叠或残留空提示框；4:3 与 16:9 跨模板迁移时直接拉伸图片，同页多图 PDF 裁切互相覆盖，或高密度表格撑破行高遮挡题注。
3. **导出链路黑箱与契约断链**：缺 `pymupdf` 时 `pdftoppm` 页数归零误报 `pdf_page_count_mismatch`；纯英文稿误报 CJK 字体替换；手工拼写 `result.json` 遗漏 `output_contract` 字段、误填假 `master_inheritance_verified: true` 或缺失逐页证据溯源。

本题聚焦**模板真实套用、暗/亮主题对比度适配、版式约束、图表等比适配、批量一致性与导出渲染闭环**，打通学术汇报进入真实科研流程的“最后一公里”。

---

## 好作品

本作品构建了面向 Harbor DeepSeek Harness（64 步 / 900 秒预算）的轻量化、确定性 Skill —— **`academic-ppt-template-adapter`**。核心工程设计是将易出错的 OOXML 模板解析、暗/亮对比度计算、等比多图网格、内容加权表格、导出核查与契约组装收进 **6 个职责单一、日志克制、禁用字节码（`sys.dont_write_bytecode = True`）的 Python 脚本**，同时在 `SKILL.md` 中保留面向原生图表/局部增量修改的混合 `python-pptx` 原地编辑通道，审计阶段坚持**非阻塞建议式（Advisory）**反馈。

### 核心流程（5 步闭环 / 6 个脚本）

| 步骤 | 脚本 | 输入 | 输出与核心能力 |
|---|---|---|---|
| 1. 契约与环境探查 | `scripts/inspect_case.py` | `/input/case.json`, `task.md`, `slide-workorder.json`, `material.json`, `resources.yaml` | 递归定位 `artifacts/` 下的 `.pptx`/`.potx` 模板与起始稿（优先按文件名与叶键分类，避免 `case.inputs` 误判），兼容 list / dict / JSON Schema `properties`/`required` 等 `output_contract` 形态，输出 `case_brief.json` 与紧凑 `case_brief.md` |
| 2. 多源材料剖析 | `scripts/inspect_materials.py` | `.pptx`/`.potx` 模板、起始稿、PDF/MD/TXT/JSON 材料、独立图表 | 解析主母版/版式几何、逐版式 `<p:bg>` + `p:clrMap`/`p:clrMapOvr` 暗/亮背景与机构 Logo/页眉页脚装饰框；递归抽取起始稿 `GROUP` 组合框、`PlaceholderPicture` 占位符图片与原生图表数值序列；按无重复分栏阅读顺序提取多论文 `[pXX_bYYY]` 定位、图表题注与表格（缺失 `pymupdf` 与 `pdftotext` 时优雅降级） |
| 3. 真实模板构建 | `scripts/build_deck.py` | 目标 `.pptx`/`.potx` + `template_profile.json` + `deck_spec.json` + `layout_rules.json` | 清除样例页并同步清理 `<p14:sectionLst>` 悬空引用；逐版式自动满足 WCAG ≥ 4.5:1 对比度；写入 `<a:buNone/>` 抑制母版圆点并自动将 Unicode 上下标转为原生 OOXML `baseline` 移位；支持双栏回退防重叠、`Comparison` 与底部标题 `Picture with Caption` 精准映射、PDF `crop_bbox` 哈希防覆盖、面积最大化多图等比网格（0% 失真）、内容加权表格（按实际行高放置题注）与母版 Logo 避让页脚；亦支持原地混合 `python-pptx` 编辑通道 |
| 4a. 导出渲染与字体核查 | `scripts/render_deck.py` | 生成的 `.pptx` | 隔离配置无头 LibreOffice 导出 `.pdf` 并按数值序号渲染逐页 `.png`（无 `pymupdf` 时自动回退 `pdfinfo`/PNG 计数，重跑前清理旧产物）；仅按实际出现脚本（拉丁/CJK）核查 PDF 字体替换；缺 `soffice` 时诚实返回 `skipped_missing_soffice` |
| 4b. 综合非阻塞体检 | `scripts/audit_output.py` | `.pptx`, 模板, 渲染 PNG, `render_report.json`, `rules` | 与 Step 4a 同轮执行，联合核验母版与主题 XML 真实继承、`p:clrMapOvr` 对比度、`PlaceholderPicture` 失真、越界/重叠/塌缩框、独立文本溢出估算、中英文及混排（如 `及Fig. 3`/`见Table 2`）图号引用一致性、未完成占位符残留与中位背景采样 PNG 空白/边缘裁切/丢图检测 |
| 5. 契约组装与内置自检 | `scripts/emit_result.py` | `case.json`, `case_brief.json`, `deck_spec.json`, `build_manifest.json`（或 `--pptx`）, `render_report.json`, `audit_report.json` | 单命令组装 `/app/output/result.json`、`evidence_map.md` 与 `change_log.md`（从真实 `audit_report.json` 读取 `master_inheritance_verified`，未审计时诚实置 `null`；内置契约与占位符自检 `contract_ok=True/False`，消除冗余二次审计步，对未映射契约键显式告警而不静默填 `[]`） |

### 适用边界与已知限制
- **适用场景**：论文 PDF / 多源文本材料 → 学术模板汇报 PPT；4:3 ↔ 16:9 演示稿跨模板迁移；暗色会议模板、混合暗色封面 + 亮色正文模板、`.potx` 母版模板；中英文与化学/物理方程混排汇报；或借助混合 `python-pptx` 通道进行原地局部修改并复用完整渲染/审计链路。
- **已知限制**：主题配色与母版装饰框解析目前面向主母版（`slide_masters[0]`，多母版模板保存时保持原有母版完整，但颜色映射以主母版主题为基准）；`crop_bbox` 仅作用于 PDF 矢量图源（1-based `pdf_page`，单位 PDF points），对位图文件会记录 `crop_bbox_ignored_non_pdf`；缺失外部导出工具时诚实标为 `status: "partial"`、`pdf_path: null`，绝不伪造产物。

---

## 好效果

> **说明**：正式三案例对比评测与白板分数由 Bohrium Harbor 平台在官方评测环境统一生成。以下仅为本地开发期基于**自建合成对抗验证集**（非官方隐藏测试集）的实测验证结果。

在本地合成验证集（`local_tests/` 下 3 套测试脚本，覆盖核心迁移、暗色 `.potx` 模板、4:3 混合极简模板、组合框/`PlaceholderPicture`/原生图表、双栏与 `Comparison`/`Picture with Caption` 回退、同页 PDF 多裁切、12 行高密度表、JSON Schema 契约、`p:clrMapOvr`、无 `pymupdf`/`pdftotext` 降级与 Preflight 严检）上的实测结果：

| 合成验证套件 | 实测覆盖点与注入故障 | XML / 脚本逻辑实测结果 |
|---|---|---|
| **R1 核心迁移** (`test_suite.py`) | `artifacts/slide-workorder.json` + list `output_contract`；旧稿 `Fig. 1` 37.5% 拉伸；页眉条 + 左下角 Logo；同页 `bullets + table` 与双图自适应；`TBD` 占位符负向注入 | `inspect_case`/`inspect_materials` 100% 识别路径与装饰框；`build_deck` 5/5 页继承母版，0% 失真，XML 核验所有自定义圆点段落均含 `<a:buNone/>` 且 `CO₂`/`Ni-N₄` 已转为原生 OOXML `baseline` 移位；先审计后 `emit_result --audit` 确认 `master_inheritance_verified=true`；`audit_output` **0 错误 / 0 警告**；`TBD` 注入被准确拦截 |
| **R2 对抗边界** (`test_round2_adversarial.py`) | 暗色 `#0F172A` `.potx` + `<p14:sectionLst>` 清理 + 篡改母版攻击 + 纯英文字体检查；4:3 混合暗封面/亮正文极简模板 + 7×5 密集表 + `3:1`/`1:1`/`2:3` 三图；`GROUP` + 原生图表 + 多源文本 + 低对比度（1.16:1）攻击 | `.potx` 无缝加载且 `<p14:sldId>` 残留为 **0**；暗/混合主题 **0 对比度警告**；母版篡改触发 `theme_inheritance_mismatch`；三图最大失真 **0.0%**；`GROUP`/图表/多源文本全部完整抽取；低对比度准确检出 |
| **R3 专项回归与 Preflight** (`test_round3_preflight.py`) | `two_column` 回退 `Title and Content` / `Comparison` 防重叠与防漏空框；`PlaceholderPicture` 抽取与审计；同页双 `crop_bbox` 哈希防覆盖；`headers/rows: null` 与 12 行高密度表题注防重叠；`p:clrMapOvr` 暗色版式；`Picture with Caption [8]`（含底部标题 + `figures` + `bullets` + `callout` 同框防重叠）；中英无空格混排 `及Fig. 3`/`见Table 2` 图号正则；`case.inputs` 分类；JSON Schema `properties`、`emit_result.py` 内置契约自检（`contract_ok`）与 `--extra-json`/`--contract-map` 及空契约字段拦截；`emit_result --pptx` 无 manifest 混合模式；`pdftoppm` 无 `pymupdf` 页数回退；`pdftotext` 缺失降级；Harbor 文本白名单与 CLI 参数对齐 | **全部回归断言 100% 通过**；Harbor Preflight 严检通过（13 个 UTF-8 纯文本文件，0 `__pycache__`/`.pyc`/禁止后缀/密钥） |

### 环境边界与未验证项声明（Honesty Boundary）
- **本地 Windows 环境无 LibreOffice（`soffice`）与 `pdftoppm`**：`render_deck.py` 已实测诚实降级为 `skipped_missing_soffice`，`emit_result.py` 诚实标为 `status: "partial"` 且 `pdf_path: null`（无 `pymupdf` 时的 `pdftoppm` 页数回退路径经单元测试模拟验证）。
- **本地预览 PNG 的真实性质**：开发期在 `local_tests/` 中逐页目视检查的 12 页预览图（R1 5 页 + R2A 3 页 + R2B 4 页）由测试脚本自带的**纯 Python Windows Pillow 几何模拟渲染器**（`render_accurate_preview`，加载本机 `msyh.ttc`）生成，仅用于核查几何框位、重叠、留白、图表比例与色彩对比度。**真实的 Linux LibreOffice `soffice -> PDF -> PNG` 渲染效果、LibreOffice 对 `<a:buNone/>` 双圆点抑制的实际渲染、以及 Linux 容器字体回退/缺字豆腐块表现未在本地实机验证**，将在 Harbor Linux `office-renderer` 容器中自动启用闭环核验。
