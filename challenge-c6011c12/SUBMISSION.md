# SUBMISSION — 科研绘图｜G01 系列图的素材与风格统一（`challenge-c6011c12`）

## 好任务

本 Skill 面向论文与科研汇报中**多张关联科研插图（系列图）的素材复用与视觉风格统一**任务，重点覆盖以下场景：

- **适用对象与场景**：同一研究工作中的多张实验流程图、表征/验证路线图、体系架构图等系列图稿（典型如 2–4 张及以上可编辑 SVG 系列图，或包含参考样式与素材库的科研图集），支持跨图统一配色、字体、线宽、圆角、箭头与复用图标，并支持在**新增或替换其中一张图稿**时直接沿用已确认的配置规则。
- **典型输入与期望产出**：
  - 输入：`/input/case.json`、`task.md`，以及系列图稿（如 `series_a.svg`、`series_b.svg`、`series_c.svg`）、样式规范（`style.json`）、可选的素材映射与外部 SVG 素材库（`assets_map.json`、`sample_tube.svg`、`incubator.svg`、`plate_reader.svg` 等）、可选的术语规范表（`terms.csv`）。
  - 产出：风格统一后的可编辑 `.svg` 系列图稿、按需渲染的高分辨率 `.png` 预览图、机器可读且可继续复用的 `style_config.json` 与 `asset_mapping.json`，以及严格满足 `output_contract` 的 `/app/output/result.json`。
- **明确不处理的情况**：
  - 不凭空捏造或改写原始科学内容、实验数值、单位、节点数量或流程方向；
  - 不替代实验数据分析与数值绘图建模（如原始谱图拟合、统计检验）；
  - 不将单一主观审美（如“去 AI 味”）凌驾于案例给定的样式规范与科学准确性之上。
- **为什么值得做**：科研论文和组会/答辩汇报中，不同合作者或不同阶段产出的插图往往风格割裂，后期增补或替换一张图就要人工重调全套字体、颜色与图标。将该过程沉淀为“确定性样式/素材引擎 + 可复用配置 + 非阻塞视觉自检”的 Skill，可显著降低人工返工成本并保证整套图稿长期一致。

## 好作品

本 Skill 以 `/skills/weekly-skill/SKILL.md` 为统一入口，面向 Harbor 沙箱（DeepSeek Harness，64 步 / 900 s 预算）采用精简、低耦合、无重门禁的模块化架构：

- **文件分工**：
  - `SKILL.md`：定义清晰的 5 步标准执行路径（检视契约 → 统一现有系列并导出配置 → 按需增补/替换图稿 → 渲染 PNG 预览 → 产出 `result.json` 并执行建议式审计）与科学保真约束。
  - `scripts/inspect_case.py`：单步扫描 `/input/case.json`、`task.md`、`environment/resources.yaml` 与全部输入目录，自动区分系列图 SVG 与外部素材 SVG，提取 `output_contract`、节点数、排版方向、现用颜色/字体/线宽及可用渲染后端，输出精简 JSON 摘要，为执行 Agent 节省大量探索步数。
  - `scripts/unify_series.py`：核心确定性引擎，包含两个子命令：
    - `unify`：保留原 SVG 的 `viewBox`、节点数量、布局方向、连接拓扑与科学数值/单位；统一根与元素的 `font-family`、3 级字号与 WCAG 对比度；清理冲突内联 `style`；建立跨图确定性语义色板映射；将外部素材 SVG 标准化为 `<defs><symbol>` 并以 `<use>` 嵌入对应节点，同时自动调整同节点居中文字至右侧文本列并防溢出；按 `terms.csv` 做边界安全的术语规范化；导出可复用的 `style_config.json` 与 `asset_mapping.json`。
    - `add-figure`：在新增或替换图稿时，直接读取已确认的 `style_config.json` 与 `asset_mapping.json`，依据结构化 JSON 规格生成完全同风格、同素材、同语义配色的可编辑 SVG。
  - `scripts/render_preview.py`：多后端 SVG 转 PNG 预览器，按 `cairosvg → rsvg-convert → resvg → inkscape → magick/convert → 纯 Python Pillow 2x 超采样矢量渲染` 顺次降级，确保不同容器环境中都能稳定输出清晰 PNG。
  - `scripts/audit_series.py`：非阻塞建议式（Advisory）审计器，检查 `result.json` 与 `output_contract` 字段完整性、跨图字体/线宽一致性、输入输出节点数与方向一致、数值与术语保留、SVG 文本越界/重叠以及 PNG 非空白完整性；仅输出明确可操作建议，不以非核心警告卡死 Agent 步数。
  - `scripts/preflight.py`：本地提交前合规自检脚本（文件数、单文件与总大小、UTF-8 编码、后缀白名单、无密钥泄漏、`SKILL.md` frontmatter、`SUBMISSION.md` 三段结构与 `GITHUB_URL.txt` 格式）。
  - `resources/output_contract_guide.md` 与 `resources/style_and_asset_rules.md`：补充说明动态契约适配、科学不变式以及当 `environment/resources.yaml` 提供外部生图模型时的双模式提示词锁定协议。

