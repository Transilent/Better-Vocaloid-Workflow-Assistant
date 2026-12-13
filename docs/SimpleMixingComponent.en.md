# Simple Mixing

Open **Mixdown** in the sidebar and import vocal stems rendered by your singing editor together with an accompaniment track. Balance up to 16 tracks with per-track level, pan, mute/solo, vocal timing alignment, and dedicated reverb sends. A 4-band EQ, de-esser, gate, compressor, and reverb act on the shared vocal bus, followed by true-peak limiting on the master output. Presets serve as listening starting points; **Lock track settings** preserves per-track pan and reverb sends while still updating vocal-bus processing and overall reverb amount.

Starting with VWA 4.0.0, Simple Mixing is powered by VWA's built-in MIT-licensed C++17 native 5-slot DSP core (`vwa_mixdown_core.dll`)—**ready out of the box with zero external Pedalboard or third-party limiter installation**. If the native DLL cannot be loaded in an unusual environment, `auto` mode automatically falls back to the pure SciPy/NumPy scientific path.

Once tracks are loaded, VWA runs a continuous native audition session (miniaudio / WASAPI with device selection and hot-plug recovery). Parameter edits and loudness-matched A/B comparisons update live inside the same session without spawning temporary segment files. The before side retains track balance, timing alignment, and stereo width while bypassing vocal-bus EQ, de-essing, compression, and reverb. Page switches, focus loss, and minimization preserve the active session, and real-time meters, pre/post EQ spectra, and gain-reduction readouts reflect actual DSP output.

Click the timeline to jump to any position; dragging updates the cursor immediately and commits one seek on release. Press Esc or switch windows to cancel an uncommitted drag.

Simple Mixing works standalone or attached to an existing task—once exported and confirmed, the Mixdown is registered for Video Assembly in the Delivery workspace. Source stems are never overwritten.
