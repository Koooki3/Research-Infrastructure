# RI v0.5.5 Hardening, Performance, Visual Documentation & Formal Invariants (I1–I9)

Baseline: `c307de982a3bb9ebd43e609c8e7dc68f9e0122d3` (`0.5.5.dev0`, introducing AI-for-Math `VerificationAttestation` I7 and strict UTF-8/BOM guard I8).

## 1. Industry Harness Synthesis & Real-Run Gap Closure

Informed by RI real runs (ConFlow VLA & AI-for-Math Lean 4 / `DegreeSensitivity` release workflow) and Dec 2026 harness-engineering evidence (minimalist agent harnesses such as Microsoft *Freehand*, ETH Zurich `AGENTS.md` ablations, OpenAI/Anthropic deterministic-gate harnesses, and DeepMind `formal-papers` kernel-checked pipelines):

- **Machine context stays ultra-minimal (`50 B AGENTS.md`)** while all mechanical rules live in code/types/linters/tests.
- **Human documentation becomes visual-first** (`README.md` + vector SVGs in `docs/assets/` + native Mermaid flow) with zero duplicated CLI prose and automated dead-link + version-sync linting.
- **AI-for-Math usability closed end-to-end**: added `ri discovery attest` CLI subcommand and exposed `attestations` in least-privilege `agent_api.research_overview`.

## 2. Performance Benchmarks (`c307de9` → Hardened `0.5.5.dev0`)

| Workload | Baseline `c307de9` | Optimized `0.5.5` | Speedup | Mechanism |
|---|---:|---:|---:|---|
| Multi-question `Discovery.records()` (`40 Q × 40 recs`, `200×`) | `773.40 ms` | **`399.23 ms`** | **`1.94×`** | Added `discovery_records_question` SQLite index (plus `campaign_runs_trial_mode_gen`, `agent_inbox_target`) |
| `Ledger.status()` (`120` trials, `20×`) | `111.14 ms` | **`34.48 ms`** | **`3.22×`** | Replaced `2N` per-trial queries with 2 batched queries (`results` + latest `attempts`) |
| Offline `replay_research_package()` (`50×`, 20 attestations) | `273.58 ms` | **`201.80 ms`** | **`1.36×`** | Eliminated double `manifest.json` read/parse via `_verify_package_and_manifest` **while adding full I9 verification** |
| State derivation (`3,400` records, from v0.5.4) | `823.92 ms` | **`60.19 ms`** | **`13.7×`** | Single-pass `_index_verified_oppositions` + `O(N+E)` BFS + shared `prop_states` |
| Mutation gate (`campaign_mutations.py`, `33` mutants) | `~108 s` seq | **`~30 s`** | **`~3.4×`** | 4-worker `ThreadPoolExecutor` over isolated temporary directories |

## 3. Formal Invariants & Counterexamples (`I7-ext`, `I8-ext`, `I9`)

Extending proven/hardened invariants `I1`–`I6` (see `outputs/RI-v0.5.4-hardening-and-invariants.md`):

| ID | Implicit Invariant | Result | Counterexample / Enforcement |
|---|---|---|---|
| **I7 / I7-ext** | 3-axis `(E, M, N)` anti-conflation (`semantic_bridge_complete=False => M <= M2`, `M4 => FORMAL_KERNEL`, `EMPIRICAL_PROTOCOL => M <= M1`), distinct whitelists, and single-line Markdown safety. | **Counterexamples found & fixed** | On `c307de9`, `VerificationAttestation` accepted duplicate `assumptions_whitelist` entries and `\n`/`\r`/`\x00` control chars enabling Markdown heading injection in `report.md`; CLI lacked `attest` and `agent_api.research_overview` omitted `attestations`. Hardened in `ri/contracts.py`, wired in `ri/__main__.py` & `ri/agent_api.py`, locked by `test_i7_*` + mutant `i7-semantic-bridge-cap`. |
| **I8 / I8-ext** | All JSON byte inputs must be strict UTF-8 without BOM or NUL. | **Counterexamples found & fixed** | On `c307de9`, `decode_utf8_strict` did not reject UTF-8 BOM (`b"\xef\xbb\xbf"`), and `from_json(bytes)` called stdlib `json.loads(bytes)` directly (silently decoding UTF-16/32 BOMs across 40+ callers). Enforced globally in `decode_utf8_strict` + `from_json(raw: str | bytes | bytearray)` (`ri/contracts.py`), locked by `test_i8_*` + mutant `i8-utf16-bom-guard`. |
| **I9** | Pure-theory / AI-for-Math packages (`replayed_obs == 0`) must still validate `manifest["bundle"]` ↔ `records.json` & `VerificationAttestation` invariants on unpinned offline replay. | **Counterexample found & fixed** | On `c307de9`, `replay_research_package` returned early at `if replayed_obs == 0:` *before* running the bundle & attestation cross-check, silently accepting deleted/forged M4 attestations & tampered formal identities. Reordered cross-check ahead of `if replayed_obs == 0:` in `ri/report.py`, locked by `test_i9_*` + mutant `i9-no-obs-replay-bundle-gate` (while keeping `f83-empty-replay-guard` KILLED). |

## 4. Executable Gates & Visual Hygiene

- **`33/33` mutants KILLED** (`evaluation/campaign_mutations.py`).
- **Upgraded project-level EI (`evaluation/lint_instructions.py`)**: enforces `AGENTS.md <= 64 B` (`strict_instruction_inventory: true`), `README.md <= 6,144 B`, exact `ri.__version__` sync (`0.5.5.dev0`), and zero broken local Markdown links/images (closing the stale `outputs/RI-v0.5.4-validation.md` dead link permanently).
