# vwa-mcp

<!-- mcp-name: io.github.Transilent/vwa-mcp -->

Run a local stdio MCP server on Windows, macOS or Linux with Python 3.11+ and uv.

```sh
uvx vwa-mcp --jobs-dir /path/to/jobs --exchange-root /path/to/exchange
```

Use `uvx` as the MCP client command and the remaining words as separate arguments.
The jobs directory contains one folder per song with `project.vwa.json` or
`request.json`. It defaults to `~/Documents/VWA/jobs`. Set `VWA_JOBS_DIR` to
override it. The optional exchange directory must already exist.

The wheel runs in `lightweight_score` mode. Use `get_diagnostics` to check availability,
then `song_ops` to inspect authoritative phrases (`inspect_phrases`, including spaced
pinyin + Hanzi reference attachment without mutating note pinyin), compile multi-style
phrase arrangements (`arrange_phrase_styles`), preview edits, edit notes or curves, and undo.
Edits write safely in the song directory with optimistic concurrency (`if_revision`) and
checkpoints. Close the desktop editor first and keep backups.

Audio processing, AI preparation, style-card distillation from reference vocals
(`distill_style_card`), reference-to-score injection (`inject_reference_to_score`),
Render QA acoustic diff (`diff_rendered_vocal`), chorus work, and delivery require the
[Windows desktop](https://github.com/Transilent/Better-Vocaloid-Workflow-Assistant/releases/latest)
server (`desktop_full`). Conversion needs the LibreSVIP export runtime.
Set `VWA_DESKTOP_ROOT` for read-only discovery of a custom installation.
Switch to its bundled MCP command in Settings to use desktop features.
Missing components return `RUNTIME_REQUIRED`. The server never downloads them automatically.

## Song workflow

Start with `inspect_song` and `inspect_tuning`. Use `compare_lyrics` with `reference_text`.
Save a `checkpoint` before editing. Pass an `operations` array to `preview_edits`, then
`edit_notes`, `edit_curves` or `batch`. Include the inspected `source_sha256`.
Use `undo_last` or find a `checkpoint_id` with `list_checkpoints` for `restore_checkpoint`.
Desktop actions also include `apply_tuning`, `inspect_mixdown`, `update_mixdown_and_render`,
`diff_mixdown` and `preview_contact_sheet`.

## White-box song arguments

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


### Harmony tracks

Use `song_ops` with action `generate_harmony_track` and arguments such as
`{"source":"lead.svp","mode":"upper_3rd","key":"C major","scope":"phrases","phrase_indices":[0],"dry_run":true}`.
Indices match `inspect_phrases`. Omit the scope for the whole track and the key for automatic detection.
Set `dry_run` to false and supply `if_revision` and a unique `command_id` to activate a new project copy.
Use `undo_last` to restore the prior song state.
