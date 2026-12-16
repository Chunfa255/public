# `challenge-a0e888fa` 提交说明：科研数据清洗与处理

## 好任务

科研分析前的数据整理经常遇到“已发表汇总表转录稿 + 多源存储/编码故障”的现实难题：UTF-8 BOM、GB18030 与 CP1252/Latin-1 编码混杂（如 Western 表格中的 `°C` / `µg/mL` 易被误按 GBK 解码为乱码，或出现 `Âµg/mL` / `Î¼g/mL` / `âˆ’999` 乱码）、题注/多行表头/单位行与尾注混排、Unicode 负号 `−` 与全角数字混入、同一指标同时出现 `mM`/`mm`/`MPa`/`mPa`/`mg·L⁻¹`/`μg/mL`/`K`/`°C` 等混合量纲、`ND` / `<LOD` / `>ULOQ` / `-999` / Excel 错误码（`#N/A`, `#VALUE!`, `#DIV/0!`）与真值 `0` 以及合法领域词（如钠元素 `Na`、对照组 `None`）混淆、近似重复记录存在数值冲突或半空复合主键，以及质量报告数字与最终清洗结果表互相对不上。

与通用脚本直接丢弃异常行或擅自按列均值填补的做法不同，科研汇总表清洗必须**严禁凭空插补缺失值或推断总体统计量**、对原文件保留只读 SHA-256 快照、并确保每一个单元格改动和报告计数都能被独立复算与核验。

## 好作品

本作品构建了一套**声明式规则驱动 + 确定性 `Decimal` 执行 + 独立 CSV 复核 + Harbor `output_contract` 自动对齐**的轻量科研数据清洗 Skill（面向 DeepSeek 64 步 / 900 秒沙箱优化），同时支持针对非规则引擎需求（如跨表主键连接、`mean ± SD` 拆分、分类重编码）的混合 Python 步骤无缝接入复核与结果封装：

* **核心组件**：
  1. [inspect_inputs.py](./scripts/inspect_inputs.py)：为 `/input/` 全量文件建立只读 SHA-256 快照（`/app/work/snapshots/`），单文件权限不足或损坏时逐文件记错而不中断；解析 `/input/case.json` 的 `output_contract`（兼容 dict/list/JSON Schema/`required_files`/`required_fields` 等多种结构），执行 GB18030 vs CP1252/Latin-1/UTF-16 智能编码判别、乱码指纹、多工作表 Excel 扫描、题注行与单位行候选探测、锯齿行与领域易混淆词（`Na`/`None`/`-999`）预警，并输出容量受控的 `case_profile.json`（不对二进制文件做文本截断预览）。
  2. [cleaning_rules_schema.json](./resources/cleaning_rules_schema.json)：外置声明式规则规范，明确 `column_renames` 优先执行（其余规则均按重命名后列名匹配并预警未命中列名）、单位解析优先级（`inline > unit_column > source_unit > units_row`），支持编码与乱码修复、ISO-8601 时区与非猜测日期规范、按列隔离的缺失码语义映射、区分大小写量纲（`M`/`mM`/`μM`/`nM` vs `m`/`mm`/`μm`/`nm`、`MPa` vs `mPa`、`MA` vs `mA`、`MV` vs `mV`、`mS` vs `ms`）与仿射温标（`°C`/`K`/`°F`）的 `Decimal` 换算、物理边界/域值/正则与去重后可选分布诊断（IQR/MAD，默认仅打标）、以及带冲突明细与防半空复合键误合并的近似重复策略，并强制拦截任何统计插补配置。
  3. [apply_cleaning.py](./scripts/apply_cleaning.py)：严格区分 `<LOD` / `>ULOQ` / `ND` / `-999` / Excel 错误码与真值 `0`（含仿射换算后产生的零值），在 `unit_column` 换算后自动同步单位列，避免未解析单位值进入目标量纲 QC 判定，支持多表 `--tag` 隔离执行，保留逐单元格 `cell_audit.jsonl`、可逆映射表 `cleaning_mapping_tables.json`、规范主表与带 `_source_row`/`_source_line`/`_qc_flags` 的审计伴随表。
  4. [verify_and_report.py](./scripts/verify_and_report.py) & [emit_result.py](./scripts/emit_result.py)：以原始 UTF-8 `csv.reader` 逐行逐列直读最终输出 CSV（不跳过全空行、不改写 `m²`/`µg/mL`/`℃` 等符号表头），支持常规流水线与混合自定义步骤独立核验（`--cleaned-csv`，目标文件缺失时诚实报错并置 `passed: false`），独立重算行守恒、数值与分类字段统计、前后变化量、输入/输出 SHA-256 校验和、存储/编码故障摘要及规则依据，生成 `data_quality_report.md` 与含环境版本及产物哈希的 `reproducibility_log.md`，并按扩展名兼容与 `audit_report` 优先规则自动映射校验 `output_contract`（含 `result.json` 自引用与 `--tag`/`--extra-tag` 多表汇总）后输出 `result.json`。
