# Download sources

[简体中文](DownloadSources.zh-CN.md)

Select the item to install in **Models & components**, then choose **Download source**. Each component remembers its own selection. **Settings & support → Downloads and storage** controls the app update source separately. The download connection limit is shared.

| Component | Available sources |
| --- | --- |
| FFmpeg, LibreSVIP, kashi-g2p, TiFA | If the installed file pins match the published Core package, restore missing or damaged files from the ModelScope Core mirror. The complete verified archive is cached and reused; only the requested files are restored. |
| Karaoke 2 and UVR Inst HQ 3 | Verified ModelScope ONNX weights. Requires the pinned VWA configuration to be present; if it is also missing, use a matching package that includes the component. |
| RomajiASR, GAME, RMVPE | Not in the published Core mirror. The app only offers the individual download action when every needed file has a verified source. Otherwise use a matching package containing the component. |
| BS-RoFormer (CPU / CUDA) | Verified ModelScope weights; GitHub for config; PyPI mirrors and SJTU for their respective dependencies. |
| BS-RoFormer ONNX / WebGPU | Pinned GitHub weights/config and PyPI wheel. No verified ModelScope copy yet. |
| Chinese / English lyric recognition (Qwen3-ASR DML) | Hugging Face and HF-Mirror today; both may end at the same HF CDN. A ModelScope option needs all three exact pinned DML assets. The official Qwen formats on ModelScope are not a substitute. |
| Reference vocal timbre (WORLD) and Pedalboard | PyPI and package mirrors; ModelScope is not treated as a PyPI index. |

**Automatic** tries official addresses first and falls back to matching alternatives. **Official direct** uses only official addresses. A named provider changes the order for the files it serves; other files use their own providers. If Hugging Face is unreachable, select either BS‑RoFormer alternative. Neither option uses Hugging Face. ModelScope serves the weights only; the config comes from the pinned GitHub release asset or its verified backup route. For offline installation, use a pinned package containing the exact model weights; the Core package does not contain Qwen3-ASR.

Every route uses the same file versions, sizes and SHA‑256 values. Downloads can be cancelled and resumed. When the transfer is complete, the status switches to extraction or verification until the component is ready. To report a failure, copy the Local Diagnostics summary from the status bar or **Settings & Support → Support & Logs**, and include the component and runtime (CPU or CUDA). The summary records the failed file, route and redirect hosts, error codes and retained bytes. Normal refresh in **Chinese lyric recognition** checks presence and size; run the full check separately from the component card.

App updates still support Automatic, Official direct, Prefer acceleration, GitProxy, GH‑Proxy and ghfast.top. Third-party routes apply only to public files. Sign-in, upload and signed requests retain their original services.

The BS‑RoFormer and Pedalboard installers support `--download-source`. New IDs are `modelscope` and `github-release` for BS‑RoFormer, and `pypi-ustc` for PyPI dependencies. The existing `mirror` command-line mode is still accepted.

### Standalone repair for Core components

Core may bundle commonly used components, but a new Core release must not require the full archive for component repair. Prefer exact individual files, then standalone component ZIPs. Previously released Core archives may remain as a legacy fallback.

Use `tools/build_core_repair_packs.py --core <Core.zip> --out <dir> --component <ID>` (repeat `--component` as needed). Review redistribution terms before publishing the ZIPs under `components/core-repair` in the ModelScope dataset. Rerun with `--verify-public <immutable-commit>` to verify anonymous metadata, exact size and SHA-256, and first/last Range responses. Merge only the verified `PUBLIC-ROUTES.json` entries into the runtime manifest. Before releasing Core, test each repair from the component manager with no Core ZIP or download cache, then verify the restored files and component functionality.
