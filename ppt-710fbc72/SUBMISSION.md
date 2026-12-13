# 学术 PPT 模板与格式适配（`ppt-710fbc72`）作品说明

## 好任务

在科研组会、学位答辩与学术会议准备中，“将论文或旧演示稿迁入指定学术 PPT 模板”是高频刚需，但现有通用 AI Agent 生成的演示稿往往“表面像 PPT，实际不可用”：
1. **母版与版式失真**：把整段论文原文硬贴进空白页（Blank），丢失目标模板的母版（`slideMaster`）、版式（`slideLayout`）、占位符继承关系与主题色/主题字体；或只修前几页，整册页脚/标题位置参差不齐。
2. **排版越界与不可读压缩**：文字溢出文本框后靠无限压小字号硬塞，或在 4:3 旧稿迁 16:9 新模板时直接拉伸形状，导致图表纵横比变形、坐标轴和图例难以辨认。
3. **导出链路黑箱与证据断链**：PPTX 导出 PDF 后出现字体静默替换、版面重排或图片丢失却无人察觉；页内主张、数字与图号缺乏指向原论文/原稿的逐页溯源，难以复核或继续编辑。

本题聚焦**模板真实套用、版式约束、字体颜色、图表等比适配、批量一致性与导出渲染闭环**，直击科研汇报进入真实学术流程的“最后一公里”。

---

## 好作品

本作品构建了面向 Harbor DeepSeek Harness（64 步 / 900 秒预算）的轻量化、高确定性 Skill —— **`academic-ppt-template-adapter`**。核心工程设计是将易出错的 OOXML 模板解析、几何排版、等比缩放与导出审计收进 **5 个职责单一、日志克制的 Python 脚本**，把论文主线提炼、页级主张与讲稿创作留给 Agent，审计阶段坚持**非阻塞建议式（Advisory）**反馈，绝不靠重门禁卡死执行预算。

### 核心流程（5 步闭环）

| 步骤 | 脚本 | 输入 | 输出与核心能力 |
|---|---|---|---|
| 1. 契约与环境探查 | `scripts/inspect_case.py` | `/input/case.json`, `task.md`, `/input` | 自动识别模板/起始稿/论文/图表、提取 `output_contract` 与页数/时长约束，探测 `soffice`/`pdftoppm`/`pdffonts`/`fc-list` 已安装中英文字体 |
| 2. 多源材料剖析 | `scripts/inspect_materials.py` | 目标模板 `.pptx`、起始稿 `.pptx`、论文 `.pdf`、独立图表 | 解析目标模板 `slideMasters`/`slideLayouts`/占位符几何/主题 XML（`clrScheme`、`fontScheme`）；提取起始稿正文/表格/讲稿/图片（自动检出旧稿图表拉伸率）；按阅读顺序提取论文 `[pXX_bYYY]` 块定位与图表题注 |
| 3. 真实模板构建 | `scripts/build_deck.py` | 目标模板 + `deck_spec.json` + `resources/layout_rules.json` | 直接基于 `Presentation(template_path)` 清除样例页并保留母版/版式/主题；优先写入原生占位符并安全维护 `xfrm` 几何；执行有底线的字号阶梯（正文 ≥ 12pt，拒绝压到不可读）；严格等比缩放居中图表（0% 失真）；统一页脚/页码/讲稿备注并输出 `build_manifest.json` |
| 4. 导出渲染与字体核查 | `scripts/render_deck.py` | 生成的 `.pptx` | 通过隔离配置文件的无头 LibreOffice 导出 `.pdf` 并渲染逐页 `.png`；比对 PPTX 声明字体与 PDF 实际嵌入字体，显式记录字体替换与页数一致性（`render_report.json`） |
| 5. 综合非阻塞体检 | `scripts/audit_output.py` | `.pptx`, 模板, 渲染 PNG, `render_report.json`, `result.json`, `case.json` | 联合核验母版继承率、越界/重叠/塌缩文本框、可读字号底线、图表失真度、跨页标题锚点一致性、空白页/边缘裁切/丢图像素指标及 `result.json` 溯源契约，输出逐页 `fix_hints` |

### 适用条件与异常处理
- **适用场景**：论文 PDF → 指定学术模板汇报 PPT；4:3 / 旧版 PPTX 演示稿 → 新版 16:9 / 机构母版模板迁移；中英文混排学术汇报。
- **异常处理**：模板缺目标版式/占位符时自动降级到最接近的继承版式并在安全版心内补框（记入 `change_records`）；文本超容达 12pt 底线时发出 `overflow_warnings` 建议精简或拆页；图表文件缺失时以显式占位提示替代崩溃并记入 `uncertainty`；导出工具缺失时诚实标记 `skipped_missing_soffice`，不伪造导出结果。

---

## 好效果

> **说明**：正式三案例对比评测与白板分数由 Bohrium Harbor 平台在评测环境统一运行生成。以下仅为本地开发期基于**自建合成验证集**（非官方测试集）的实测对照与回归结果。

在本地合成验证套件（Case A：含 37.5% 拉伸变形图表的旧 4:3 学术稿 + 2 页双栏合成论文 PDF → 16:9 学术母版模板；Case B：15 条超长文本压力测试 + 缺失图表 + 合成空白 PNG 故障注入）上的实测表现：

| 验证项 | 原始旧稿 / 压力故障状态 | 加载本 Skill 实测结果 |
|---|---|---|
| 母版与版式真实继承 | 4:3 旧模板、版式混杂 | **5/5 页**真实继承目标 16:9 模板母版与原生版式，自动清理模板样例页且保留完整主题 XML |
| 图表等比适配 | 旧稿 `Fig. 1` 存在 **37.5%** 宽高比拉伸变形 | `inspect_materials.py` 检出失真，`build_deck.py` 重排后整册最大失真降至 **0.0%** |
| 排版越界、重叠与塌缩保护 | Case B 注入 15 条超长文本与缺失图表 | Case A 终版 `audit_output.py` **0 错误 / 0 警告**；Case B 守住 **12.0pt** 字号底线并准确触发 `overflow_warnings` 与 `figure_missing` 记录 |
| 视觉与故障检出 | Case B 注入空白渲染 PNG | `audit_output.py` 准确捕获 `near_blank_rendered_slide`（`ink_ratio=0.0000`）；Case A 5 页本地几何渲染预览经逐页人工目视确认无重叠、无截断 |
| 讲稿与页级溯源 | 仅旧稿零散备注 | **5/5 页**完整保留/补齐讲稿备注，每页均含 `source_refs`，`result.json` 完整满足 `output_contract` |

*环境边界说明*：本地 Windows 验证主机未安装 LibreOffice（`soffice`），`render_deck.py` 已验证在缺失 `soffice` 时诚实返回 `skipped_missing_soffice` 而不伪造 PDF；Linux Harbor 容器预装 `office-renderer` 后将自动启用完整的 `soffice -> PDF -> pdffonts/pymupdf -> PNG` 导出闭环。
