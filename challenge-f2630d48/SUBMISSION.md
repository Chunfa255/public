# SUBMISSION.md — 科研绘图｜G04｜文字修正与中英双语排版 (`sci-figure-text-bilingual` v2)

## 好任务

本 Skill 面向科研绘图中的**「文字修正与中英双语排版」（G04）**任务，解决科研插图在投稿、答辩或双语复用阶段的高频痛点：

* **适用对象与场景**：支持两类输入与四类核心编辑任务：
  * 输入形式：位图科研插图（PNG/JPG/TIFF 等）以及静态矢量 SVG（若案例提供）。
  * 四类编辑：
    1. **定点错字与缩写修正**（如 `MAPs` → `MMPs` 等易拼错或易改大小写的缩写）；
    2. **按确认术语表进行中文转换或中英双语排版**（依据 `terms.json` 与 `font_rules.json` 逐项映射、均衡换行与层级）；
    3. **多处文字、科学符号、上下标与公式修正**（精确区分形似 Unicode 码位，如希腊字母 `μ U+03BC` 与微符号 `µ U+00B5`、数学负号 `− U+2212` 与连字符 `- U+002D`、度数 `° U+00B0` 与 `º U+00BA`）；
    4. **长标题无损重排与指定文本/阈值删除**（保留全部科学限定语，删除后无缝修复背景并保护相邻箭头/边框）。
* **典型输入与期望产出**：
  * 输入：`/input/case.json`、`/input/task.md`、`/input/capability_scope.json`、`/input/font_rules.json`、`/input/original.png`（或 `.svg`）、可选 `/input/terms.json` 与运行环境声明 `environment/resources.yaml`。
  * 产出：`/app/output/figure.png`（若输入为 SVG 且契约需要则同时提供 `figure.svg`）、`/app/output/labels_check.json`（逐标签核对、Unicode 码位与防互换核查记录）及 `/app/output/result.json`（含 `case_id` 与 `output_contract` 全部必填字段的诚实结果）。
* **明确不处理的情况**：
  * 不自行意译或编造未在 `terms.json` / `task.md` 中确认的专业术语；
  * 不删减科学限定语、统计阈值或实验条件；
  * 不因任务说明使用中文而擅自将要求保持英文的图稿译成中文，也不额外生成未请求的语言版本；
  * 不在输入缺失或生图接口不可用时编造假图或伪造验证通过记录。
* **为什么这个任务值得做**：单纯依赖自然语言提示生图模型改字，容易出现中文笔画粘连、形似符号暗换（`μ`/`µ`、`−`/`-`）、两框标签互换及非目标背景漂移。v2 将**“确定性 SVG/纯色框排版引擎 + 生图模型局部编辑与外部像素锁定 + Unicode/防互换双审计”**结合，在保证复杂底图通用性的同时，最大化文字精确度与非目标区域保真度。

## 好作品

本 Skill 采用**「主入口路由清晰 + 确定性排版/像素锁定引擎 + 非阻塞视觉与契约审计」**架构，全部为纯 UTF-8 文本文件（严禁二进制文件、`.pyc`/`__pycache__`、软链接与凭据泄露），严格适配 Harbor DeepSeek Harness 的 64 步 / 900 秒运行预算：

* **入口与规则配置**：
  * `SKILL.md`：定义 YAML frontmatter、4 条核心准则及 5 步混合路由工作流（Route A 静态 SVG 确定性快轨、Route B 已核实纯色框 PNG 确定性渲染、Route C 复杂底图调用 `environment/resources.yaml` 生图模型 + `lock-outside` 外部像素锁定或去字底图叠字）。
  * `resources/editing_rules.json`：沉淀四类场景 Prompt 策略、中英文宽度估算与科研表达不拆词规则、Unicode 防误改规范与混合排版策略。
