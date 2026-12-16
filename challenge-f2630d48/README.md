# G04｜科研绘图：文字修正与中英双语排版 Skill (`sci-figure-text-bilingual` v2)

面向 Agentic Science Playground 题目 `challenge-f2630d48`（科研绘图｜G04｜文字修正与中英双语排版）的可复用 Harbor Skill，采用**「确定性 SVG/纯色框排版快速通道 + 生图模型局部编辑与外部像素锁定 + Unicode/防互换双审计」**混合架构。

## 目录结构

- [`SKILL.md`](./SKILL.md)：Skill 主入口（合法 YAML frontmatter + 面向 DeepSeek Harness 的 5 步混合工作流）
- [`SUBMISSION.md`](./SUBMISSION.md)：官方评审说明（含「好任务」「好作品」「好效果」三节）
- [`GITHUB_URL.txt`](./GITHUB_URL.txt)：GitHub 公开作品直达链接
- [`resources/editing_rules.json`](./resources/editing_rules.json)：四类 G04 场景策略、Unicode 防误改规范与混合排版策略
- [`scripts/unicode_typography.py`](./scripts/unicode_typography.py)：形似字/Unicode 编码扫描、`fc-match` + `fontTools` 缺字核验、科研表达保护与动态规划换行引擎
- [`scripts/inspect_case.py`](./scripts/inspect_case.py)：解析 `/input/` 全量契约、`original.png`/`.svg` 几何与 XML 元信息、安全探测 `resources.yaml` 与字体覆盖度
- [`scripts/build_prompt_plan.py`](./scripts/build_prompt_plan.py)：生成含完整词表、换行建议与 Unicode `U+XXXX` 防线的生图 Prompt 草稿与 `labels_check_template.json`
- [`scripts/deterministic_edit.py`](./scripts/deterministic_edit.py)：确定性引擎（`svg` 零幻觉 XML/tspan 编辑、`png-boxes` 纯色框/去字底图精确叠字、`lock-outside` 外部像素锁定、`probe-boxes` 文本框坐标与颜色探测）
- [`scripts/visual_qc.py`](./scripts/visual_qc.py)：非阻塞视觉自检（差异热力图 `qc_compare.png`、高倍局部图 `qc_crops.png`、逐框防互换/越界/对比度检查与可选 OCR）
- [`scripts/audit_output.py`](./scripts/audit_output.py)：非阻塞输出契约、词表覆盖度、Unicode 码位一致性与防互换审计

## 快速调用示例（Harbor 容器内）

```bash
SKILL_DIR=/skills/weekly-skill
mkdir -p /app/work/qc /app/output

python3 "$SKILL_DIR/scripts/inspect_case.py" --case /input/case.json --task /input/task.md --input-dir /input --out /app/work/case_brief.json
python3 "$SKILL_DIR/scripts/build_prompt_plan.py" --brief /app/work/case_brief.json --rules "$SKILL_DIR/resources/editing_rules.json" --out-prompt /app/work/prompt_draft.md --out-labels-tpl /app/work/labels_check_template.json

# Route A (SVG): python3 "$SKILL_DIR/scripts/deterministic_edit.py" svg --case /input/case.json --plan /app/work/plan.json --out-dir /app/work/det_svg
# Route B (PNG 纯色框): python3 "$SKILL_DIR/scripts/deterministic_edit.py" probe-boxes --image /input/original.png --out /app/work/probed_boxes.json
#                      python3 "$SKILL_DIR/scripts/deterministic_edit.py" png-boxes --plan /app/work/plan.json --out-dir /app/work/det_png
# Route C (复杂底图生图 + 外部像素锁定):
#   调用 environment/resources.yaml 生图模型生成 /app/work/round1_figure.png
#   可选: python3 "$SKILL_DIR/scripts/deterministic_edit.py" lock-outside --original /input/original.png --candidate /app/work/round1_figure.png --rois "..." --out /app/work/round1_locked.png

python3 "$SKILL_DIR/scripts/visual_qc.py" --original /input/original.png --candidate /app/work/round1_figure.png --out-dir /app/work/qc --mode auto
python3 "$SKILL_DIR/scripts/audit_output.py" --result /app/output/result.json --case /input/case.json --out /app/work/audit_report.json
```
