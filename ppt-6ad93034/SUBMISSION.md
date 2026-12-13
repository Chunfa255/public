# 作品说明：`academic-ppt-builder`（学术 PPT 生成与编辑 Skill）

## 好任务

科研人员在组会汇报、开题中期、学术会议、答辩与基金评审等高频场景中，反复需要将同一份论文或研究材料重组为面向不同受众与时长约束的演示文稿。通用 Agent 直接操作演示稿时，存在高度集中的系统性痛点：

1. **段落搬运而非主张驱动**：直接把摘要或正文整段塞进文本框，导致满屏文字、缺乏页级叙事角色与讲稿节奏。
2. **证据漂移与静默编造**：关键数值按印象取整、图注与坐标轴脱节，甚至在缺图或仅提供位图时编造占位图或伪造数据。
3. **模板破坏与局部编辑连带损伤**：覆盖目标母版的配色、字体、页脚和占位符结构；修改某一页时顺手破坏未改动页，且多轮修改后缺乏可核查的逐页 diff 与回退快照。
4. **导出塌版盲区**：仅写出 `.pptx` 而不核查文本框溢界、形状碰撞、图片纵横比拉伸、遗留空占位符及跨平台字体替换风险，导致导出 PDF/播放时文字被裁或版式崩塌。

本题聚焦“组织页面，也保留证据映射”的完整闭环，要求交付既原生可编辑、又可追溯、可复核且能稳定复跑的学术 PPT Skill，具有极高的真实科研落地价值。

---

## 好作品

`academic-ppt-builder` 是面向 Harbor 沙箱（DeepSeek Harness，`64` 次调用 / `900s` 预算）设计的可复用 Skill。整体架构遵循“**确定性重活进轻量脚本 + 非阻塞建议式审计 + 严格母版继承与证据保真**”原则，由 `SKILL.md`、2 份 JSON 契约资源、1 份合成最小示例和 5 个职责清晰的 Python 脚本组成（全部为纯 UTF-8 文本文件）：

### 核心工作流（5 步闭环）

| 步骤 | 脚本入口 | 核心能力与产出 |
| :---: | :--- | :--- |
| **1** | `scripts/inspect_case.py` | 自动读取 `/input/case.json`、`task.md`、`material.json`、`artifacts/slide-workorder.json` 及全部附带资产，识别运行模式（`generate` / `edit` / `adapt`）、目标页数/受众/时长，解析 `target-template.pptx` 的主题色/字体与全部 `SlideLayout` 占位符几何坐标，为 `starting-deck.pptx` 自动留存未修改基线快照，并调用 `fc-list` 预警字体替换风险；输出 `/app/work/case_profile.json` 与紧凑的 `case_brief.md`。 |
| **2** | `scripts/extract_assets.py` | 从 `material.json`、PDF（PyMuPDF 优先，`pdftotext` 回退）、CSV/TSV 表格与独立图像中抽取章节、关键数值锚点、表格及真实图像像素尺寸/纵横比；显式标记缺图或“纯位图无原表不可取数”条目，严禁编造。输出 `evidence_index.json`、`evidence_brief.md` 与 `extracted_figures/`。 |
| **3** | `scripts/build_or_edit_deck.py` | 基于声明式 `deck_spec.json` 执行三类操作：<br>• **`generate`**：直接打开真实 `target-template.pptx` 继承母版与布局，支持粗体前缀要点、CJK/英文感知字号自适应、锁定原纵横比插图、原生样式化表格、结论提示条与 Speaker Notes，并自动清理未使用的空占位符；<br>• **`edit`**：编辑前自动保存回退快照（支持 `--rollback` 一键回退），`keep` 页面 100% 保持原 XML 零改动，仅精准更新指定页槽位/图表/备注，支持 `add`/`delete`/`reorder`；<br>• **`adapt`**：将起点稿迁移适配至目标母版并记录前后映射。<br>产出原生可编辑 `/app/output/presentation.pptx` 与逐页 `/app/work/diff_log.json`。 |
| **4** | `scripts/render_and_audit.py` | 执行**非阻塞建议式** OOXML 几何与内容体检（页数对齐、母版尺寸继承、非破坏性保留校验、越界/坍缩几何、形状重叠、CJK 感知文本溢出估算、过小字号、遗留空占位符、`TODO`/`TBD` 占位词、图片纵横比失真、字体可用性、讲稿与证据覆盖率），并调用 LibreOffice `soffice --headless`（独立 profile）导出真实 `/app/output/presentation.pdf` 与 `pdftoppm`/PyMuPDF 渲染逐页 PNG 预览（`previews/slide-XX.png`），同步检查渲染空白异常。 |
| **5** | `scripts/emit_result.py` | 校验磁盘真实产出文件，组装完整包含 `output_contract` 全部 7 个必填根字段（`case_id`, `status`, `editable_source`, `export_artifact`, `content_map`, `compliance_checks`, `exceptions`）及任意扩展根字段的 `/app/output/result.json`，并同步生成便于人工复核的 `evidence_map.md`、`change_log.md` 与 `speaker_notes.md`。 |

