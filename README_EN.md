<div align="center">

<img src="docs/assets/icon.png" width="96" alt="Arknights Operator Skill icon">

# Arknights Operator Skill

**Distill Arknights operator dialogue & lore into verifiable, reproducible, and rollback-friendly Persona archives and Agent Skills.**

[中文文档](README.md) · [Skill Entry](SKILL.md) · [Artifact Contract](docs/ARTIFACTS.md) · [Fidelity Notes](docs/FIDELITY.md) · [Changelog](CHANGELOG.md)

<p>
  <a href="https://github.com/riceshowerX/arknights-operator-skill/actions/workflows/ci.yml"><img src="https://github.com/riceshowerX/arknights-operator-skill/actions/workflows/ci.yml/badge.svg?branch=main" alt="CI"></a>
  <a href="https://github.com/riceshowerX/arknights-operator-skill/releases"><img src="https://img.shields.io/github/v/release/riceshowerX/arknights-operator-skill?display_name=tag&label=release&color=2563EB" alt="Release"></a>
  <a href="pyproject.toml"><img src="https://img.shields.io/badge/python-3.10%20%E2%80%93%203.13-2563EB.svg" alt="Python"></a>
  <a href="pyproject.toml"><img src="https://img.shields.io/badge/runtime%20deps-0-0F172A.svg" alt="Zero runtime dependencies"></a>
  <a href="tests/"><img src="https://img.shields.io/badge/tests-810%20passed-059669.svg" alt="Tests"></a>
  <a href="tests/COVERAGE.md"><img src="https://img.shields.io/badge/coverage-72.64%25%20(gate%20%E2%89%A566%25)-059669.svg" alt="Coverage"></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-0F172A.svg" alt="License"></a>
</p>

<sub>Python 3.10+ · Zero runtime third-party dependencies · Toolchain makes no LLM calls · MIT License · Unofficial fan project</sub>

</div>

---

## Contents

