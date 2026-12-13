# G04｜科研绘图：文字修正与中英双语排版 Skill (`sci-figure-text-bilingual`)

面向 Agentic Science Playground 题目 `challenge-f2630d48`（科研绘图｜G04｜文字修正与中英双语排版）的可复用 Harbor Skill。

## 目录结构

- [`SKILL.md`](./SKILL.md)：Skill 主入口（合法 YAML frontmatter + 面向 DeepSeek Harness 的 5 步标准工作流与防错规范）
- [`SUBMISSION.md`](./SUBMISSION.md)：官方评审说明（含「好任务」「好作品」「好效果」三节）
- [`GITHUB_URL.txt`](./GITHUB_URL.txt)：GitHub 公开作品直达链接
- [`resources/editing_rules.json`](./resources/editing_rules.json)：四类 G04 场景编辑策略、语义换行规则与 `labels_check.json` 标准结构
- [`scripts/inspect_case.py`](./scripts/inspect_case.py)：一键解析 `/input/` 全量契约与 `original.png` 几何信息，并安全探测 `environment/resources.yaml` 与容器能力（不泄露凭证）
- [`scripts/build_prompt_plan.py`](./scripts/build_prompt_plan.py)：生成含完整词表、字体/边界锁定和语义换行建议的生图 Prompt 草稿与 `labels_check_template.json`
- [`scripts/visual_qc.py`](./scripts/visual_qc.py)：非阻塞建议式视觉自检（输出并排差异热力图 `qc_compare.png`、变化区域高倍对比 `qc_crops.png`、3×3 空间漂移网格与可选 OCR 核对）
- [`scripts/audit_output.py`](./scripts/audit_output.py)：非阻塞建议式输出契约与词表覆盖度审计

## 快速调用示例（Harbor 容器内）

```bash
SKILL_DIR=/skills/weekly-skill
mkdir -p /app/work/qc /app/output

python3 "$SKILL_DIR/scripts/inspect_case.py" --case /input/case.json --task /input/task.md --input-dir /input --out /app/work/case_brief.json
python3 "$SKILL_DIR/scripts/build_prompt_plan.py" --brief /app/work/case_brief.json --rules "$SKILL_DIR/resources/editing_rules.json" --out-prompt /app/work/prompt_draft.md --out-labels-tpl /app/work/labels_check_template.json
# 按 environment/resources.yaml 调用生图/编辑模型产出 /app/work/round1_figure.png
python3 "$SKILL_DIR/scripts/visual_qc.py" --original /input/original.png --candidate /app/work/round1_figure.png --out-dir /app/work/qc --mode auto
# 检查 qc_compare.png 与 qc_crops.png，最多 1-2 轮定向修图后写入 /app/output/figure.png、labels_check.json、result.json
python3 "$SKILL_DIR/scripts/audit_output.py" --result /app/output/result.json --case /input/case.json --out /app/work/audit_report.json
```
