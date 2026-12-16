"""打包契约测试：打包资产清单与仓库内容必须一致。

为什么单独建这个文件：v3.8.0 发布后两条 CI（CI/Package、Release/Build）
同时失败，原因只是新增了 `tools/_data/speech_act_prototypes.json`，
而两处 workflow 里写着 `len(data) == 6`。计数式断言把「新增资产」
和「资产丢失」混成同一种失败，且错误信息只报总数、不报文件名。

现在清单只在 `.github/scripts/check_packaged_assets.py` 维护一份，
本文件负责保证这份清单不会和仓库实际内容漂移——漂移在本地 `pytest`
就先红，不必等 CI 跑完。
"""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / ".github" / "scripts" / "check_packaged_assets.py"


def _load_script():
    """按路径加载打包校验脚本（它不是包内模块，不能直接 import）。"""
    assert SCRIPT.is_file(), f"缺少打包校验脚本：{SCRIPT}"
    spec = importlib.util.spec_from_file_location("check_packaged_assets", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def _names(directory: Path, suffix: str) -> set[str]:
    return {p.name for p in directory.glob(f"*{suffix}")}


class TestManifestMatchesRepo:
    """清单与仓库实际文件必须一一对应。"""

    def test_data_manifest_matches_directory(self):
        mod = _load_script()
        actual = _names(ROOT / "tools" / "_data", ".json")
        assert set(mod.REQUIRED_DATA) == actual, (
            "tools/_data 清单漂移："
            f"清单缺 {sorted(actual - set(mod.REQUIRED_DATA))}，"
            f"清单多 {sorted(set(mod.REQUIRED_DATA) - actual)}"
        )

    def test_prompt_manifest_matches_directory(self):
        mod = _load_script()
        actual = _names(ROOT / "tools" / "_prompts", ".md")
        assert set(mod.REQUIRED_PROMPTS) == actual, (
            "tools/_prompts 清单漂移："
            f"清单缺 {sorted(actual - set(mod.REQUIRED_PROMPTS))}，"
            f"清单多 {sorted(set(mod.REQUIRED_PROMPTS) - actual)}"
        )

    def test_manifests_have_no_duplicates(self):
        mod = _load_script()
        assert len(mod.REQUIRED_DATA) == len(set(mod.REQUIRED_DATA))
        assert len(mod.REQUIRED_PROMPTS) == len(set(mod.REQUIRED_PROMPTS))


class TestAssetsAreWired:
    """资产必须被代码引用，避免「打进包但没人读」的孤儿文件。"""

    def test_every_data_asset_is_referenced_by_code(self):
        sources = "\n".join(p.read_text(encoding="utf-8") for p in (ROOT / "tools").glob("*.py"))
        orphan = [name for name in _names(ROOT / "tools" / "_data", ".json") if name not in sources]
        assert not orphan, f"这些资产没有任何 tools/*.py 引用：{orphan}"

    def test_every_data_asset_is_valid_json(self):
        for path in sorted((ROOT / "tools" / "_data").glob("*.json")):
            try:
                json.loads(path.read_text(encoding="utf-8"))
            except json.JSONDecodeError as exc:  # pragma: no cover - 失败时才走
                pytest.fail(f"{path.name} 不是合法 JSON：{exc}")

    def test_package_data_glob_covers_both_directories(self):
        """pyproject 的 package-data 必须同时覆盖 _data 与 _prompts。"""
        pyproject = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
        assert "_data/*.json" in pyproject
        assert "_prompts/*.md" in pyproject

    def test_manifest_in_recursive_includes_assets(self):
        manifest = (ROOT / "MANIFEST.in").read_text(encoding="utf-8")
        assert "recursive-include tools/_data *.json" in manifest
        assert "recursive-include tools/_prompts *.md" in manifest


class TestCheckerScriptBehaviour:
    """校验脚本自身的判别力：缺项要报错，多出项不报错。"""

    def test_missing_asset_is_reported(self, tmp_path, monkeypatch, capsys):
        import zipfile

        mod = _load_script()
        wheel = tmp_path / "x-0.0.0-py3-none-any.whl"
        with zipfile.ZipFile(wheel, "w") as zf:
            # 只放一个必需项，其余故意缺失
            zf.writestr("tools/_data/" + mod.REQUIRED_DATA[0], "{}")
        missing = mod.check_wheel(str(wheel))
        assert len(missing) == len(mod.REQUIRED_DATA) - 1 + len(mod.REQUIRED_PROMPTS)
        assert all("tools/_" in name for name in missing)

    def test_extra_asset_is_not_an_error(self, tmp_path, capsys):
        import zipfile

        mod = _load_script()
        wheel = tmp_path / "y-0.0.0-py3-none-any.whl"
        with zipfile.ZipFile(wheel, "w") as zf:
            for name in mod.REQUIRED_DATA:
                zf.writestr("tools/_data/" + name, "{}")
            for name in mod.REQUIRED_PROMPTS:
                zf.writestr("tools/_prompts/" + name, "# x")
            zf.writestr("tools/_data/brand_new_asset.json", "{}")
        assert mod.check_wheel(str(wheel)) == []
        assert "清单外资产" in capsys.readouterr().out

    def test_main_fails_when_dist_missing(self, tmp_path, capsys):
        mod = _load_script()
        assert mod.main(["prog", str(tmp_path)]) == 1
        assert "未找到 wheel" in capsys.readouterr().err
