---
name: vwa-tuning
description: Use VWA (Vocaloid Workflow Assistant) local MCP server for cross-platform score editing and the Windows desktop to separate vocals, transcribe singing-voice projects, convert across 16+ formats (SVP, USTX, VPR, VPRX, VSQX, ACEP, UFData, TLPX, UST, SVIP, MIDI, LRC/SRT), inspect and apply tuning/expression curves, repair vocal stems, mix down tracks, and preview PV delivery with checkpoints and undo. Trigger when the user asks to tune, convert, transcribe, separate, lyric-check, repair, or mix Synthesizer V, VOCALOID, OpenUtau, ACE Studio, or TuneLab projects.
---

# VWA Singing-Voice & Vocal Workflow Skill

This skill guides an AI agent to safely check, connect, and operate **VWA (Vocaloid Workflow Assistant)** via its local stdio MCP server (`src/vwa/mcp/server.py`).

## Scope & Honest Boundaries

- **Cross-platform scores** (`lightweight_score`) — with permission, run `uvx vwa-mcp --jobs-dir /path/to/jobs --exchange-root /path/to/exchange` on Windows, macOS or Linux with Python 3.11+. Cached setup target is 3s. Initial package downloads can take longer. Use `song_ops` to inspect, preview, edit and undo.
- **Desktop** (`desktop_full`): Windows 10 / 11 x64 (uses VWA's bundled portable Python and native audio/DSP runtimes).
- **What VWA handles**:
  - Vocal separation (lead / backing / instrumental, 4 harmony-repair policies), BPM & note transcription, reference pitch/expression extraction, multilingual lyric ASR/alignment (`zh`, `yue`, `ja`, `en`).
  - Lossless/compatibility-aware conversion across 16+ singing-voice formats (`SVP` SV1/SV2, `USTX`, `VPR`, `VPRX`, `VSQX`, `ACEP`, `UFData`, `TLPX`/`TLP`, `UST`, `SVIP`, `CCS`, `DS`, `DSPX`, `MusicXML`, `MIDI`, `LRC`/`SRT`).
  - Song-level tuning inspection, reference/style tuning with capability negotiation, lyric comparison, multitrack mixdown rendering & loudness/spectrum diffing, PV contact-sheet inspection, and real-vocal pitch/comping repair (`.vwachorus`).
- **What VWA does NOT do**:
  - VWA does not bundle commercial voicebanks or render commercial singing synthesis. Final vocal rendering still happens in the user's editor (Synthesizer V, VOCALOID, OpenUtau, TuneLab, ACE Studio, etc.).
  - Never overwrite original user audio or project files in place; VWA exports write new files by default.

## Step 1: Check Whether VWA MCP Is Already Connected

1. Check if VWA MCP tools (`list_projects`, `song_ops`, `convert_score_project`, `chorus_ops`, `get_diagnostics`) are already available in your tool list.
2. If connected, call `get_diagnostics` or `list_projects` first to confirm VWA version and available song jobs, then jump to **Step 3**.

## Step 2: Detect, Install, or Connect VWA (Ask Before Changing User Machine)

For score work, use the uvx command above. Check `get_diagnostics` for available tools and song actions. On `RUNTIME_REQUIRED`, explain the missing component and request permission before any installation.

For desktop work, connect the local Windows server:

1. **Check for an existing local VWA installation** (read-only):
   - Common locations: `%LOCALAPPDATA%\VWA`, `C:\VWA`, `D:\VWA`, or a user-specified folder containing `src/vwa/mcp/server.py` and `dependencies/vocal2midi/python/python.exe` (or `runtime/python/python.exe`).
2. **If VWA is not installed yet**:
   - **Ask the user for confirmation before downloading or installing.**
   - Direct the user to the official GitHub Release:
     `https://github.com/Transilent/Better-Vocaloid-Workflow-Assistant/releases/latest`
   - Recommend **`VWA-Setup-<version>-x64.exe`** (Core ~512 MB for lightweight install + on-demand models, or Full ~4.67 GB with common models bundled; SHA-256 verified) or portable **`VWA-Windows-x64-Core.zip`**.
   - Never treat `VWA-Program-Update.zip` or GitHub's auto-generated Source code archive as a full installation.
3. **Generate and verify the MCP config** from the VWA installation directory:
   ```powershell
   # 1. Verify bundled Python + MCP server handshake (read-only)
   powershell -NoProfile -ExecutionPolicy Bypass -File .\tools\Setup-AgentMCP.ps1 -AutoDetect -Check

   # 2. Print config or registration command for the user's Agent client
   #    Supported -Client values: generic | claude-code | codex | claude-desktop | cursor | antigravity
   powershell -NoProfile -ExecutionPolicy Bypass -File .\tools\Setup-AgentMCP.ps1 -AutoDetect -Client codex -ExchangeRoot .\exchange
   ```
   - Only pass `-Write` to modify a client's config file **after explicit user approval**.
   - Provide `-ExchangeRoot <dir>` when the user wants VWA MCP to read/write standalone files outside `jobs/`.

## Step 3: Safe Song-Level Workflow (`song_ops` & `convert_score_project`)

Before any mutating `song_ops` or `chorus_ops` call, remind the user to **save and close the project in the VWA desktop app** to avoid concurrent writes.

### A. Format Conversion (Standalone or Project)
- Call `convert_score_project` with `source`, `target_format` (e.g. `svp`, `ustx`, `vsqx`, `vpr`, `vprx`, `acep`, `tlpx`, `mid`), and optional `output_dir`.
- Outputs always use new filenames inside the project or `--exchange-root`.

### White-box song arguments

Use `inspect_tuning` with `compact=true` and `curve_summary_only=true` for paged notes
and per-channel density without anchor payloads. Read `bpm`, `ticks_per_second` (initial tempo),
`track_name`, `editable_fields` and track `placement_ids` once. For a first pass, call
`audit_score` with optional `source`, `track_index` and `reference_text`. Review its estimated
key, sparse secondary tracks, note anomalies and `curve_density`. Treat these as suggestions.
Pass selected `ready_operations` as `operations` to `preview_edits` before `edit_notes` on the same source.

Read `describe_capabilities.op_schemas` for note and curve operations. Use absolute `onset_s`
and elapsed `duration_s` in an update patch or add note, or supply `timebase="seconds"`
with `onset` and `duration`. Unknown fields and conflicting units fail validation.
On desktop, give `run_preparation` exactly one of `source`, `project` or `imported_stems`
(exchange paths for lead or vocals plus optional backing and instrumental). Check `stages`
and `artifact_changed` on resume. With `VWA_JOBS_DIR`, saved style cards use its `_style_library`.
Use the bundled Python from `VWA_DESKTOP_ROOT` and inspect `get_diagnostics` for effective
roots, `world_ready`, `export_runtime_ready` and `writable_check`.

Call `song_ops` with `project`, `action` and an `args` object. Discover the 28 actions with
`describe_capabilities` and check `available_song_actions` and `desktop_required_song_actions`.
Relative paths start at the song directory. Absolute inputs must stay in that directory or the
exchange root. Use a fresh song-local `output` with the source extension.

| Action | Keys in `args` |
| --- | --- |
| `audit_tone_alignment` | `source`, `track_index`, `language` (`auto`/`zh`/`yue`), `reference_text`, `include_rescued`, `min_severity` (`medium`/`high`/`info`) |
| `rescue_tone_pitch` | `source`, `output`, `track_index`, `language`, `reference_text`, `note_ids` (from audit) or `min_severity` (default `high`), `intensity` (`light`/`standard`/`strong`), `dry_run`, `if_revision`, `command_id`, `actor`, `note` |
| `inspect_phrases` | `source`, `track_index`, `voice`, `attach_reference_lyrics` (text, not a filename) |
| `generate_harmony_track` | `source`, `output`, `track_index`, `mode`, `key`, `scope`, `phrase_indices`, `min_pitch`, `max_pitch`, `min_note_ms`, `pitch_damp`, `loudness_db`, `soften_backing`, `onset_shift_ms`, `release_trim_ms`, `dry_run` |
| `arrange_phrase_styles` | `source`, `output`, `track_index`, `default_style`, `assignments`, `expression_density` |
| `inject_reference_to_score` | `source`, `output`, `audio_path` or `voice_sources` (voice to path), `strength`, `expression_options`, `expression_density` |
| `distill_style_card` | Required `name`, optional `source`, `reference_audio`, `track_index`, `phrase_indices`, `spans` (seconds), `tags`, `output_json`, `save_to_library` |
| `diff_rendered_vocal` | Required `rendered_audio`, optional `reference_audio`, `source`, `track_index`, `global_offset_s`, `transpose_semitones`, `save_report` |
| `finalize_host_project` | Optional `source`, `target_host`, `voicebank_name`, `backing_audio`, `package_dir`, `output`, `strip_silent_audio`, `strip_empty_vocal_tracks`, `max_pts_per_note`, `dry_run`, plus `actor`, `if_revision`, `command_id`, `note` |

`generate_harmony_track`, `arrange_phrase_styles`, `inject_reference_to_score` and `finalize_host_project` accept `actor`, `if_revision`, `command_id` and `note` for mutations.
Reuse the same ID and arguments for retries. On `revision_conflict`, read `get_journal` again.
For dual display, supply matching Hanzi for a score with pinyin notes. Unmatched text can fall back to score lyrics.
Use zero-based `phrase_indices` or `phrase_index` in each assignment. Set `source` (alias `mode`) to
`style`, `reference` or `blend`. A `card` can be a built-in ID, a saved `card_id` or a scoped file.
Optional controls are `strength`, `pitch`, `pitch_amount`, `dynamics`, `adherence` and `transition_ms`.
Density accepts `editable` (default), `dense` or `original`. Check the host mapping in `capability_negotiation`.
`inject_reference_to_score`, `distill_style_card` and `diff_rendered_vocal` require the desktop server (`finalize_host_project` runs in `lightweight_score` for same-host validation/packaging; cross-host conversion requires `LibreSVIP`). Injection rejects confidence below 0.8 before publication.

### B. Song Inspection → Checkpoint → Edit → Verify (`song_ops`)
Follow this deterministic sequence for any song job:

1. **Discover capabilities & baseline**:
   - `list_projects` → get exact `project` job path/name.
   - `song_ops(project, action="inspect_song")` → read current `song_revision`, stems, exported scores, host capability negotiation receipts, and `next_steps`.
2. **Create a safety checkpoint before editing**:
   - `song_ops(project, action="checkpoint", args={"label": "before-agent-edit"})`
3. **Inspect before modifying**:
   - Authoritative phrases & dual Hanzi/pinyin view: `song_ops(project, action="inspect_phrases", args={"track_index": 0})` (optionally pass `attach_reference_lyrics` to attach punctuated Hanzi references & re-segment without mutating note pinyin!).
   - Tuning/notes/curves: `song_ops(project, action="inspect_tuning", args={"track_index": 0, "start_s": 0, "end_s": 60, "limit": 50, "include_curves": true})`
   - Compare lyrics with `song_ops(project, action="compare_lyrics", args={"reference_text": "..."})`.
   - Mixdown: `song_ops(project, action="inspect_mixdown")`
4. **Apply white-box edits with optimistic concurrency & idempotency**:
   - Pass `if_revision` (from `inspect_song`) and a unique `command_id` (reuse the same `command_id` on retry for safe idempotent replay).
   - Send the same `operations` array to `preview_edits`, then `edit_notes`, `edit_curves` or `batch`. Pass `source_sha256` from `inspect_tuning`. Use `list_checkpoints` to find a `checkpoint_id` for `restore_checkpoint`.
   - Multi-style phrase arrangement (works in both `lightweight_score` and `desktop_full`): `song_ops(project, action="arrange_phrase_styles", args={"default_style": "gentle", "assignments": [{"phrase_indices": [1, 2], "source": "style", "card": "bold", "strength": 0.7}], "expression_density": "editable", "if_revision": <rev>, "command_id": "<unique-id>"})`
   - Inject reference vocal into an existing clean score (100% note/lyric preservation, `desktop_full`): `song_ops(project, action="inject_reference_to_score", args={"source": "...", "audio_path": "...", "expression_density": "editable", "if_revision": <rev>, "command_id": "<unique-id>"})`
   - Batch-distill reusable white-box Style Card JSON (`desktop_full`): `song_ops(project, action="distill_style_card", args={"name": "Chorus Style", "phrase_indices": [1, 2]})`
   - Legacy track-level tuning: `song_ops(project, action="apply_tuning", args={"mode": "reference", "strength": 0.5, "if_revision": <rev>, "command_id": "<unique-id>"})`
   - Use `capability_negotiation` for host mappings. For arrangements, inspect the exported curves with `inspect_tuning` to confirm actual writes.
   - Mixdown update: `song_ops(project, action="update_mixdown_and_render", args={"track_updates": {...}, "if_revision": <rev>, "command_id": "<unique-id>"})`
5. **Verify objectively (Render QA loop) & support instant rollback**:
   - After the user renders a dry vocal WAV in SynthV / ACE / OpenUtau / TuneLab, run Render QA (`desktop_full`): `song_ops(project, action="diff_rendered_vocal", args={"rendered_audio": "..."})` to get phrase/note-level pitch/timing/loudness/breathiness diffs and host-specific actionable fixes.
   - Compare audio before/after mixdown with `song_ops(project, action="diff_mixdown", args={"before_path": "...", "after_path": "..."})`.
   - Inspect rendered PV frames with `song_ops(project, action="preview_contact_sheet", args={"video_path": "...", "output_path": "..."})`.
   - If the user wants to revert: `song_ops(project, action="undo_last", args={"if_revision": <rev>, "command_id": "<unique-id>"})` or `restore_checkpoint`.
   - Never claim human listening approval from metrics alone—present objective diffs/receipts and let the user audition the result.

### C. Real-Vocal Repair (`chorus_ops`)
1. Always call `chorus_ops(source, action="describe_capabilities")` and `chorus_ops(source, action="status")` first.
2. Create a baseline `checkpoint` before applying `select_take`, `repair_region`, `nudge_pitch`, or `batch`.
3. Use `render_ab_matrix` (non-committing) with `match_lufs` so the user can audition candidates before committing edits.

## Reference Links

- Repository overview for LLMs: `llms.txt`
- Full MCP action & argument reference (ZH): `docs/AgentMCP.zh-CN.md`
- MCP config example: `packaging/agent-mcp.example.json`

### Tone rescue

Preview note IDs from `audit_tone_alignment` with `dry_run=true`. Keep the same
track and language. A live edit creates a checkpointed native copy. Check
`after_rescued_count` and audition the result. Use `undo_last` to roll back.

Design decision (Build) — The approved scout found that 0243 and JyutFit score
tone fit and ToneCraft generates lyrics. Fixed lyrics and melody need a separate,
replaceable contour planner. Keep native encoding in ScoreEditEngine.
