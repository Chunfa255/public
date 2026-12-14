# SUBMISSION — S06｜科研绘图·规范导出与文件检查（`challenge-aa714625` v2）

## 好任务

本 Skill（`sci-artwork-export-preflight`）面向科研论文投稿与印刷交付前的**图稿规范化导出与真实文件预检**任务：

- **适用对象与场景**：输入提供技术要求配置文件（JSON）与暴露 `make_figure()` 的 Python `matplotlib` 作图脚本，需要将图稿按规范稳定导出为 **TIFF**、**PDF** 或 **EPS**，并对真实落盘文件开展客观技术指标与画面完整性核验。
- **典型输入与期望产出**：读取 `/input/case.json`、`task.md`、技术要求 JSON 与作图脚本；交付严格按 `file_name` 命名的目标图稿、基于真实读盘实测的 `preflight.json`（含 `required`、`measured`、`pass` 与汇总 `all_pass`），以及严格对齐 `case_id` 与 `output_contract` 的 `result.json`。
- **明确不处理的情况**：不新增科学数据分析、不改写原始实验数据或重设计科研表达；不宣称已通过 Adobe Illustrator / Photoshop / Acrobat 等未实际运行的外部商业软件校验；绝不通过修改 DPI 标签头或插值放大伪造原生高分辨率细节。

## 好作品

v2 架构融合了高分 Skill 的“契约探查 → 确定性导出与独立预检 → 有界视觉微调 → 非阻塞交付审计”闭环：

1. **`SKILL.md`**：5 步清晰执行流，明确要求先读 `/input/case.json` 与 `output_contract`，给出 `export_artwork.py <要求.json> <作图脚本.py> <输出目录>` 标准调用方式、有界（最多 2 轮）修图边界与诚实降级规则。
2. **`scripts/inspect_case.py`**：自动探测 `/input/case.json`（精确提取 `case_id` 与 `output_contract`）、`task.md`、技术要求 JSON、作图脚本特征（CJK/colorbar/alpha/`plt.show`）及运行时工具（`pymupdf`/Poppler/`gs`/`fc-list`），写入 `/app/work/case_brief.json`。
3. **`export_artwork.py`**：根目录标准 CLI 入口，支持跨目录独立运行（自动解析 `/skills/weekly-skill/scripts` 避免包名冲突与 `ModuleNotFoundError`），并支持 `--preview`、`--case`、`--write-result` 与 `--strict`。
4. **`scripts/spec_utils.py`**：支持最多 4 层嵌套 JSON 与常见根包装键（`requirements`/`spec`/`export`/`dimensions` 等）的递归解析、像素/物理单位换算与字段别名归一化。
5. **`scripts/figure_export.py`**：无头安全加载 `make_figure()`（屏蔽 `plt.show` 与后端切换，兼容单轴物理尺寸自动等比缩放、提前扫描脚本 CJK 字形、不破坏 `colorbar` 的 `ListedColormap` 透明扁平化、最小线宽抬升、精确物理尺寸防裁切布局，以及 TIFF CMYK 中性黑保真 / PDF Ghostscript 色彩转换）。
6. **`scripts/preflight_inspect.py`**：独立读盘核验 TIFF（标签 259/262/277/282/283/296/338 与边界墨迹）、PDF（优先 `pymupdf`，若容器无 `pymupdf` 自动回退至 Poppler `pdfinfo`/`pdffonts`/`pdftotext`/`pdftoppm` + 流审计，保障全指标真实实测）与 EPS（DSC 边界框、字体类型、线宽与可选 Ghostscript 光栅化检查）。
7. **`scripts/audit_output.py`**：非阻塞校验 `/app/output/result.json` 与 `/input/case.json` 的 `case_id` / `output_contract` 对齐、文件存在性、占位符清除及 `preflight.json` 口径一致。

## 好效果

由于公开数据集 `paper2arm-task-challenge-aa714625-3216da71@1` 仅包含镜像清单而无公开测试样例，我们在提交包外构建了覆盖 **7 类真实边界场景** 的端到端回归测试集（含完整 `/input/case.json` + `output_contract` 契约审计、嵌套 JSON、单轴等比缩放、带透明度 `scatter` + `colorbar` 扁平化、中文标签 + `plt.show()` 兼容、模拟无 `pymupdf` 回退路径以及诚实失败上限检验）：

- 本地 7/7 场景端到端运行、独立导出 PNG 人工目视检查与提交包纯文本 preflight 校验全部通过（详见本地回归日志）。
- **已知限制**：若运行环境未安装 Ghostscript（`gs`），EPS 无法运行外部 PostScript 光栅化、CMYK PDF 无法转为 `DeviceCMYK`；此时预检器会如实记录实际测量值与 `limitations`，绝不伪造 `"pass": true`。