* **六个模块化脚本（均内置 `sys.dont_write_bytecode = True`）**：
  1. `scripts/unicode_typography.py`：扫描科学字符与形似 Unicode 码位冲突（`μ`/`µ`、`−`/`-`、`°`/`º`）；通过 `fc-match`（拒绝静默替换字体）+ `fontTools.TTFont.getBestCmap()` 校验逐字符字形覆盖；实现保护 `(2.0 ± 0.1) ms` / `10 μm` / `p < 0.05` 等科研表达的动态规划最小方差换行与字号自适应搜索。
  2. `scripts/inspect_case.py`：解析 `/input/` 全量契约、同时支持位图与 SVG 元信息识别、归一化多种结构的 `terms.json`、安全脱敏探测 `resources.yaml` 与容器能力（含 `lxml`、`fontTools`、`inkscape`/`rsvg-convert`、OCR 后端），并在 Step 1 提前执行 Unicode 与字体字形预检。
  3. `scripts/build_prompt_plan.py`：基于 `case_brief.json` 生成含完整 1-to-1 词表、换行建议与 **`Unicode Homoglyph & Font-Glyph Guard`（精确 `U+XXXX` 码位清单）** 的 `/app/work/prompt_draft.md`，以及预填充 `expected_special_codepoints` 的 `/app/work/labels_check_template.json`。
  4. `scripts/deterministic_edit.py`：提供四项确定性能力：
     * `svg`：安全 XML 解析（禁 DTD/外部引用/变换目标）、原位边界防互换检查、`<tspan xml:lang=...>` 逐行重排、非目标 XML 节点逐字节一致校验与 `Inkscape`/`rsvg-convert` 渲染及零外部像素变化核查；
     * `png-boxes`：支持已核实纯色框（`confirmed_text_only: true` + 四边 2px 纯色校验）或模型去字底图（`--blank-image` + `--lock-outside`）的精确字体渲染、越界/行间距投影/对比度检查；
     * `lock-outside`：在画布对齐校验通过后，将模型局部编辑结果的外部像素从 `original.png` 无损恢复（把非目标漂移压至 0 像素）；
     * `probe-boxes`：借助 OCR 或纯色连通块扫描自动探测候选文本框像素坐标及背景/前景 `#RRGGBB`。
  5. `scripts/visual_qc.py`：**非阻塞建议式视觉自检**——输出并排放大差异热力图 `qc_compare.png`、变化区域高倍局部图 `qc_crops.png`、3×3 空间漂移网格、可选 OCR 核对（含形似字符折叠提示）；传入 `--plan` 时额外执行**逐框变化率、1px 边缘溢出、亮度对比度与逐框 OCR 防互换交叉校验**。
  6. `scripts/audit_output.py`：**非阻塞建议式产物审计**——校验 `case_id`、多种 `output_contract` 格式、PNG/SVG/JSON 完整性、`terms.json` 覆盖度、**`expected_text` vs `observed_text` 形似 Unicode 码位一致性**及跨 ID 标签互换检测。
* **复用方式**：面对新案例时无需改动任何代码，按 `SKILL.md` 顺序执行 `inspect_case.py` → `build_prompt_plan.py` → 根据输入选择 Route A (`svg`) / Route B (`probe-boxes` + `png-boxes`) / Route C (生图模型 + `lock-outside`) → `visual_qc.py` → 写入 `labels_check.json`/`result.json` → `audit_output.py`。

## 好效果

我们在提交包外部的本地测试目录（Windows Python 3.13.5 + Pillow 12.3.0 + NumPy 2.5.4 + fontTools + lxml）对 v2 进行了两套端到端及红蓝对抗测试（v1 线上 Harbor 实测基线为 **89.00 分**，Attempt `#161659`）：