- **如何调用与复用到新案例**：
  1. 对新案例先运行 `inspect_case.py` 生成 `case_brief.json`；
  2. 运行 `unify_series.py unify --from-brief ...` 统一已有图稿并沉淀 `style_config.json` 与 `asset_mapping.json`；
  3. 后续任何新增或替换图稿，只需编写轻量节点/连线 JSON 规格，调用 `unify_series.py add-figure --style style_config.json --assets-map asset_mapping.json` 即可完全沿用既有素材与样式规则。

## 好效果

以下为本地实际执行并验证的结果（均基于公开 `input_manifest.json` 文件结构在提交包外的 `local_test/` 中构造仿真测试集实跑，未在 Harbor 评测平台运行过，故不提供任何平台评测分数）：

1. **5 组本地端到端实测全部通过**（运行 `local_test/run_local_tests.py`，所有子步骤返回码 `0`，`audit_series.py` 全部报告 `passed: true`、`error_count: 0`、`warning_count: 0`）：
   - `01-01`（双图横竖混排统一，原图分别使用 Comic Sans / Times New Roman 与杂乱配色）：输出 2 张 SVG + 2 张 2x PNG，节点数（3 / 3）与横竖排布方向完整保留，全系列统一为 `Arial, Helvetica, sans-serif` 与 `stroke-width = 2.0`。
   - `01-02`（3 图扩展统一，节点数 3 / 3 / 4）：输出 3 张 SVG + 3 张 PNG，跨图字体、线宽、圆角与配色映射完全一致。
   - `01-03`（外部素材库 `sample_tube.svg`、`incubator.svg`、`plate_reader.svg` + `assets_map.json`）：输出 2 张 SVG 共 6 处 `<use>` 素材绑定与 2 张 PNG，同一素材在两张图中保持相同图标与语义色槽。
   - `01-04`（含 `terms.csv` 术语规范化：`q-PCR → RT-qPCR`、`PBS buffer → PBS (pH 7.4)`、`OD450 → A450`）：所有非规范术语全部准确替换，同时 `10 min`、`4 °C`、`40 cycles`、`n = 3`、`37 °C`、`CV < 5%` 等科学数值与单位完整保留。
   - `01-05`（增量新增图规则复用）：直接复用 `01-03` 导出的 `style_config.json` 与 `asset_mapping.json` 生成 4 节点新图 `series_d.svg` 并与 `01-03` 输出联合审计（3 张图共 10 处素材引用，字体与线宽 100% 一致）。
2. **PNG 预览目视验收与迭代修复**：
   - 本机在无 `cairosvg` / `rsvg-convert` 环境下通过 `pillow-fallback` 2x 超采样后端成功渲染全部 PNG 并逐张目视检查。
   - 首轮目视检查中发现 3 处实际瑕疵并当场修复后复测通过：（a）左侧插入图标时节点内主副行居中文字中轴未同步右移；（b）`add-figure` 中较长标签（如 `Secondary Incubation`）右侧留白偏紧；（c）同一素材跨图默认配色未按素材 ID 固定。
3. **提交包合规预检**：运行 `scripts/preflight.py` 验证通过，全部文件为 UTF-8 纯文本且无二进制文件、无 `__pycache__`、无密钥信息。
4. **已知限制与可能失败的边界**：
   - `unify_series.py` 针对结构清晰的标准 SVG 矢量图优化；若输入 SVG 使用高度复杂的嵌套 CSS 选择器、`<foreignObject>` HTML 文本、复杂矩阵变换 `matrix(...)` 或把文字转为纯 `<path>` 轮廓，自动文本替换与节点框识别可能退化，需要 Agent 在脚本输出基础上进一步定向编辑。
   - `render_preview.py` 的 `pillow-fallback` 后端不支持 SVG 滤镜、渐变、虚线和复杂弧线命令 `A/a`；在安装了 `cairosvg`、`rsvg-convert`、`resvg` 或 `inkscape` 的 Linux 容器中会优先调用原生高保真渲染器。
   - 若隐藏测试案例要求调用外部生图模型生成写实位图而非可编辑 SVG，本 Skill 仅提供提示词锁定与配置规范，实际图像质量受运行环境中生图模型本身能力限制。