* **使用方式与示例**：参见 [SKILL.md](./SKILL.md) 与已实跑核验的合成调用示例 [minimal_example.md](./examples/minimal_example.md)。

### 适用边界与已知限制（Scope, Dependencies & Limitations）
* **适用范围**：已发表汇总表/实验表的确定性清洗、编码与乱码修复、缺失语义与真值零分离、可逆 `Decimal` 单位换算、近似重复消歧及与产出表严格一致的数据质量报告。
* **不适用范围**：统计建模与假设检验、缺失值统计插补或总体参数推断、出版级图表美化排版、数据库运维与权限治理。
* **运行依赖与已知限制**：
  * 处理 CSV/TSV/JSON 仅依赖 Python 3.10+ 标准库，不依赖外部联网或 API Key；读取 `.xlsx`/`.xlsm` 依赖预装或本地 `openpyxl`（无纯标准库 XML 回退），不支持旧版二进制 `.xls`。
  * 跨量纲摩尔质量换算（如 `mg/L` ↔ `mmol/L`）依赖具体物质分子量，须在 `rules.json` 中提供显式 `factor`。
  * `inspect_inputs.py` 自动识别题注横幅行与单行单位行；多行复合表头需在 `rules.json` 中显式配置 `combine_header_rows`。

## 好效果

* **相对基础 Agent 的工程增益**：通过四步确定性脚本（及非 DSL 混合回退路径）替代一次性手写清洗代码，在实测场景中系统性消除多类高频扣分点：① CP1252 科学符号误判为 GBK 乱码及 UTF-8-BOM 混合乱码；② `mM`/`mm`、`MPa`/`mPa`、`°C`/`K` 及 `unit_column` 未同步导致的单位错算；③ 盲目把 `Na`/`None` 清空或把 `<LOD`/`-999`/Excel 错误码与真值 `0` 混算/均值插补；④ 欧式逗号小数复核放大 1000 倍、半空复合主键误合并、未解析单位误触发目标量纲盖帽、全空行/符号表头触发假一致性报错；⑤ 报告数字与输出 CSV 脱节或遗漏多样化 `output_contract` 字段。
* **本地端到端与对抗验证**：在提交包外（`local_tests/run_e2e_tests.py`）构建了 **13 组覆盖常规、对抗边界与 EGM/v3 回归的端到端测试**（含 GB18030 分号表、缺失语义与禁止插补拦截、多工作表 Excel、Harbor `output_contract` 与 `Na`/`None` 保护、CP1252/混合乱码/多行引号 TSV/UTF-16、题注+单位行+尾注+欧式逗号小数（含 `0.125`/`1.250` 零放大回归与非单位列 `"1.234,5 mg/L"` 解析）+仿射零+冲突保留+去重后 IQR、5,000 行大表预算与嵌套契约+全 `--tag`/`--extra-tag` 多表打包、Excel 尾部空列空行、0 字节空表/自定义缺失标记/MAD、`cap_with_audit+allow_zero:false`/符号表头+全空行直读/二进制与关键词命名表格/权限异常、`mPa`/`MA`/`MV`/`mS`/`mg/m³`/`μg/m³` 单位消歧/混合单位显式 `offset`/`factor`/未解析单位隔离/半空复合键防误合并/`format_decimal` 零与 `1e30`/`2 × 100 mL` 与 `"0A"` 非数字隔离/Excel 错误码/重命名未命中预警、`minimal_example.md` 原文实跑与混合 `--cleaned-csv` 独立核验+多样 `output_contract` 扩展名安全检查，以及 v3 回归：无扩展名 `("audit_report", None)` 正确匹配 `audit_report.json`、非单位列欧式 `"1.234,5 mg/L"` 与 `"<1.234,5 mg/L"` 复核、缺失 `--cleaned-csv` 诚实失败与 `passed: false`、报告与复现日志输入/输出 SHA-256 + 分类统计 + 规则依据验证），并配合 Harbor 纯文本白名单预检全部本地通过（正式案例得分以平台 Harbor 评测为准）。
