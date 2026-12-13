# SUBMISSION — S06｜科研绘图·规范导出与文件检查（`challenge-aa714625`）

## 好任务

本 Skill（`sci-artwork-export-preflight`）面向科研论文投稿与印刷交付前的**图稿规范化导出与真实文件预检**任务：

- **适用对象与场景**：已有可运行的 Python `matplotlib` 作图脚本（暴露 `make_figure()` 返回 `Figure` 对象）与期刊/出版社技术要求 JSON，需要将科研图稿稳定导出为合规的 **TIFF**、**PDF** 或 **EPS** 文件，并对落盘文件开展客观指标核验的场景。
- **典型输入**：
  1. 技术要求配置文件（JSON）：声明目标文件名 `file_name`、格式、物理宽高（mm/cm/in）、DPI、颜色模式（RGB/CMYK/Grayscale）、压缩方式、最小线宽（pt）、字体与嵌入约束、透明度策略、矢量保留与文件大小上限。
  2. 提供 `make_figure()` 函数的 Python 作图脚本。
- **期望产出**：
  1. 严格按 `file_name` 命名、满足技术规范且画面完整的目标图稿（TIFF/PDF/EPS）；
  2. 基于真实磁盘文件实测生成的 `preflight.json`（逐项包含 `required`、`measured`、`pass`、`method`、`notes` 及汇总 `all_pass`）；
  3. 符合平台统一约定的 `result.json`。
- **明确不处理的情况**：不新增科学数据分析、不改写原始实验数据或重新设计科研图表表达形式；不宣称已完成 Adobe Illustrator / Photoshop / Acrobat 等外部商业桌面软件的兼容验证；不通过仅修改文件头 DPI 标签或低分辨率插值放大来伪造高分辨率位图细节。
- **任务价值**：科研绘图在交互预览阶段看似正常，直接 `savefig` 却极易触发边缘文字与图外图例被裁、缩小单栏尺寸后子图标签重叠、希腊/数学符号缺字、Type 3 位图字体被拒稿、EPS/PDF 透明通道导致印刷异常、或 `bbox_inches="tight"` 意外篡改物理尺寸等高频返工问题。将“规范适配—格式导出—独立读盘预检”固化为可复用 Skill，可显著降低人工反复调参和错漏报风险。

## 好作品

Skill 包采用“精简主指令 + 确定性模块化脚本 + 建议式诚实预检”的架构，根目录与模块分工如下：

- **`SKILL.md`**：入口规范（包含标准 `name`/`description` YAML frontmatter），定义 4 步直通执行流：读取需求与作图脚本 → 调用 `export_artwork.py` 导出并预检 → 依据 `preflight.json` 定位并修复真实失败项 → 写出与 `preflight.json` 一致的 `result.json`。
- **`export_artwork.py`**：根目录主 CLI 入口，严格遵循 `export_artwork.py <要求.json> <作图脚本.py> <输出目录>` 调用约定（另支持 `--preview` 输出外部核验预览图、`--strict` 控制退出码）。默认采用非阻塞建议式输出，即使存在个别超限或环境受限项也确保文件与完整实测报告落盘。
- **`scripts/spec_utils.py`**：宽容 JSON 需求归一化器，兼容 `width_mm`/`size_mm`/`dimensions`/`figsize`、`color_mode`/`color_space`、`transparency`/`allow_transparency`/`flatten_transparency` 等多变字段命名，并将物理尺寸、线宽、文件大小统一换算到标准单位。
- **`scripts/figure_export.py`**：无头安全加载与合规适配引擎：
  1. 预设 `Agg` 后端、`pdf.fonttype=42` / `ps.fonttype=42`（TrueType 嵌入，规避 Type 3）及字体回退链（自动映射 Arial/Helvetica 等至系统度量兼容字体并追加 `DejaVu Sans` 及按需 CJK 字体，避免缺字）；
  2. 递归提升所有可见线条/坐标轴脊线/刻度/误差棒/描边的线宽至 `min_line_width_pt`，同时保持 `lw=0` 的无边框填充不变；
  3. 当格式为 EPS、非 RGBA TIFF 或配置禁用透明度时，采用 Porter-Duff 背景合成将 Artist 的 RGBA/alpha 扁平化为不透明色彩并设 `alpha=1.0`，在不整图光栅化的前提下保留 PDF/EPS 矢量路径；
  4. **精确物理尺寸 + 防裁切/防重叠排版**：不使用会改变画布宽高的 `bbox_inches="tight"`，而是锁定 `fig.set_size_inches(w_in, h_in)`，在目标画布显著缩小或存在子图标签/边缘溢出时，按比例微调字体（不低于下限）、调用 `tight_layout` 并迭代调整子图边距，确保紧包围盒落入 `[0, 1] × [0, 1]`；
  5. 分格式导出：TIFF 原生目标 DPI 渲染并支持中性灰保纯 K 通道的 CMYK 转换及 LZW/Deflate/PackBits/None 压缩；PDF 保留矢量并按需通过 Ghostscript 转换 CMYK/DeviceGray 或仅对超密集数据层选择性栅格化；EPS 输出规范 DSC 边界框与 Type 42 字体。
