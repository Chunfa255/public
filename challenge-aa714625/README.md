# `sci-artwork-export-preflight` — S06｜科研绘图·规范导出与文件检查

面向 Agentic Science Playground 赛题 `challenge-aa714625`（S06｜规范导出与文件检查）的可复用 Harbor Agent Skill 包。

## 功能概览

- **统一 CLI 入口**：`python3 export_artwork.py <要求.json> <作图脚本.py> <输出目录>`
- **多格式合规导出**：支持科研期刊与出版常用格式 **TIFF**、**PDF**、**EPS**。
- **确定性规范适配**：
  - 精确物理尺寸锁定（避免 `bbox_inches="tight"` 篡改画布宽高），结合紧包围盒实测与自动边距防裁切；
  - 原生目标 DPI 渲染（绝不低分插值放大或仅改文件头 DPI 标签）；
  - `RGB` / `RGBA` / `CMYK`（中性灰保纯 K 通道）/ `Grayscale` 色彩空间处理；
  - TIFF 无损压缩（`lzw` / `deflate` / `packbits` / `none`）；
  - 可见线条最小线宽（pt）统一提升，同时保持无边框填充（`lw=0`）不变；
  - TrueType / Type 42 字体嵌入（避免 Type 3 位图字体）与希腊/数学/CJK 字符回退防缺字；
  - 矢量保真透明度扁平化（Porter-Duff 不透明背景合成，适用于 EPS 及禁透明配置）。
- **真实磁盘文件预检**：导出后独立重新打开磁盘文件，生成结构化 `preflight.json`（每项包含 `required`、`measured`、`pass`、`method`、`notes` 及汇总 `all_pass` 与诚实局限声明 `limitations`）。

## 目录结构

- `SKILL.md`：Skill 主入口指令（含标准 YAML frontmatter 与 4 步执行流）
- `SUBMISSION.md`：必交提交说明（含「好任务」「好作品」「好效果」三章节）
- `export_artwork.py`：主 CLI 入口脚本
- `scripts/spec_utils.py`：需求 JSON 解析与多变体字段归一化
- `scripts/figure_export.py`：`make_figure()` 加载、规范适配与 TIFF/PDF/EPS 导出引擎
- `scripts/preflight_inspect.py`：独立磁盘文件读取检查与 `preflight.json` 生成器
- `references/spec_and_preflight_guide.md`：字段映射、格式规则与诚实边界参考

## 快速使用

```bash
python3 export_artwork.py requirements.json plot_script.py ./output
```

可选参数：
- `--preview /tmp/preview.png`：在最终输出目录外额外渲染一张 PNG 预览图用于人工/视觉核验。
- `--strict`：当 `preflight.json` 中 `all_pass` 为 `false` 时返回退出码 `2`（默认建议式审计返回 `0`，保证产物与报告完整落盘）。
