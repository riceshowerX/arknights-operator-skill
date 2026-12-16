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

## 当前基线（v3.8.0 · 实测快照）

> 数字由 `python -m pytest tests/ --cov=tools --cov-branch` 实测生成。
> 快照时间：v3.8.0（新增 `tests/test_v380.py`，96 个用例）。

| 指标 | 实测 | 说明 |
|---|---|---|
| 用例数 | **574 passed / 2 subtests** | v3.7.1 为 465 |
| 行覆盖（Stmts） | **70.19%**（4376 / 5971） | 语句覆盖 |
| 分支覆盖（Branch） | **63.64%**（1801 / 2830） | 需 `branch = true` 才统计 |
| **综合（Cover）** | **70.19%** | `(4376 + 1801) / (5971 + 2830)`，CI 门禁口径 |

**CI 门禁：`--cov-fail-under=66`**（v3.7.1 为 58）。当前综合 70.19%，
余量约 4.2 个百分点。

### 模块明细（综合覆盖率降序）

| 模块 | 行覆盖 | 分支覆盖 | 综合 | 语句数 |
|---|---|---|---|---|
| `constants.py` | 100% | — | 100.00% | 51 |
| `cli.py` | 90% | 90% | 90.00% | 40 |
| `data_injector.py` | 86% | 81% | 84.39% | 314 |
| `artifacts.py` | 82% | — | 81.82% | 11 |
| `prts_client.py` | 83% | 75% | 80.81% | 128 |
| `relationship_graph.py` | 81% | 76% | 79.08% | 612 |
| `context_annotator.py` | 80% | 74% | 78.57% | 282 |
| `shared_utils.py` | 78% | 74% | 76.86% | 322 |
| `persona_validator.py` | 81% | 66% | 75.41% | 612 |
| `speech_act_analyzer.py` | 76% | 66% | 72.93% | 306 |
| `temporal_slicer.py` | 76% | 63% | 71.86% | 327 |
| `phase_inferrer.py` | 72% | 68% | 70.52% | 420 |
| `semantic_matcher.py` | 74% | 62% | 70.39% | 165 |
| `assets.py` | 75% | 50% | 69.42% | 95 |
| `canon_checker.py` | 68% | 66% | 67.59% | 330 |
| `version_manager.py` | 69% | 50% | 63.60% | 183 |
| `dialogue_fingerprint.py` | 64% | 53% | 60.20% | 516 |
| `skill_writer.py` | 63% | 53% | 59.91% | 152 |
| `game_data_parser.py` | 64% | 49% | 59.22% | 531 |
| `pipeline.py` | 60% | 44% | 56.34% | 349 |
| `story_extractor.py` | 58% | 48% | 54.57% | 225 |

### v3.8.0 覆盖率变化

| 模块 | v3.7.1 | v3.8.0 | 说明 |
|---|---|---|---|
| `cli.py` | 36.0% | 90.0% | 退出码全分支、`SystemExit`、资产自检、GBK 兜底输出 |
| `prts_client.py` | 44.2% | 80.8% | 离线短路、分类缓存、可重试/不可重试错误、活动模板解析 |
| `speech_act_analyzer.py` | 41.6% | 72.9% | 语义兜底阈值、不进画像、行为链、情绪不对称、行为规则 |
| `game_data_parser.py` | 49.0% | 59.2% | 嵌套模板配平、语音截断回归、档案/语音/Charinfo 解析 |
| `phase_inferrer.py` | 65.4% | 70.5% | 时期档案四条判定路径、时间线抽取、scope 分级 |
| 全项目 | 65.42% | 70.19% | 新增 96 个用例，含 3.8.0 全部新符号 |

## 提升方向

1. `story_extractor.py`（54.6%）与 `pipeline.py`（56.3%）的主流程与失败分支
2. `dialogue_fingerprint.py`（60.2%）的指纹维度边界值
3. 验证器 `canon_checker.py`（67.6%）的冲突判定矩阵

## CI 集成

GitHub Actions（`.github/workflows/ci.yml`）的 `test` job 在全部矩阵任务（Ubuntu 3.10/3.11/3.12 与
Windows 3.12）上运行覆盖率门禁 `--cov-fail-under=66`。

## 注意事项

- 覆盖率是**必要非充分**指标——高覆盖率不等于高质量。3.8.0 新增用例的重点不是「把行点亮」，
  而是锁住几条会静默出错的路径：模板截断、先验压过证据、跨时期台词冒充铁证、切片退化时误报时期数。
- 重点关注分支覆盖率（Branch）而非仅行覆盖率（Stmts）。