### 适用条件与诚实边界

- **依赖环境**：`python3`、`python-pptx`、`Pillow`、`PyMuPDF`（可选回退 `pdftotext`/`pdftoppm`）、`LibreOffice (soffice)`、`fc-list`（均已预装于官方 Harbor 镜像 `weekly-skills-dsh-science-20261031-r2`）。
- **异常处理边界**：缺图时不造占位图；仅位图无原表时不凭空读数重绘；母版槽位不足时在安全边距内回退原生文本框并记入 `exceptions`；若运行环境缺失 PDF 渲染器，诚实将 `status` 标为 `partial` 并在 `exceptions` 中说明，绝不伪造 PDF 或虚报完成。

---

## 好效果

我们在完全独立于提交包的本地测试集（`local_tests/`）上构建了覆盖 `generate`、`edit`、`adapt` 与缺陷注入的端到端回归套件，并对导出 PNG 进行了逐页视觉核查：

1. **三类核心场景全部端到端通过（零告警、真渲染）**：
   - **`generate`（5 页学术会议汇报）**：继承 16:9 母版模板，整合论文 PDF、数据表与真实高分折线/柱状图，生成原生可编辑 `presentation.pptx` + 5 页真实导出 PDF 与 5 张 PNG 预览；`status = "completed"`，全部 7 项 `output_contract` 根字段齐备，OOXML 几何/溢出/重叠/空槽/占位词/图片失真/证据缺失计数均为 `0`。
   - **`edit`（4 页非破坏性局部编辑 + 回退验证）**：保留第 1–2 页原 XML 零改动（`non_destructive_edit = true`），精准替换第 3 页数据与实测图表、删除旧草稿页、新增局限性页，并实测 `--rollback` 从自动快照完整恢复原始 4 页起点稿。
   - **`adapt`（跨模板精简适配）**：将 4 页组会草稿重构为 3 页基金评审版并完整记录逐页前后来源与修改原因。
2. **缺陷注入反向审计 100% 命中且非阻塞**：
   - 在刻意注入 6 类典型缺陷（页数不符、`TODO` 占位词、文本框溢出、遗留空占位符、缺失证据引用、图片纵横比严重拉伸）的测试稿上，`render_and_audit.py` 一次性全部检出（`6/6` 类命中）并保持非阻塞退出码 `0`，确保 DeepSeek Agent 可精准定点修复而不陷入重试死循环。
3. **视觉实检驱动的工程修正**：
   - 通过对渲染 PNG 的逐页目视检查，提前发现并根除了 `python-pptx` 调整占位符单维尺寸时 OOXML `<a:xfrm>` 隐式丢失继承 `top/left` 坐标的问题，以及表格动态行高导致图注贴近的排版隐患，显著降低了相较基础 Agent 直接写脚本时的塌版返工率。

> 注：以上为本地合成测试集验证结果，并非官方隐藏评测集分数；正式 3 案例 × 3 重复对照成绩由 Harbor 平台统一运行生成。