- **`scripts/preflight_inspect.py`**：独立磁盘文件预检器。导出完成后重新从磁盘打开目标文件：对 TIFF 读取像素尺寸、Tag 282/283/296 分辨率、Tag 259 压缩、Tag 262/277 色彩通道及图像边界墨迹；对 PDF 使用 `pymupdf` 检查 MediaBox、矢量路径数、描边宽度、嵌入字体/Type 3 列表、文本缺字替换符、`/ExtGState` `/ca`/`/CA` 与 `/SMask` 透明度及 150 DPI 渲染完整性；对 EPS 解析 `%%HiResBoundingBox`、字体资源与 `/FontType`、`setlinewidth`、矢量算子及可选 Ghostscript 渲染结果。
- **`references/spec_and_preflight_guide.md`**：字段别名映射、格式处理规范、`preflight.json` 结构和诚实边界说明，便于复用到新的期刊规范与测试案例。

## 好效果

由于本题公开数据集 `paper2arm-task-challenge-aa714625-3216da71@1` 仅包含环境清单（`public-manifest.json`）而无公开测试样例，本 Skill 在本地构造了覆盖 TIFF、PDF、EPS 及诚实失败检验的 5 个自备端到端测试案例（测试脚本与产物置于提交包外部，未混入提交包），实测结果如下：

1. **单栏期刊 TIFF（`89×65 mm`、`300 DPI`、`RGB`、`LZW`、最小线宽 `0.5 pt`、含希腊字母 `α/β/μm/±/°C/−1`、旋转刻度、图外图例与 `suptitle`）**：
   - 首轮运行中预检器真实捕获到原 `6×4 in` 缩放到单栏 `89×65 mm` 后左右边缘文字裁切（`tight_bbox_norm=[-0.0176, 0.0326, 1.02, 0.98]`）；引入按画布缩放比例自适应字号与迭代边距优化后复测，**11/11 项通过**（实测 `88.9847 × 65.024 mm`、`1051×768 px`、`300.0 DPI`、`RGB`、`lzw`、最小线宽 `0.5 pt`、`0.1045 MB`、`0` 缺字告警），PNG 预览目视确认文字完整无裁切、无重叠。
2. **印刷级高分 CMYK TIFF（`120×80 mm`、`600 DPI`、`CMYK`、`LZW`、禁透明、热图+色条+误差棒双子图）**：
   - **11/11 项通过**，实测 CMYK 模式、LZW 压缩、无透明通道、无边缘裁切，预览目视确认色条标签与右侧坐标轴标签间距清晰。
3. **双栏矢量 PDF（`180×105 mm`、`RGB`、保留矢量、嵌入字体、禁 Type 3、禁透明扁平化、最小线宽 `0.75 pt`、含 LaTeX 公式与半透明置信带/散点）**：
   - **10/10 项通过**：实测精确 `180.0 × 105.0 mm`、`57` 条矢量路径、`0` 张内嵌位图、`3` 个嵌入 TrueType 字体（`Type 3 = 0`、`未嵌入 = 0`）、`has_transparency = false`（无 `/ca < 1` 或 `/SMask`）、实测最小描边 `0.75 pt`、`0.0411 MB`；预览目视确认双子图间无标签重叠（修复了初版右侧 `Selectivity (%)` 贴靠左侧边框的问题）。
4. **投稿级 EPS（`100×75 mm`、矢量保留、嵌入字体、禁 Type 3、禁透明、最小线宽 `0.5 pt`）**：
   - **9/9 项通过**：实测精确 `100.0 × 75.0 mm`（`%%HiResBoundingBox`）、`392` 个矢量路径算子、嵌入 Type 42 字体 `['DejaVuSans-0', 'DejaVuSans-1']`（`type3 = 0`）、实测 `setlinewidth = 0.5 pt`、无透明算子、`0.0431 MB`。
5. **诚实失败边界检验（300 DPI TIFF 设置极端不可能上限 `max_file_size_mb = 0.001`）**：
   - 脚本未降低 DPI 伪造通过，如实报告 `file_size` 失败（实测 `0.0862 MB > 0.001 MB`）且 `all_pass = false`（9/10 通过）。

**已知限制与边界**：
- 本地 Windows 测试环境未安装 Ghostscript（`gs`），因此本地对 EPS 的验证停留在 DSC/PostScript 结构解析与导出前紧包围盒检查，并在 `preflight.json` 的 `limitations` 中如实声明未运行外部 PostScript 光栅化器；在装有 `gs` 的 Linux 容器中将自动启用 Ghostscript 渲染检查及 PDF 的 `DeviceCMYK` / `DeviceGray` 矢量色彩空间转换。
- 若运行环境未安装 Ghostscript 且配置文件强制要求导出 `CMYK` 模式 PDF，Matplotlib PDF 后端仅能输出 `DeviceRGB`，预检器会如实记录 `color_mode` 不通过而非伪造通过。
- 若输入作图脚本使用硬编码绝对像素定位的复杂自定义插图或极端长文本标题，在极小物理画布上仍可能需要结合 `preflight.json` 提示对作图脚本局部微调。
