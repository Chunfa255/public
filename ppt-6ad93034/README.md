# `academic-ppt-builder` — 学术 PPT 生成与编辑 Skill (`ppt-6ad93034`)

面向 Bohrium Agentic Science Playground 赛题 **`ppt-6ad93034`（学术 PPT 生成与编辑）** 的可复用 Harbor Agent Skill。

## 核心能力
- **真实母版继承生成（`generate`）**：直接基于 `target-template.pptx` 的母版、配色、字体与布局占位符生成原生可编辑 `presentation.pptx`，内置 CJK/英文感知字号自适应、锁定原纵横比插图、原生样式化表格、结论提示条、讲稿备注及空占位符清理。
- **非破坏性局部编辑与回退（`edit`）**：编辑前自动留存快照（支持 `--rollback` 一键回退），`keep` 页面 100% 保持原 XML 零改动，仅精准更新指定页内容/图表/备注，并记录逐页 `diff_log.json`。
- **跨模板与受众适配（`adapt`）**：支持将已有起点稿迁移至新母版模板，同时追踪前后页级对应关系。
- **非阻塞 OOXML 几何体检与真渲染预览**：自动检测页数、越界、碰撞、溢界、空占位符、`TODO` 占位词、图片纵横比失真、字体可用性及证据覆盖率，并调用 LibreOffice + `pdftoppm`/PyMuPDF 导出真实 PDF 与逐页 PNG 预览。
- **页级证据映射与契约输出**：输出完整包含 7 项必填根字段的 `/app/output/result.json`，并伴随生成 `evidence_map.md`、`change_log.md` 与 `speaker_notes.md`。

## 目录结构
- [SKILL.md](./SKILL.md) — Agent 调用入口与 5 步执行工作流
- [SUBMISSION.md](./SUBMISSION.md) — 作品说明（好任务 / 好作品 / 好效果）
- [GITHUB_URL.txt](./GITHUB_URL.txt) — 公开仓库链接声明
- `resources/` — [deck_spec_schema.json](./resources/deck_spec_schema.json)、[output_contract.json](./resources/output_contract.json)
- `examples/` — [minimal_example.md](./examples/minimal_example.md)（标明为合成示例）
- `scripts/` — `common.py`、`inspect_case.py`、`extract_assets.py`、`build_or_edit_deck.py`、`render_and_audit.py`、`emit_result.py`

## 运行依赖
`python3`（`python-pptx`、`Pillow`、`PyMuPDF`）与系统工具 `soffice`（LibreOffice）、`pdftoppm`、`pdftotext`、`fc-list`（官方 Harbor 镜像 `weekly-skills-dsh-science-20261031-r2` 均已预装）。详见 [SKILL.md](./SKILL.md) 与 [examples/minimal_example.md](./examples/minimal_example.md)。
