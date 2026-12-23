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

## 当前基线（v3.8.2 · 实测快照）

> 数字由 `pytest --cov=tools --cov-branch --cov-report=json` 实测生成（2026-12-23）。
> 用例覆盖第一、二轮全量审查修复（含 `test_audit_fixes_v382.py`、`test_audit_fixes_v382_round2.py` 与内置拼音表）。

| 指标 | 实测 | 说明 |
|---|---|---|
| 用例数 | **709 passed / 2 subtests** | 无 `pypinyin` 与含 `pypinyin` 环境结果一致 |
| 行覆盖（Stmts） | **71.05%**（5281 / 7433） | 语句覆盖 |
| 分支覆盖（Branch） | **61.23%**（2208 / 3606） | 需 `branch = true` 才统计 |
| **综合（Cover）** | **67.84%** | CI `pytest --cov` 合并统计口径 |

**CI 门禁：`--cov-fail-under=66`**。当前综合 67.84%，余量约 1.84 个百分点。

### 模块明细（综合覆盖率降序）

| 模块 | 行覆盖 | 分支覆盖 | 综合 | 语句数 |
|---|---|---|---|---|
| `constants.py` | 97.5% | 88.9% | 95.92% | 80 |
| `_pinyin_chars.py` | 100.0% | 75.0% | 92.86% | 10 |
| `data_injector.py` | 94.6% | 87.3% | 92.23% | 336 |
| `artifacts.py` | 81.8% | — | 81.82% | 11 |
| `persona_validator.py` | 85.0% | 73.9% | 80.97% | 694 |
| `relationship_graph.py` | 80.9% | 75.0% | 78.82% | 648 |
| `context_annotator.py` | 80.9% | 66.0% | 76.67% | 397 |
| `temporal_slicer.py` | 78.3% | 68.9% | 75.38% | 364 |
| `shared_utils.py` | 76.9% | 72.0% | 75.11% | 425 |
| `assets.py` | 76.8% | 53.8% | 71.90% | 95 |
| `semantic_matcher.py` | 74.0% | 63.4% | 70.72% | 181 |
| `speech_act_analyzer.py` | 73.0% | 62.5% | 69.48% | 330 |
| `version_manager.py` | 72.9% | 56.2% | 68.00% | 229 |
| `phase_inferrer.py` | 68.4% | 64.4% | 67.04% | 472 |
| `canon_checker.py` | 67.2% | 65.6% | 66.60% | 341 |
| `skill_writer.py` | 69.7% | 56.9% | 66.00% | 178 |
| `cli.py` | 64.2% | 71.4% | 65.43% | 67 |
| `pipeline.py` | 64.9% | 54.3% | 62.08% | 507 |
| `game_data_parser.py` | 65.1% | 50.0% | 60.30% | 763 |
| `prts_client.py` | 64.7% | 50.0% | 60.22% | 258 |
| `dialogue_fingerprint.py` | 61.5% | 50.4% | 57.68% | 540 |
| `story_extractor.py` | 31.6% | 21.7% | 28.10% | 507 |

## 提升方向

1. `story_extractor.py`（28.1%）的主流程与失败分支（多数依赖 PRTS 网络抓取与剧情子页组合，适合用录制语料做离线回放测试）
2. `dialogue_fingerprint.py`（57.7%）的维度边界值与长文本分支
3. `prts_client.py`（60.2%）与 `game_data_parser.py`（60.3%）的网络重试与模板异常分支

## CI 集成

GitHub Actions（`.github/workflows/ci.yml`）的 `test` job 在全部矩阵任务（Ubuntu 3.10 / 3.11 / 3.12 / 3.13 与
Windows 3.12）上运行覆盖率门禁 `--cov-fail-under=66`。

## 注意事项

- 覆盖率是**必要非充分**指标——高覆盖率不等于高质量。回归测试的重点是锁住会静默出错的路径：
  模板字段被内链切断、先验压过证据、跨时期台词冒充铁证、切片退化时误报时期数、slug 跨环境漂移、
  缺正文或缺来源文件时假成功。
- 重点关注分支覆盖率（Branch）而非仅行覆盖率（Stmts）。
