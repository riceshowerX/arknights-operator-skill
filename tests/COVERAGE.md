# 测试覆盖率报告

本项目使用 [pytest-cov](https://pytest-cov.readthedocs.io/) 进行覆盖率测量。

## 快速运行

\`\`\`bash
# 安装开发依赖（含 pytest-cov）
pip install -e ".[dev]"

# 运行测试并输出覆盖率到终端
python -m pytest tests/ --cov=tools --cov-report=term-missing

# 生成 HTML 覆盖率报告（htmlcov/index.html）
python -m pytest tests/ --cov=tools --cov-report=html

# 生成 XML 覆盖率报告（供 CI/Codecov 使用）
python -m pytest tests/ --cov=tools --cov-report=xml
\`\`\`

## 配置

覆盖率配置位于 `pyproject.toml` 的 `[tool.coverage.run]` 与 `[tool.coverage.report]` 段：

- **分支覆盖率**：`branch = true`（同时统计分支覆盖，而非仅行覆盖）
- **统计范围**：`source = ["tools"]`（仅统计 tools 目录）
- **排除项**：`__init__.py`、`if __name__ == "__main__"`、`pragma: no cover` 标记的代码

## 当前基线（v3.7.1 · 实测快照）

> 数字由 `python -m pytest tests/ --cov=tools --cov-branch` 实测生成，口径与
> `pyproject.toml` 的 `branch = true` 一致。
> 快照时间：v3.7.1（含 `tests/test_audit_380.py`）。

| 指标 | 实测 | 说明 |
|---|---|---|
| 用例数 | **465 passed** | v3.7.0 为 410 |
| 行覆盖（Stmts） | **68.56%**（3938 / 5744） | 语句覆盖 |
| 分支覆盖（Branch） | **58.81%**（1602 / 2724） | 需 `branch = true` 才统计 |
| **综合（Cover）** | **65.42%** | `(3938 + 1602) / (5744 + 2724)`，即 CI 门禁口径 |

**CI 门禁：`--cov-fail-under=58`**。当前综合 65.42%，
余量约 7.4 个百分点：门禁本身已能挡住「删测试/大段代码无覆盖」的回退，
又不会因为个别模块重构就误报。

### 模块明细（综合覆盖率降序）

| 模块 | 行覆盖 | 分支覆盖 | 综合 | 语句数 |
|---|---|---|---|---|
| `constants.py` | 100% | 0% | 100.00% | 49 |
| `data_injector.py` | 86% | 80% | 84.18% | 314 |
| `artifacts.py` | 82% | 0% | 81.82% | 11 |
| `context_annotator.py` | 78% | 73% | 76.76% | 264 |
| `shared_utils.py` | 77% | 73% | 75.91% | 309 |
| `persona_validator.py` | 81% | 66% | 75.41% | 612 |
| `temporal_slicer.py` | 77% | 63% | 72.60% | 308 |
| `relationship_graph.py` | 73% | 69% | 71.67% | 612 |
| `semantic_matcher.py` | 74% | 62% | 70.39% | 165 |
| `canon_checker.py` | 68% | 66% | 67.59% | 330 |
| `assets.py` | 72% | 50% | 66.94% | 95 |
| `version_manager.py` | 69% | 50% | 63.60% | 183 |
| `phase_inferrer.py` | 65% | 60% | 63.25% | 318 |
| `dialogue_fingerprint.py` | 64% | 53% | 60.20% | 516 |
| `skill_writer.py` | 63% | 53% | 59.91% | 152 |
| `pipeline.py` | 60% | 45% | 56.51% | 341 |
| `story_extractor.py` | 58% | 48% | 54.57% | 225 |
| `game_data_parser.py` | 54% | 38% | 49.02% | 531 |
| `prts_client.py` | 50% | 27% | 44.19% | 128 |
| `speech_act_analyzer.py` | 44% | 38% | 41.55% | 241 |
| `cli.py` | 40% | 20% | 36.00% | 40 |

### v3.7.1 覆盖率变化

| 模块 | v3.7.0 | v3.7.1 | 说明 |
|---|---|---|---|
| `game_data_parser.py` | 39.18% | 49% | 补语音模板嵌套/DrName 还原、清洗用例 |
| `version_manager.py` | 34.51% | 63.6% | 补快照/回滚/遗留文件用例 |
| `prts_client.py` | 40.52% | 44.2% | 补分类缓存与离线短路用例 |
| 全项目综合 | 63.22% | 65.42% | 新增代码同步补测，分支覆盖提升 |

## 提升方向

1. **网络代码**：`prts_client.py` / `game_data_parser.py` 的网络请求逻辑可通过 mock 提升覆盖
2. **CLI 主流程**：`pipeline.py` / `skill_writer.py` 的 main() 可通过 function 模式测试
3. **验证器**：`persona_validator.py` / `canon_checker.py` 可补充更多边界用例

## CI 集成

GitHub Actions（`.github/workflows/ci.yml`）的 `test` job 在全部矩阵任务（Ubuntu 3.10/3.11/3.12 与
Windows 3.12）上运行覆盖率门禁 `--cov-fail-under=58`，并在 Ubuntu 3.12 任务中上传 Codecov。

## 注意事项

- 覆盖率是**必要非充分**指标——高覆盖率不等于高质量
- 重点关注分支覆盖率（Branch）而非仅行覆盖率（Stmts）
- 未经测试的代码视为技术债，应逐步补充用例
