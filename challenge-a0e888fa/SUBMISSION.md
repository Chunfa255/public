# `challenge-a0e888fa` 提交说明：科研数据清洗与处理

## 好任务

科研分析前的数据整理经常遇到“已发表汇总表转录稿 + 多源编码/格式污染”的现实难题：不同表头与全角/不可见字符混入、UTF-8 BOM 与 GB18030 编码错位、同一指标同时出现 `mg/L` / `μg/mL` / `mg/mL` 等混合单位、`ND` / `<LOD` / `-999` / 空白与真值 `0` 混为一谈、大小写或空格差异导致的近似重复记录，以及质量报告数字与最终清洗结果表互相对不上。

与通用脚本直接丢掉报错行或擅自按列均值填补的做法不同，科研场景必须**严禁凭空插补总体统计量**、保留原始只读快照、并确保每一个单元格改动和报告计数都能被独立复算和审计。

## 好作品

本作品构建了一套**声明式规则驱动 + 确定性 `Decimal` 执行 + 报告自检互校**的轻量科研数据清洗 Skill（面向 DeepSeek 64 步 / 900 秒 Harbor 沙箱优化）：

* **核心组件**：
  1. [inspect_inputs.py](./scripts/inspect_inputs.py)：自动对 `/input/` 建立只读 SHA-256 快照（`/app/work/snapshots/`），诊断编码、BOM、分隔符、锯齿行、不可见字符、缺失语义候选与行内单位，输出紧凑的 `case_profile.json`。
  2. [cleaning_rules_schema.json](./resources/cleaning_rules_schema.json)：外置声明式规则规范，支持显式定义缺失码语义、可逆单位换算系数、QC 物理边界和主键/近似键消歧策略，并在规则加载前显式校验禁止统计插补。
  3. [apply_cleaning.py](./scripts/apply_cleaning.py)：严格区分 `<LOD` / `ND` / `-999` 与数值 `0`，采用 `Decimal` 完成可逆单位换算与日期规范化，保留原始精度与逐单元格 `cell_audit.jsonl`，同时输出无冗余列的主清洗表和带 `_source_row`/`_qc_flags` 的审计伴随表。
  4. [verify_and_report.py](./scripts/verify_and_report.py) & [emit_result.py](./scripts/emit_result.py)：从最终输出 CSV 独立重算全表缺失率、异常与重复统计，以非阻塞建议模式校对“数表一致”并输出 `data_quality_report.md`、`reproducibility_log.md` 与 `result.json`。
* **使用方式与适用条件**：参见 [SKILL.md](./SKILL.md) 与合成调用示例 [minimal_example.md](./examples/minimal_example.md)；仅依赖 Python 标准库（读取 `.xlsx` 时使用沙箱预装或本地 `openpyxl`），不依赖外部联网或 API Key。

## 好效果

* **确定性收益**：相比裸写一次性 Pandas 脚本的基线，本 Skill 在结构化的四步流水线中强制实现了：① 原始快照零覆盖；② 禁止非法均值/中位数填补；③ 混合单位与 `<LOD` 阈值的精确无损转换；④ 大小写/空格/全半角差异近似重复自动归组与冲突标出；⑤ 质量报告全部统计量由产出表实算生成，消除“报告与表对不上”的问题。
* **本地端到端验证**：已在提交包外构造 3 组贴近“已发表汇总表转录故障”的合成评测案例（1. GB18030 编码 + 混合单位 + 日期格式故障；2. 缺失语义 + `<LOD` + 近似重复 + QC 超限；3. 空表/缺失字典/冲突异常边界），端到端验证全部通过且零非法插补（正式测试案例成绩待平台 Harbor 评测后补充记录）。
