# SUBMISSION.md — 科研绘图｜G04｜文字修正与中英双语排版 (`sci-figure-text-bilingual`)

## 好任务

本 Skill 面向科研绘图中的**「文字修正与中英双语排版」（G04）**任务，解决科研插图在投稿、答辩或双语复用阶段反复出现的高频痛点：

* **适用对象与场景**：已有科研示意图、机理通路图、算法流程图与技术路线图（位图 PNG/JPG 等），需要在不破坏原有视觉结构的前提下完成以下四类编辑：
  1. **定点错字与缩写修正**（如 `MAPs` → `MMPs` 等容易被生图模型拼错或误改大小写的专业缩写）；
  2. **按确认术语表进行中文转换或中英双语排版**（依据 `terms.json` 与 `font_rules.json` 逐项映射并保持框内均衡换行与层级）；
  3. **多处文字、科学符号、上下标与公式修正**（如希腊字母、化学/数学公式、单位与比较符号的准确渲染）；
  4. **长标题无损重排与指定文本/阈值删除**（保留全部科学限定语，避免截断或删除后留下残影与断线）。
* **典型输入与期望产出**：
  * 输入：`/input/case.json`、`/input/task.md`、`/input/capability_scope.json`、`/input/font_rules.json`、`/input/original.png`，以及可选的 `/input/terms.json` 与运行环境声明 `environment/resources.yaml`。
  * 产出：`/app/output/figure.png`（严格匹配目标语言版本的实际修正图稿）、`/app/output/labels_check.json`（逐标签核对记录与非目标保留核查）以及 `/app/output/result.json`（含 `case_id` 与 `output_contract` 全部必填字段的诚实结果元数据）。
* **明确不处理的情况**：
  * 不替代作者自行发明或意译未在 `terms.json` / `task.md` 中确认的专业术语；
  * 不为了迎合狭小版面而擅自删减科学限定语、统计阈值或实验条件；
  * 不因为任务说明使用中文而擅自将要求保持英文的图稿改为中文，也不额外生成案例未要求的语言版本；
  * 不在输入原图缺失或生图接口不可用时编造虚假图稿或伪造验证通过记录。
* **为什么这个任务值得做**：直接用简单自然语言让生图模型改科研图，极易出现字母拼写漂移、语言误切换、漏翻局部小标签、中英混排溢出遮挡以及非目标箭头/配色被大面积重绘的问题。将“契约解析 → 确定性词表与换行规划 → 结构化生图约束 → 像素差异与局部高倍自检 → 输出契约审计”封装为可复用 Skill，可显著提高文字准确率与版面稳定性。

## 好作品

本 Skill 采用**「主入口流程清晰 + 轻量确定性脚本辅助 + 非阻塞建议式自检」**的架构，共 9 个纯 UTF-8 文本文件（不含任何二进制文件、软链接或凭据），严格适配 Harbor DeepSeek Harness 的 64 步 / 900 秒运行预算：

* **入口与配置分工**：
  * `SKILL.md`：定义合法 YAML frontmatter（`name`、`description`）、4 条不可违背准则（语言锁定、术语与科学保真、非目标图形保护、诚实落盘）以及 5 步标准工作流，包含路径自动解析（优先 `/skills/weekly-skill`，回退脚本相对路径）与早落盘/限轮次（最多 2 轮定向重试）预算纪律。
  * `resources/editing_rules.json`：沉淀四类 G04 场景的 Prompt 构造指令、中英文字符宽度估算比例与不拆词规则（保护 `数值+单位`、化学式/缩写、`p < 0.05` 等不可断行片段）、双语堆叠默认规范及 `labels_check.json` 推荐结构。
