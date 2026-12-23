# 测试覆盖率报告

本项目使用 [pytest-cov](https://pytest-cov.readthedocs.io/) 进行覆盖率测量。

## 快速运行

```bash
# 安装开发依赖（含 pytest-cov）
pip install -e ".[dev]"

# 运行测试并输出覆盖率到终端
python -m pytest tests/ --cov=tools --cov-branch --cov-report=term-missing

# 生成 HTML 覆盖率报告（htmlcov/index.html）
python -m pytest tests/ --cov=tools --cov-branch --cov-report=html
```

## 配置

覆盖率配置位于 `pyproject.toml` 的 `[tool.coverage.run]` 与 `[tool.coverage.report]` 段：

- **分支覆盖率**：`branch = true`（同时统计分支覆盖，而非仅行覆盖）
- **统计范围**：`source = ["tools"]`（仅统计 tools 目录）
- **排除项**：`__init__.py`、`if __name__ == "__main__"`、`pragma: no cover` 标记的代码

## 当前基线（v3.9.1 · 实测快照）

> 数字由 `pytest tests/ --cov=tools --cov-branch --cov-report=json` 实测生成（2026-12-23）。
> 覆盖前三轮审查修复（`test_audit_fixes*.py`）、内置拼音表、v3.9.0 架构升级专项测试 `test_architecture_v390.py`，
> 以及本轮独立终审新增的 75 项防回归测试 `tests/test_audit_v391.py`（反向验证：同一套测试在未修复的 v3.9.0 上 56 项失败，修复后全部通过）。

| 指标 | 实测 | 说明 |
|---|---|---|
| 用例数 | **810 passed / 2 subtests** | 无 `pypinyin`/`PyYAML`/`jsonschema` 纯标准库环境与全依赖环境结果一致 |
| 行覆盖（Stmts） | **78.00%**（6730 / 8628） | 语句覆盖 |
| 分支覆盖（Branch） | **67.98%**（2839 / 4176） | 需 `branch = true` 才统计 |
| **综合（Cover）** | **74.73%** | CI `pytest --cov` 合并统计口径 |

**CI 门禁：`--cov-fail-under=66`**。当前综合 74.73%，余量约 8.73 个百分点（较 v3.9.0 的 72.64% 提升约 2.09 个百分点）。

### 模块明细（综合覆盖率降序）

| 模块 | 行覆盖 | 分支覆盖 | 综合 | 语句数 |
|---|---|---|---|---|
| `constants.py` | 97.5% | 88.9% | 95.92% | 80 |
| `_pinyin_chars.py` | 100.0% | 75.0% | 92.86% | 10 |
| `data_injector.py` | 94.6% | 87.3% | 92.23% | 336 |
| `agent_brief.py` | 93.6% | 80.9% | 89.67% | 393 |
| `temporal_slicer.py` | 89.2% | 77.2% | 85.41% | 389 |
| `persona_validator.py` | 89.4% | 77.9% | 85.29% | 773 |
| `dialogue_fingerprint.py` | 86.0% | 75.3% | 82.32% | 584 |
| `speech_act_analyzer.py` | 85.4% | 75.5% | 82.09% | 383 |
| `artifacts.py` | 81.8% | 100.0% | 81.82% | 11 |
| `skill_writer.py` | 86.3% | 71.1% | 81.78% | 300 |
| `cli.py` | 80.6% | 85.7% | 81.48% | 67 |
| `relationship_graph.py` | 84.2% | 75.1% | 80.96% | 726 |
| `context_annotator.py` | 81.7% | 68.7% | 78.01% | 416 |
| `shared_utils.py` | 78.5% | 72.7% | 76.34% | 446 |
| `pipeline.py` | 77.1% | 72.1% | 75.78% | 752 |
| `assets.py` | 76.8% | 53.8% | 71.90% | 95 |
| `semantic_matcher.py` | 74.9% | 64.4% | 71.58% | 195 |
| `canon_checker.py` | 71.4% | 69.5% | 70.73% | 420 |
| `version_manager.py` | 72.9% | 56.2% | 68.00% | 229 |
| `phase_inferrer.py` | 68.4% | 64.8% | 67.17% | 472 |
| `game_data_parser.py` | 69.3% | 54.9% | 64.74% | 779 |
| `prts_client.py` | 64.7% | 50.0% | 60.22% | 258 |
| `story_extractor.py` | 33.1% | 23.0% | 29.55% | 514 |
| **合计** | **78.0%**（6730/8628） | **68.0%**（2839/4176） | **74.73%** | **8628** |

### 后续可继续提升的方向

1. `story_extractor.py`（综合 29.55%）的网络抓取编排与子页组合失败分支（适合用录制的 PRTS 原始响应做离线回放测试）；
2. `game_data_parser.py`（64.74%）与 `prts_client.py`（60.22%）的网络超时/限流重试与嵌套模板解析边界；
3. 各校验/分析工具 CLI 的 `--output` 落盘与异常输入端到端组合路径（本轮已在函数层与关键 CLI 层补齐脏数据防御回归测试）。

## CI 集成

GitHub Actions（`.github/workflows/ci.yml`）的 `test` job 在全部矩阵任务（Ubuntu 3.10 / 3.11 / 3.12 / 3.13 与
Windows 3.12）上运行覆盖率门禁 `--cov-fail-under=66`。

## 注意事项

- 覆盖率是**必要非充分**指标——高覆盖率不等于高质量。回归测试的重点是锁住会静默出错的路径：
  模板字段被内链切断、先验压过证据、跨时期台词冒充铁证、切片退化时误报时期数、slug 跨环境漂移、
  缺正文或缺来源文件时假成功。
- 重点关注分支覆盖率（Branch）而非仅行覆盖率（Stmts）。