* **已实际验证的测试项与结果**：
  1. **原有回归套件 (`local_tests/run_local_tests.py`) 全通**：
     * `SIM_G04_R01`（定点修正 `MAPs` → `MMPs`）：变化面积 `0.12%`，`qc_status: "pass"`，`audit_passed: true`；
     * `SIM_G04_R02`（4 项 `terms.json` 转中文）：变化面积 `2.44%`，`qc_status: "pass"`，`audit_passed: true`；
     * `SIM_G04_R04`（双行长标题 + 删除 `Threshold > 0.85`）：变化面积 `1.62%`，`qc_status: "pass"`，`audit_passed: true`；
     * 3 项负向边界用例（缺失原图退化、未修改图片告警、缺失契约 `--strict` 拦截）全部通过。
  2. **v2 红蓝对抗测试套件 (`local_tests/test_v2_adversarial.py`, 7/7 项测试全部通过)**：
     * `test_01`（形似 Unicode 与 `fontTools` 缺字防线）：验证 `μ` (`U+03BC`) 与 `µ` (`U+00B5`)、`−` (`U+2212`) 与 `-` (`U+002D`) 混用警告；验证 `FontResolver` + `fontTools` 精确拒绝缺失字体与缺字字符（`missing_glyph`）；验证 `prompt_draft.md` 与 `labels_check_template.json` 输出精确 `U+XXXX` 码位防线；
     * `test_02`（`probe-boxes` + `png-boxes` 端到端双语排版）：3 组纯色框中英双语图（含 `横向偏移 8 μm`、`相位差 Δφ = −15°`、`参考通道延迟 (2.0 ± 0.1) ms`）经 `probe-boxes` 精准检出全部 3 个底色框，`png-boxes` 渲染后框外变化 `0` 像素，`(2.0 ± 0.1) ms` 保持单行不拆，`visual_qc --plan` 与 `audit_output --strict` 全通过，且渲染成品与 `qc_compare.png`/`qc_crops.png` 经人工目视检查清晰无裁剪；
     * `test_03`（复杂渐变底图 `--blank-image` + `--lock-outside`）：验证对 `>18%` 全局错位漂移自动拒绝（`misaligned_candidate`），对 `4%` 局部外溢漂移恢复至框外变化 `0` 像素，且能在保留渐变底图前提下精确叠字；
     * `test_04`（防“两框互换”与形似码位审计）：验证 `audit_output --strict` 拦截 `observed_text` 两框互换及 `μ`/`µ` 静默替换；验证 `visual_qc --plan` 检出漏改框、低对比度框及模拟 OCR 互换标签（`SWAPPED_LABELS_SUSPECTED`）；
     * `test_05`（静态 SVG 快轨与安全校验）：验证 `inspect_case` 识别 `svg`、`deterministic_edit svg --allow-svg-only` 保持非目标 XML 逐字节不变、`<tspan xml:lang=...>` 逐字符一致及表达锁定，并正确拦截坐标框互换（`source_position`）与恶意 `onload` 属性（`unsupported_svg`）；
     * `test_06`（PNG 确定性负向边界）：准确拦截跨线干扰区（`unsafe_background`）、未确认编辑（`unconfirmed_edit`）、保护区重叠（`overlap`）、最小字号排不下（`no_fit`）及 `--no-overwrite` 保护；
     * `test_07`（Harbor Preflight 与 CLI 合规）：确认 `submission/` 无 `__pycache__`/`.pyc`、无软链接、无凭证泄露、全脚本 `--help` 正常。
* **尚未验证与已知限制**：
  * 本地 Windows 测试环境未安装 `Inkscape`、`rsvg-convert`、`fc-match` 与 `RapidOCR`，因此 SVG 光栅化对比与真实 OCR 引擎联调尚未在本地跑通（SVG 测试使用 `--allow-svg-only` 验证 XML、排版与安全门禁，OCR 防互换使用模拟接口验证逻辑）；上述二进制工具链将在官方 Linux Harbor 容器内启用；
  * 当案例背景既非纯色矩形框、又需模型大幅重绘（且存在全局坐标偏移）时，仍需依赖 `environment/resources.yaml` 指定的生图模型，最终精细度受底层生图模型能力限制。