* **四个确定性辅助脚本**：
  1. `scripts/inspect_case.py`：一步解析 `/input/` 全量输入契约、读取 `original.png` 几何尺寸与纵横比、自动归一化多种结构的 `terms.json`，并自动探测容器内 `environment/resources.yaml` 与可用工具/字体/环境变量名（严格脱敏，绝不输出任何 API Key/Token 值），生成精简的 `/app/work/case_brief.json`。
  2. `scripts/build_prompt_plan.py`：基于 `case_brief.json` 与 `editing_rules.json` 自动生成包含完整 1-to-1 词表、长度比与语义换行建议的 `/app/work/prompt_draft.md`，以及预填充词表条目的 `/app/work/labels_check_template.json`，防止模型遗漏任何确认术语或 `font_rules.json` / `capability_scope.json` 约束。
  3. `scripts/visual_qc.py`：**非阻塞建议式视觉自检**——对比 `original.png` 与候选 `figure.png` 的分辨率/纵横比一致性、像素变化率、外边缘 3px 截断风险与 3×3 空间变化分布，自动生成并排对比与放大差异热力图 `qc_compare.png`、变化区域自动聚类高倍对比图 `qc_crops.png`，并在容器具备 OCR 后端（`rapidocr_onnxruntime` / `pytesseract`）时自动做关键词出现/消除核查（无 OCR 时如实标明 `unavailable`，绝不报错阻塞）。
  4. `scripts/audit_output.py`：**非阻塞建议式产物审计**——校验 `/app/output/result.json` 与 `/input/case.json` 的 `case_id`、`output_contract` 路径存在性、PNG 可读性、`labels_check.json` 占位符残留检查以及 `terms.json` 术语覆盖度。
* **复用方式**：面对新的 G04 案例时，无需改动任何脚本代码；只需按 `SKILL.md` 依次运行 `inspect_case.py` → `build_prompt_plan.py` → 调用 `environment/resources.yaml` 声明的生图模型 → `visual_qc.py`（检查对比图与局部放大图并做最多 1–2 轮定向修图）→ 写出 `labels_check.json` / `result.json` 并执行 `audit_output.py` 即可完整复用。

## 好效果

由于官方 4 个隐藏案例（`G04-R01` 至 `G04-R04`）仅公开了 `case.json` 契约元数据、未公开真实原图和容器内实时生图接口，我们在提交包外部的本地测试目录构造了对应场景的合成测试集（Python 3.13.5 + Pillow 12.3.0 + NumPy 2.5.4），对全套脚本进行了端到端实跑并对所有输出对比图进行了人工目视检查：

* **已实际验证的测试项与结果**：
  1. **合成定点修正用例（模拟 `G04-R01`：`MAPs` → `MMPs`）**：全链路通过，`visual_qc.py` 测得变化面积 `0.12%`、`status: "pass"`，差异热力图与 `qc_crops.png` 精准自动定位到目标框并清晰呈现原图 `MAPs` 与改后 `MMPs` 局部对比，`audit_output.py --strict` 零错误零警告通过。
  2. **合成词表转中文用例（模拟 `G04-R02`：4 项 `terms.json` 映射）**：`inspect_case.py` 与 `build_prompt_plan.py` 完整提取并预填充全部 4 条词表；`visual_qc.py` 测得变化面积 `2.44%`、`status: "pass"`；`audit_output.py --strict` 验证 4/4 术语均在 `labels_check.json` 中核对通过。
  3. **合成长标题重排与阈值删除用例（模拟 `G04-R04`：双行长标题 + 删除 `Threshold > 0.85`）**：`visual_qc.py` 自动聚类检出顶部标题与中部阈值两个变化区域（变化面积 `1.62%`），`qc_crops.png` 清晰确认长标题完整双行排版且阈值文字消除后连接线完整无损，`audit_output.py --strict` 通过。
  4. **异常与边界用例（3 项负向测试）**：
     * 缺失原图时 `visual_qc.py` 保持退出码 `0` 并返回结构化 `status: "error"` 诊断；
     * 未发生实际修改的相同图片输入触发 `virtually identical (<0.02%)` 告警；
     * 缺失 `output_contract` 字段或产物文件时 `audit_output.py --strict` 准确拦截（退出码 `1`）并列出具体缺失项。
  5. **提交包预检**：使用 `playground submit --dry-run` 与 `playground trace validate` 验证了纯文本打包合规性（无二进制、无软链接、无凭据泄露）。
* **已知限制与可能失败的场景**：
  * 本次本地测试使用程序合成 PNG 模拟生图模型产物，**尚未**在官方 Harbor 沙箱内实测真实生图模型（如 `environment/resources.yaml` 指向的具体模型）对复杂中文字体笔画、极小字号数学公式或高密度双语标签的一次生成成功率；
  * 当运行容器内未安装 OCR 引擎（如 `rapidocr_onnxruntime` / `tesseract`）且执行 Agent 不具备直接看图能力时，脚本只能提供像素变化率、3×3 空间分布与局部截图文件，无法单靠纯脚本保证文字拼写 100% 无误；
  * 若生图模型在连续多轮编辑中发生全局画风漂移，本 Skill 通过限制最大重试轮次并要求每轮基于 `original.png` 重新编辑来降低退化风险，但最终字体笔画精细度仍受底层生图模型能力上限约束。