- [What It Does](#what-it-does)
- [Architecture](#architecture)
- [Core Capabilities](#core-capabilities)
- [Quick Start](#quick-start)
- [CLI Reference](#cli-reference)
- [Artifacts & Exit Codes](#artifacts--exit-codes)
- [Quality & Testing](#quality--testing)
- [Fidelity & Limitations](#fidelity--limitations)
- [License & Copyright](#license--copyright)

---

## What It Does

Instead of hand-writing a character card or pasting a whole wiki page into a system prompt, this project separates **quantifiable evidence** from **prose generation**, then checks the result against the operator's real voice lines:

1. **Quantify (Python, stdlib only)** — Fetch voice lines, operator profiles, and story dialogues from PRTS Wiki (or load local files). Annotate speaker, interlocutor, scene, and story phase; compute an 8-dimension linguistic fingerprint, 9-category speech-act profile, relationship graph, and temporal slices.
2. **Brief & Compose (Python brief + AI Agent)** — `tools/agent_brief.py` compiles `agent_brief.md`: writing contracts, a character fact card, previous validation feedback, quantitative constraints, **stratified samples of real voice lines** (grouped by interlocutor, speech act, and situation), and a timeline skeleton. An AI Agent then reads that brief (plus templates in `tools/_prompts/`) to write `knowledge.md` and `persona.md` — writing sample dialogue from real lines instead of guessing from percentages.
3. **Validate (Python, stdlib only)** — Test the written persona back against real dialogue (`persona_validator.py`) and cross-check lore claims across sources (`canon_checker.py`), with `--strict` quality gates for CI and automation.

| Fact | Detail |
|---|---|
| Runtime dependencies | **0** third-party packages (Python ≥ 3.10 standard library only; HTTP via `urllib.request`) |
| Toolchain LLM calls | **None** — fetching, annotating, statistics, and validation cost **0 tokens** and need no API key |
| Where a model is needed | Writing `knowledge.md` and `persona.md` prose via an AI Agent (e.g. Claude Code or any Agent Skills-compatible client) |
| Default output | `operators/<slug>/` containing machine-generated JSON, Agent-written Markdown, and a generated `SKILL.md` entry |
| Repository as a Skill | The repo root `SKILL.md` is itself a valid Agent Skill named `create-operator` |

---

## Architecture

```mermaid
flowchart LR
    subgraph Fetch["1. Fetch (Python)"]
        F1["game_data_parser.py"] --> FD["operator_data.json"]
        F2["story_extractor.py"] --> FS["story_data.json"]
    end
    subgraph Annotate["2. Annotate (Python)"]
        A1["context_annotator.py<br/>scene · interlocutor · phase"] --> AC["context.json"]
    end
    subgraph Analyze["3. Analyze (Python)"]
        N1["fingerprint · speech acts<br/>relations · temporal slices"] --> ND["4 profile JSON files"]
    end
    subgraph Brief["4. Evidence Brief (agent_brief.py)"]
        BR["Constraints + feedback<br/>+ stratified voice lines"] --> BM["agent_brief.md"]
    end
    subgraph Compose["5. Compose (AI Agent)"]
        W1["Reads agent_brief.md +<br/>tools/_prompts/ contracts"] --> WM["knowledge.md<br/>persona.md"]
    end
    subgraph Validate["6. Validate (Python)"]
        V1["persona_validator.py"] --> VP["persona_validation.json"]
        V2["canon_checker.py"] --> VC["validation.json"]
    end

    Fetch --> Annotate --> Analyze --> Brief --> Compose --> Validate
    Validate --> Finish["7. skill_writer + version_manager<br/>in-character SKILL.md · meta.json · snapshots"]
    Finish -- "missing prose: pending_ai_draft<br/>resume after AI writes drafts" --> Validate

    classDef blue fill:#EFF6FF,stroke:#2563EB,color:#1E3A8A;
    classDef dark fill:#0F172A,stroke:#0F172A,color:#F8FAFC;
    class F1,F2,A1,N1,BR,V1,V2 blue;
    class W1,WM,BM dark;
```

Every tracked artifact filename and `--resume` completion rule comes from a single module, [`tools/artifacts.py`](tools/artifacts.py) — preventing filename contract drift. `agent_brief.md` is a derived input brief for the AI and intentionally stays out of `STEP_ARTIFACTS` so it never breaks resume rules. The step names remain `fetch → annotate → analyze → validate → write`.

---

## Core Capabilities

- **8-dimension linguistic fingerprint** (`dialogue_fingerprint.py`): sentence-length distribution (percentiles, CV, rhythm), pause markers, self-reference, 12-category weighted emotion lexicon, rhetorical devices, address terms, nature imagery, and n-gram catchphrases. Supports contextual slicing by scene/interlocutor/phase.
- **9 speech-act categories** (`speech_act_analyzer.py`): `invite`, `evade`, `question`, `commit`, `comfort`, `restrain`, `presence`, `directive`, and `threat`, plus context-aware confidence and interaction-chain detection. TF-IDF semantic fallback (`--semantic`) is **off by default** because it is noisy on short Chinese lines; when enabled, its labels are capped at 0.5 confidence and excluded from profile aggregates.
- **Relationship graph** (`relationship_graph.py`): Aho-Corasick entity matching with a built-in 33-operator canonical database (custom JSON supported via `--operator-db`), case-insensitive alias normalization with cycle protection, generic-nickname false-positive guards, 12 relation types, 0.0–1.0 strength scores with evidence line IDs, and cross-phase trajectories. Contextual output is self-contained (`annotated_relations` and `global_graph` embedded in `relationship_graph.json` and also synced to `context.json`).
- **Phase inference & temporal slicing** (`phase_inferrer.py`, `temporal_slicer.py`): Main-story and event prefix mappings, historical-affiliation prefix filtering (e.g. "former Babel" is not current affiliation), interactive review (`--interactive`), Mann-Whitney U significance and Cohen's d effect size in pure Python, small-sample warnings (<5 lines), and emotion-arc detection.
- **Persona scoring with honest denominators** (`persona_validator.py`):
  - Core layers: Layer 0 (`0.35`), Layer 1 (`0.10`), Layer 2 (`0.20`), Layer 3 (`0.10`), Layer 4 (`0.05`), Layer 5 (`0.20`).
  - Independent extensions: `style_consistency` (`0.15`, from `fingerprint.json`) and `relationship_tone` (`0.05`, from relationship data). They are merged into `overall_score` **only when present and scored**, with weights renormalized across active layers. Skipped checks return `score=None` instead of a fake 100.
  - Layer 5 counts one violation per taboo per line (pass-rate scoring); unobserved catchphrases in Layer 2 are neutral (`not_observed`), never penalized.
  - `--strict` exits with code **1** if `overall_score < 60` or there are no testable rules, while still writing the report. Error/empty results never overwrite an existing `--output` file.
- **Lore cross-checking** (`canon_checker.py`): Source-priority conflict resolution and misconception checks. `load_sources` raises `FileNotFoundError` by default for missing files (pass `skip_missing=True` to opt into skipping). `--strict` writes the full report and then exits **1** on conflicts or warnings.
- **Deterministic slugs**: `to_slug` uses a bundled GB2312 (6,763 characters) pinyin table plus word-level overrides (`tools/_pinyin_chars.py`) and never imports `pypinyin` at runtime — output is byte-identical whether or not `pypinyin` is installed.
- **Single orchestration backbone (`SKILL.md` + `pipeline.py`)**: the root `SKILL.md` is now a thin SOP around `pipeline.py` rather than a parallel 14-command manual. Gone are the stale `/tmp/operator_data_out.txt` path mismatches, `relationship_graph.py` missing `--output`, nonexistent slash commands like `/list-operators`, and hard-coded Theresa presets in generic prompts (moved to [`docs/presets/theresa.md`](docs/presets/theresa.md), read only when the target is Theresa).
- **Stratified voice evidence (`agent_brief.py`)**: samples real lines per interlocutor / speech act / situation, excluding `archive` narration, tiny/huge fragments, and low-confidence `semantic` tags. Sampling is deterministic and idempotent (internal sequence numbers prevent lines without IDs from collapsing into one; each line appears at most twice across buckets).
- **Mountable, in-character `SKILL.md` (`skill_writer.py`)**: generated skill folders contain a valid `SKILL.md` (`name` / `description` frontmatter only, "You are X" onboarding, load order, scoped priority rules, Layer 0/5 core-rule digest extracted from `persona.md`, and anti-breaking-character guardrails). Content outside `<!-- BEGIN/END SKILL BODY -->` is preserved; marker-free custom `SKILL.md` files are left untouched. Refreshed at the end of `run_full()` even when `--resume` skips `write`.
- **Fault-tolerant `parse_persona`**: heading-tree parser handles `## Layer N` / `### Layer N` / Chinese heading aliases, stops at sibling appendices, falls back to prose paragraphs for Layer 1, splits frequent words on multiple delimiters, and ignores unreplaced `{placeholders}`. Scoring weights and `overall_score` math are unchanged.
- **Clear state machine & exit codes**: non-strict `full` runs missing AI prose now exit **0** (`awaiting_draft` handoff state, `meta.json` gets `delivery_status: "pending_ai_draft"`); `--strict` still exits **1** when prose is missing or quality gates fail. Once prose is present and `--resume` passes, `delivery_status` becomes `"ready"`. Explicit `--allow-incomplete` records `"skeleton_only"`. Custom slugs are auto-reused on `--resume` when `--slug` is omitted for the same Chinese character name.

---

## Quick Start

### 1. Installation

Requires **Python 3.10+** (3.10, 3.11, 3.12, and 3.13 are tested).

```bash
git clone https://github.com/riceshowerX/arknights-operator-skill.git
cd arknights-operator-skill
python3 -m venv .venv && source .venv/bin/activate
pip install -e .
```

Or install directly from GitHub: `pip install "git+https://github.com/riceshowerX/arknights-operator-skill.git"`, or download `arknights_operator_skill-3.9.1-py3-none-any.whl` from the [Releases](https://github.com/riceshowerX/arknights-operator-skill/releases) page.
Installing exposes the CLI command **`arknights-distill`** (identical to `python3 tools/pipeline.py`).

### 2. 30-Second Offline Demo (no network, no repo writes)

The repo ships pre-built samples for **W** and **Theresa (特蕾西娅)** under `operators/`:

```bash
# Test W's persona against her annotated lines -> measured overall_score = 84.9 (Grade B)
python3 tools/persona_validator.py \
  --persona operators/w/persona.md \
  --context-json operators/w/context.json

# Format W's quantitative fingerprint and relationships as an injectable prompt context
python3 tools/data_injector.py --slug w --section fingerprint --section relationships

# Compile W's evidence brief to stdout without writing into the repo
python3 tools/agent_brief.py --slug w --stdout --no-write | head -n 40

# Dry-run a pipeline plan with offline enforcement enabled
ARKNIGHTS_OFFLINE=1 python3 tools/pipeline.py --name W --slug w --skip-fetch --dry-run
```

### 3. Distill a New Operator

```bash
# Fetch + annotate + analyze + write skeleton files
arknights-distill --name 阿米娅 \
  --chapter "7-10 暗淡者之火/BEG" \
  --chapter "M8-8 苏醒，浮出梦乡/BEG"
# Or auto-discover event pages by prefix/activity name: --discover "DM" or --discover "生于黑夜"
```

- After Step 1 finishes, script-generated files plus `agent_brief.md` and an initial `SKILL.md` exist, while `knowledge.md` and `persona.md` are still missing. **In non-strict mode this is a normal AI handoff (`awaiting_draft`) and exits `0`** (`meta.json` records `delivery_status: "pending_ai_draft"`; `--strict` still exits `1`). Add `--json` to print a machine-readable JSON summary on the last line of stdout.
- Have your AI Agent read `operators/<slug>/agent_brief.md` and write `knowledge.md` and `persona.md` following `tools/_prompts/knowledge_builder.md` and `tools/_prompts/persona_builder.md` (no manual copy-pasting of context blocks needed).
- Resume strict validation and packaging (re-runs `validate`; refreshes `SKILL.md` digest from `persona.md`):

  ```bash
  arknights-distill --name 阿米娅 --resume --strict --json
  ```

  If validation fails, re-run `python3 tools/agent_brief.py --slug <slug>` to rebuild `agent_brief.md`: Section 2 ("本轮优先修订清单") automatically lists weak layers, failing examples, and lore conflicts for targeted revision.

For skeleton-only output, pass `--allow-incomplete` (`delivery_status: "skeleton_only"`, exit `0`).

### 4. Use as an Agent Skill

Load this repository as a Skill directory in an Agent Skills-compatible client (its root `SKILL.md` is `create-operator`):

Use natural language — the root `SKILL.md` SOP handles orchestration without fake slash commands:

- **Create**: "帮我创建一个明日方舟角色skill：阿米娅" / "我想蒸馏一个角色"
- **Update / correct**: "我有新资料" or "她不会这样" (writes into `persona.md`'s `Correction` layer)
- **Progress / list**: "查看阿米娅进度" / "列出已生成的角色" (backed by real CLI commands `python3 tools/pipeline.py --output-dir operators/<slug> --status` and `python3 tools/skill_writer.py --action list`)

**Mounting a generated operator as a standalone Skill**: each generated `operators/<slug>/` directory is itself a valid Agent Skill directory (standard frontmatter, in-character `SKILL.md`, scoped priorities, and Layer 0/5 digest). Mount that directory in your client, or integrate `agent_brief.md` / `data_injector.py` sections into your own LLM application.

---

## CLI Reference

### `arknights-distill` (`tools/pipeline.py`)

| Flag | Values / Default | Description |
|---|---|---|
| `--name` | required unless `--status` | Operator name (e.g. `特蕾西娅`) |
| `--slug` | derived from name | Validated directory slug; auto-reused from existing artifacts when omitted on resume for the same character |
| `--step` | `fetch` / `annotate` / `analyze` / `validate` / `write` / `full` | Run a single stage or the full pipeline (`full` default) |
| `--output-dir` | `operators/<slug>` | Custom output directory |
| `--skip-fetch` | flag | Skip fetching and scope `ARKNIGHTS_OFFLINE=1` to the run (restored on exit) |
| `--mode` | `subprocess` (default) / `function` | Process isolation vs in-process execution for debugging |
| `--resume` | flag | Skip steps whose contract artifacts already exist and are non-empty |
| `--dry-run` | flag | Print planned execution only |
| `--interactive` | flag | Manually review `low`/`unknown` or corpus-scoped phase assignments line by line |
| `--semantic` | flag | Enable TF-IDF speech-act fallback (excluded from profile statistics) |
| `--strict` | flag | Fail (exit 1) on lore/persona validation failures, missing AI prose in `full` mode, or degraded fetch/analysis steps |
| `--status` | flag (read-only) | Print status JSON without writing files (`--name`, `--slug`, or `--output-dir` accepted; exit 1 if directory missing) |
| `--json` | flag | Append a single-line JSON report as the last line of stdout (`status`, `overall_status`, `next_action`, `exit_code`) |
| `--allow-incomplete` | flag | Allow skeleton-only completion without `knowledge.md` / `persona.md` |
| `--discover` | prefix or event name | Auto-discover story pages (natural sort, pagination cap) |
| `--chapter` | story page title (repeatable) | Explicitly specify story pages to fetch |

### Standalone Tools (`tools/*.py`)

| Script | Role |
|---|---|
| `game_data_parser.py` | Parse operator voice lines and profile from PRTS (`--source prts --name`) or local files (`--source local --file`) |
| `story_extractor.py` | Fetch and clean story dialogues (`--character`, repeatable `--chapter` or `--discover`, jump-page dedup) |
| `context_annotator.py` | Build schema-validated `context.json` (`--operator-json`, repeatable `--story-json`, `--output`, `--interactive`) |
| `phase_inferrer.py` | Phase inference for `--text`, `--chapter`, `--operator`, or `--context-json` |
| `dialogue_fingerprint.py` | 8-dimension fingerprint (`--input --format` or `--context-json`, `--output`) |
| `speech_act_analyzer.py` | 9-category speech-act profile (`--context-json`, `--output-profile`, `--semantic`) |
| `relationship_graph.py` | Entity & relation graph (`--context-json` or `--input`, `--operator-db`, `--output`) |
| `temporal_slicer.py` | Temporal slice metrics and rules (`--context-json`, `--output`) |
| `agent_brief.py` | Compile the evidence brief (`--slug`, `--base-dir`, `--output-dir`, `--max-per-group`, `--stdout`, `--no-write`) |
| `data_injector.py` | Format profile JSON into prompt context (`--slug`, `--section`, `--base-dir`, `--output`) |
| `persona_validator.py` | Persona consistency scoring (`--persona`, `--context-json` or `--dialogues --format`, `--strict`, `--output`) |
| `canon_checker.py` | Multi-source lore cross-check (`--sources`, `--misconceptions`, `--strict`, `--output`) |
| `semantic_matcher.py` | Dependency-free TF-IDF search / cluster / deduplication prototype (`--corpus`, `--query`, `--mode`) |
| `skill_writer.py` | Create/incrementally refresh/list/delete skill folders (`--action create\|list\|delete`, `--slug`, `--force`, `--base-dir`) |
| `version_manager.py` | Snapshot backup / rollback / list (`--action`, `--slug`, `--version`, `--backup`) |

### Environment Variables

| Variable | Purpose |
|---|---|
| `ARKNIGHTS_OFFLINE=1` | Prevent HTTP requests in network client entry points |
| `ARKNIGHTS_OPERATORS_DIR` | Override default `operators/` output root |
| `ARKNIGHTS_DATA_DIR` | Override bundled `tools/_data/` asset directory |
| `ARKNIGHTS_PROMPTS_DIR` | Override bundled `tools/_prompts/` template directory |
| `ARKNIGHTS_META_RESET=1` | Overwrite `meta.json` instead of field-level merge (default is merge) |

---

## Artifacts & Exit Codes

Canonical sources: `tools/artifacts.py` and [`docs/ARTIFACTS.md`](docs/ARTIFACTS.md).

| File | Producer | Step | Purpose |
|---|---|---|---|
| `operator_data.json` | `game_data_parser` | fetch | Profile, voice lines, and archives from PRTS |
| `story_data.json` | `story_extractor` | fetch | Structured story dialogues (`story.json` kept as read-only legacy alias) |
| `context.json` | `context_annotator` (+ analysis writebacks) | annotate | Context-annotated lines (`phase` / `phase_source` / `phase_confidence`) |
| `fingerprint.json` | `dialogue_fingerprint` | analyze | 8-dimension linguistic fingerprint |
| `speech_act_profile.json` | `speech_act_analyzer` | analyze | Speech-act distribution and behavior chains |
| `relationship_graph.json` | `relationship_graph` | analyze | Self-contained relationship report (includes `annotated_relations` and `global_graph`) |
| `temporal_slices.json` | `temporal_slicer` | analyze | Temporal slices, significance, and evolution rules |
| `validation.json` | **`canon_checker`** | validate | Lore cross-check report |
| `persona_validation.json` | **`persona_validator`** | validate | Persona consistency report |
| `meta.json` | `skill_writer` / `version_manager` / `pipeline` | write | Merged metadata (`delivery_status`: `pending_ai_draft` / `skeleton_only` / `ready`) |
| `SKILL.md` | `skill_writer` (refreshed at `run_full` end) | write + finalize | Mountable in-character skill entry; preserves user notes outside markers |
| `agent_brief.md` | `agent_brief` (generated by pipeline) | derived (not in `STEP_ARTIFACTS`) | Evidence brief for the AI Agent: contracts, fact card, revision list, constraints, stratified voice lines |
| `knowledge.md` | **AI Agent** | compose | Factual knowledge base (human/model-authored, not generated by Python) |
| `persona.md` | **AI Agent** | compose | Layered persona: Layer 0 core + Layer 1–5 + `Correction` layer |
| `versions/` | `version_manager` | write | Archived snapshots (git-ignored by default) |

**`--resume` rules**: `fetch` requires `operator_data.json`; `annotate` requires valid `context.json`; `analyze` requires all 4 profile JSON files to be non-empty dicts; `validate` **never** skips; `write` requires non-empty `meta.json`, `SKILL.md`, `knowledge.md`, and `persona.md`.

| Exit Code | Meaning |
|---|---|
| `0` | Success; **or non-strict `full` entering normal `awaiting_draft` handoff**; or `--allow-incomplete` skeleton delivery; or `--status` on an existing directory |
| `1` | Runtime failure, empty input (nothing overwritten), `--strict` failure (including missing prose or low score/conflicts), or `--status` on a missing directory |
| `2` | Usage / precondition error (missing `--name` without `--status`, missing input file, invalid slug/version, `--max-per-group <= 0`, asset self-check failure, `confirm_required`) |

**`overall_status` values**: `in_progress` (quantitative artifacts incomplete), `awaiting_draft` (missing `knowledge.md`/`persona.md`), `skeleton_only` (explicit `--allow-incomplete`), `needs_revision` (prose present but score <60 or lore conflicts), `ready` (prose present and baseline checks pass). `next_action.action` is one of `run_pipeline`, `compose_draft`, `revise_and_revalidate`, `done`.

---

## Quality & Testing

Measured on `v3.9.1` (2026-12-23):

| Check | Result |
|---|---|
| Test suite (stdlib-only, without `pypinyin`/`PyYAML`/`jsonschema`) | **810 passed, 2 subtests passed** |
| Test suite (with `pypinyin`/`PyYAML`/`jsonschema` installed) | **810 passed, 2 subtests passed** (identical results) |
| Branch coverage (`pytest --cov=tools --cov-branch`) | **74.73%** (statements 6730/8628 = 78.00%, branches 2839/4176 = 67.98%; CI gate `--cov-fail-under=66`); `agent_brief.py` alone at **89.67%** |
| `ruff check` / `ruff format --check` | 0 errors, 52 files formatted |
| `mypy tools/` (with `check_untyped_defs = true`) | 0 issues across 24 source files |
| `context.schema.json` (Draft 2020-12) | 0 errors on both bundled `context.json` files |
| Official `quick_validate.py` | `Skill is valid!` (root, `operators/w`, `operators/te-lei-xi-ya`) |
| Packaging (`build`, `twine check`, asset checks, wheel install) | All 7 JSON data files and 7 prompt templates present in wheel/sdist |

GitHub Actions (`.github/workflows/ci.yml`) runs on every push to `main` and pull request:

- **`test`**: Ubuntu (Python 3.10, 3.11, 3.12, 3.13) and Windows (Python 3.12) with coverage gate.
- **`lint`**: `ruff check`, `ruff format --check`, and `mypy tools/`.
- **`package`**: wheel/sdist build, `twine check`, asset presence assertions, and clean wheel installation check.

Run the same checks locally:

```bash
pip install -e ".[dev]"
ruff check tools/ tests/ .github/scripts
ruff format --check tools/ tests/ .github/scripts
mypy tools/
pytest --cov=tools --cov-branch --cov-fail-under=66
```

Tagging `v*.*.*` (matching `pyproject.toml` version) triggers `.github/workflows/release.yml`, which builds and attaches `.whl` and `.tar.gz` artifacts to a GitHub Release.

---

## Fidelity & Limitations

See [`docs/FIDELITY.md`](docs/FIDELITY.md) for measured benchmarks. Overall fidelity is roughly **70–80%** depending on the dimension: factual accuracy (~90%) and surface linguistic style (~75–85%) benefit strongly from source data and quantitative constraints, while emotional depth (~50–60%) and decision-making (~40–50%) remain probabilistic tendencies rather than the character's true reasoning.

Boundaries to keep in mind:

- **Prose quality depends on the model and review loop**: use the `Correction` layer in `persona.md` for feedback-driven corrections ("she would never say that").
- **Low-data operators stay conservative**: with very few voiced/story lines, some persona layers are not testable and temporal slices are flagged as low-sample rather than guessed.
- **Semantic matching is a stdlib TF-IDF baseline**, not a neural embedding model.
- **PRTS structure changes** may require scraper/parser updates.

---

## License & Copyright

- **Source code**: Released under the [MIT License](LICENSE).
- **Unofficial fan project**: Not affiliated with, endorsed by, or sponsored by Hypergryph (上海鹰角网络科技有限公司).
- **Game IP & text rights**: *Arknights*, its characters, settings, story text, and voice lines are copyrighted by **Hypergryph**. Data retrieved from **PRTS Wiki** is subject to that site's terms and contributors' licenses. Please respect rate limits when scraping, reuse cached/local data (`--skip-fetch`, `ARKNIGHTS_OFFLINE=1`) where possible, and ensure your use complies with applicable laws and platform terms.
