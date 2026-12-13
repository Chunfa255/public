# 提交说明 — 论文转学术 PPT (`paper-to-academic-ppt`)

## 好任务
科研论文是面向读者的连续论证，而学术汇报 PPT 是面向听众、受限于固定时长、页数和机构模板的页级离散表达。现有通用 Agent 在“论文转学术 PPT”场景下并非无法生成幻灯片，而是频繁产生无法进入真实科研汇报流程的缺陷产物：
1. **主线退化为段落切片**：把摘要和各节正文机械截断贴进文本框，听众看不到“研究问题 → 核心方法 → 关键证据 → 边界局限”的汇报主线；
2. **证据链断裂与图文错位**：页面引用的图号/表号在原文中不存在，数值与单位在搬运中被改写，或将论文中的原理示意图误表述为实测实验数据；
3. **模板破坏与版面崩坏**：抛开给定 `.pptx` 模板重建空白演示稿，覆盖原有母版配色/页脚；长句塞进占位符后垂直溢出或缩成难以辨认的小字号；
4. **备注缺位与渲染不可复核**：演讲备注缺失或简单复述页面要点，且缺少导出 PDF/PNG 的版面与字体回退检查。

本题聚焦“结构重写 + 页级证据映射 + 模板原生继承 + 导出渲染核验”这一高频科研刚需，具有明确的可复核标准与真实学术汇报价值。

## 好作品
本作品为面向 Harbor 官方 DeepSeek Harness（64 次请求 / 900 秒预算）设计的轻量、确定性、非阻塞 Skill（`SKILL.md` + 5 个职责单一的 Python 脚本 + 2 份声明式 JSON 规则 + 1 份合成最小示例）：

1. **契约与模板侦察 (`scripts/inspect_case.py`)**：自动解析 `/input/case.json`、`task.md`、`workorder`、目标 `.pptx` 模板及起始演示稿的母版/版式/占位符坐标、主题色与字体，并通过 `fc-list` 提前识别缺失字体与兼容回退方案。
2. **论文结构化抽取与图表索引 (`scripts/extract_paper.py`)**：基于双栏阅读顺序重排与页眉页脚去噪，输出带物理页码与块锚点 `[pXX_bYYY]` 的紧凑 `paper_digest.md`；建立图/表/公式/定量陈述注册表，自动区分 `schematic_or_diagram` 与 `experimental_data_plot` 并裁剪提取高分辨率原图（扫描件/乱码页自动标记 OCR 建议与不确定性）。
3. **模板原生建稿与局部编辑 (`scripts/build_deck.py`)**：由声明式 `deck_plan.json` 驱动，支持两种真实工作流：
   - **新建模式 (`create`)**：直接继承真实模板 `.pptx`，保留母版/版式/主题色/页脚，按原始纵横比插入实提论文原图、生成原生可编辑表格，并在 PowerPoint Speaker Notes 中写入与页面要点分离的过渡语、强调点、实验条件/限制与 Q&A 证据。
   - **编辑/适配模式 (`edit` / `adapt`)**：在 `starting-deck.pptx` 上定向更新/删除/追加指定页，输出逐页 `deck_diff` 记录。
4. **真实渲染导出与版面自检 (`scripts/render_and_inspect.py`)**：使用隔离配置调用 LibreOffice headless 导出真实 PDF 与逐页 PNG（若宿主机无 LibreOffice 则诚实标记 `pdf_exported: false` 并提供几何预览回退），自动检测越界、重叠、文本溢出、极小字号、图片纵横比失真、空白页、边缘裁切与 PDF 字体替换。
5. **非阻塞合规审计 (`scripts/audit_output.py`)**：对照 `case.json` 与 `paper_index.json` 自动检查 `output_contract` 根字段齐全度、页数约束、图号/表号真实性、示意图与实验数据表述边界以及演讲备注与正文重复率（Jaccard 告警），全部为建议式输出，避免重门禁拖垮 64 步预算。

**适用条件与边界**：适用于英文或中文科研论文 PDF、Markdown 或结构化研究材料，以及标准 OpenXML `.pptx` 模板/起始稿。对加密 PDF、纯扫描低清页或无法裁剪的复杂位图公式，脚本严格遵循诚实原则不编造数据，并在 `uncertainty` 中明示人工复核指引。

## 好效果
正式 3 个隐藏案例的对照分（加载本 Skill vs. 基础 Agent）由平台 Harbor 评测环境统一运行产出，本提交不预设或虚构平台评测分数。

在本地端到端验证环境（Windows Python 3.13 + `python-pptx` + `pymupdf` + 合成双栏科研论文 PDF 与带母版/示例页的 `.pptx` 模板，测试脚本保存在工作区外 `work/local_test/run_e2e_test.py`）中，本 Skill 通过了全部自动化与视觉自检：
- **新建全流程（6 页汇报）**：成功清理模板示例页并继承母版/版式；准确识别并裁剪 `Fig. 1`（自动分类 `schematic_or_diagram`）与 `Fig. 2`（自动分类 `experimental_data_plot`）以及 4×4 结构化 `Table 1`；最终生成 6 页可编辑 `.pptx`，几何与视觉检查 `0` 处越界、`0` 处重叠、`0` 处文本溢出，`audit_output.py --strict` 零错误通过（因本地 Windows 测试机未安装 LibreOffice，脚本如实记录 `pdf_exported: false` 于 `uncertainty`，在含 `office-renderer` 的 Harbor Linux 容器中将自动执行 LibreOffice 真实 PDF 导出与逐页 PNG 渲染）。
- **编辑模式实测 (`edit`)**：基于既有演示稿完成指定页更新、删除与追加操作，正确产出 3 条逐页 `deck_diff` 变更记录且 OpenXML 重新打开无异常。
- **反幻觉负例测试**：人为在页面中注入论文不存在的 `Fig. 99` 引用后，`audit_output.py` 准确拦截并报错（`passed: false`），验证了页级证据回溯机制的有效性。
