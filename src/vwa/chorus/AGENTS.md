# Chorus Subsystem Rules (`src/vwa/chorus/`)

1. **Signalsmith Stretch 8 kHz invariant**: Keep `tonalityLimit = 8000 Hz` and `formants = 1` in `chorus_pitch_dsp.py`. Removing or lowering `tonalityLimit` elevates 65/100 Hz low-band rumble by 2x–4x.
2. **Unified continuous pitch path**: Auto, manual, split, and hand-drawn pitch edits MUST compile through `compile_pitch_spans()` and `render_continuous_pitch()`. Never branch DSP engine or smoothing window by `edit.manual` or `edit.points`.
3. **Bit-exact split & neighbor isolation**: Splitting a note without changing its pitch curve MUST preserve PCM bit-for-bit; editing one voiced span MUST NOT perturb non-continuous neighbors.
4. **Valid recording roles**: `ROLES = ('vocal', 'guide', 'backing', 'take')` in `chorus_project.py`. Never pass `'lead'` or undocumented roles to `Recording.read()` / `importAudio()`.
5. **Cross-stage score lookup**: `QuickSongWorkspace._song_files()` classifies `.svp/.ustx/.vpr/.vsqx/.acep` under `stage == 'tuning'`. Any prepared-song score lookup MUST scan both `'preparation'` and `'tuning'` stages.
6. **Qt-free domain & test cache isolation**: Never import `PySide6` here. Keep cross-session CAS cache disabled under `BVWA_TESTING=1` unless `VWA_CAS_CACHE_DIR` is explicitly set.
