#!/usr/bin/env python3
"""校验 wheel / sdist 里的领域资产是否齐全。

背景（v3.8.1）：CI 原先用 `len(data) == 6` 断言资产数量，v3.8.0 新增
`speech_act_prototypes.json` 后立刻假红——计数断言把「新增资产」和
「资产丢失」混成同一种失败，且错误信息只报总数不报名字，排查成本高。

现在的规则：
1. 必需资产**逐个点名**校验，缺哪个报哪个；
2. 清单外多出的文件只打印提示，不影响结论（新增资产不必改 CI）；
3. 唯一的真源是本文件的 `REQUIRED_DATA` / `REQUIRED_PROMPTS`，
   tests/test_v380.py 会断言它与仓库 `tools/_data`、`tools/_prompts`
   的实际内容一致——清单漂移会在本地 `pytest` 就先红，不必等 CI。

用法：python .github/scripts/check_packaged_assets.py [dist 目录]
"""

from __future__ import annotations

import glob
import os
import sys
import tarfile
import zipfile

# 领域资产：wheel 安装态下 assets.data_dir() 要能读到，缺一个就可能运行时崩
REQUIRED_DATA = (
    "context.schema.json",
    "emotion_lexicon.json",
    "misconceptions.json",
    "operator_db.json",
    "pinyin_map.json",
    "speech_act_prototypes.json",
    "speech_act_rules.json",
)

# Prompt 模板：builder 类工具读取，缺失时只有走到对应步骤才报错，容易漏
REQUIRED_PROMPTS = (
    "correction_handler.md",
    "intake.md",
    "knowledge_analyzer.md",
    "knowledge_builder.md",
    "merger.md",
    "persona_analyzer.md",
    "persona_builder.md",
)


def _report(kind: str, present: set[str], required: tuple[str, ...], prefix: str) -> list[str]:
    """打印单个目录的比对结果，返回缺失项（带前缀）。"""
    missing = [prefix + name for name in required if name not in present]
    extra = sorted(present - set(required))
    print(f"{kind} {prefix}: {len(present)} 个，缺 {len(missing)} 个")
    for name in sorted(present):
        print(f"  - {prefix}{name}")
    if extra:
        # 不失败：新增资产合法，只是提示清单该更新了
        print(f"  ! 清单外资产（不改也不影响构建）：{[prefix + n for n in extra]}")
    return missing


def check_wheel(path: str) -> list[str]:
    with zipfile.ZipFile(path) as zf:
        names = zf.namelist()
    print(f"\n== wheel: {os.path.basename(path)}（{len(names)} 个条目）")
    data = {n.split("tools/_data/", 1)[1] for n in names if n.startswith("tools/_data/") and n.endswith(".json")}
    prompts = {n.split("tools/_prompts/", 1)[1] for n in names if n.startswith("tools/_prompts/") and n.endswith(".md")}
    return _report("wheel", data, REQUIRED_DATA, "tools/_data/") + _report(
        "wheel", prompts, REQUIRED_PROMPTS, "tools/_prompts/"
    )


def check_sdist(path: str) -> list[str]:
    with tarfile.open(path) as tf:
        names = tf.getnames()
    print(f"\n== sdist: {os.path.basename(path)}（{len(names)} 个条目）")
    # sdist 用 MANIFEST.in 的 recursive-include 收全量，路径带 <name>-<ver>/ 前缀
    data = {n.rsplit("/tools/_data/", 1)[1] for n in names if "/tools/_data/" in n and n.endswith(".json")}
    prompts = {n.rsplit("/tools/_prompts/", 1)[1] for n in names if "/tools/_prompts/" in n and n.endswith(".md")}
    return _report("sdist", data, REQUIRED_DATA, "tools/_data/") + _report(
        "sdist", prompts, REQUIRED_PROMPTS, "tools/_prompts/"
    )


def main(argv: list[str]) -> int:
    dist = argv[1] if len(argv) > 1 else "dist"
    wheels = sorted(glob.glob(os.path.join(dist, "*.whl")))
    sdists = sorted(glob.glob(os.path.join(dist, "*.tar.gz")))
    if not wheels:
        print(f"未找到 wheel：{dist}/*.whl", file=sys.stderr)
        return 1
    if not sdists:
        print(f"未找到 sdist：{dist}/*.tar.gz", file=sys.stderr)
        return 1

    missing = check_wheel(wheels[-1]) + check_sdist(sdists[-1])
    if missing:
        print(f"\n打包不完整，缺 {len(missing)} 项：", file=sys.stderr)
        for name in missing:
            print("  -", name, file=sys.stderr)
        return 1
    print("\n资产校验通过：必需项全部在包内。")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
