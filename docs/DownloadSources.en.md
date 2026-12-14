# Download sources

[简体中文](DownloadSources.zh-CN.md)

Select the item to install in **Models & components**, then choose **Download source**. Each component remembers its own selection. **Settings & support → Downloads and storage** controls the app update source separately. The download connection limit is shared.

| Component | Available sources |
| --- | --- |
| FFmpeg, LibreSVIP, kashi-g2p, TiFA | Exact LibreSVIP and kashi-g2p inventories have standalone ModelScope repair packs. FFmpeg and TiFA retain the verified full Core fallback for matching versions. |
| Karaoke 2 and UVR Inst HQ 3 | Verified ModelScope weights and the matching VWA configs. A clean installation can repair both missing files. |
| RomajiASR, GAME, RMVPE | Not in the published Core mirror. The app only offers the individual download action when every needed file has a verified source. Otherwise use a matching package containing the component. |
| BS-RoFormer (CPU / CUDA) | Verified ModelScope weights; GitHub for config; PyPI mirrors and SJTU for their respective dependencies. |
| BS-RoFormer ONNX / WebGPU | Pinned GitHub weights/config; the extracted WebGPU wheel has a verified ModelScope route with PyPI fallback. |
| Chinese / English lyric recognition (Qwen3-ASR DML) | The VWA ModelScope mirror hosts all three exact DML artifacts. Hugging Face and HF-Mirror remain fallback routes. Other ModelScope Qwen3-ASR formats are not interchangeable. |
| Reference vocal timbre (WORLD) | The pinned WORLD wheel is available from ModelScope or PyPI (Pedalboard was retired in VWA 4.0 in favor of the built-in MIT native mixer). |

**Automatic** tries official addresses first and falls back to matching alternatives. **Official direct** uses only official addresses. A named provider changes the order for the files it serves; other files use their own providers. If Hugging Face is unreachable, select either BS‑RoFormer alternative. Neither option uses Hugging Face. ModelScope serves the weights only; the config comes from the pinned GitHub release asset or its verified backup route. For offline installation, use a pinned package containing the exact model weights; the Core package does not contain Qwen3-ASR.

Every route uses the same file versions, sizes and SHA‑256 values. Downloads can be cancelled and resumed. When the transfer is complete, the status switches to extraction or verification until the component is ready. To report a failure, copy the Local Diagnostics summary from the status bar or **Settings & Support → Support & Logs**, and include the component and runtime (CPU or CUDA). The summary records the failed file, route and redirect hosts, error codes and retained bytes. Normal refresh in **Chinese lyric recognition** checks presence and size; run the full check separately from the component card.

App updates still support Automatic, Official direct, Prefer acceleration, GitProxy, GH‑Proxy and ghfast.top. Third-party routes apply only to public files. Sign-in, upload and signed requests retain their original services.

The BS‑RoFormer installer supports `--download-source`. Supported IDs include `modelscope` and `github-release` for BS‑RoFormer, and `pypi-ustc` for PyPI dependencies. The existing `mirror` command-line mode is still accepted.

### Standalone repair for Core components

Core may bundle commonly used components, but a new Core release must not require the full archive for component repair. Prefer exact individual files, then standalone component ZIPs. Previously released Core archives may remain as a legacy fallback.

Use `tools/build_core_repair_packs.py --core <Core.zip> --out <dir> --component <ID>` (repeat `--component` as needed). Review redistribution terms before publishing the ZIPs under `components/core-repair` in the ModelScope dataset. Rerun with `--verify-public <immutable-commit>` to verify anonymous metadata, exact size and SHA-256, and first/last Range responses. Merge only the verified `PUBLIC-ROUTES.json` entries into the runtime manifest. Before releasing Core, test each repair from the component manager with no Core ZIP or download cache, then verify the restored files and component functionality.

### Maintaining the ModelScope mirror

Use the official [`ms-hub` CLI](https://github.com/modelscope/modelscope_hub), pinned independently of the app to `modelscope-hub==0.7.2`, for `Transilent/vwa-release-mirror`. Use interactive `ms-hub --endpoint https://www.modelscope.cn login` and `whoami` before an authorized write. Never send tokens through chat, arguments, or logs. Public verification uses no credentials.

Verify staged paths, size, SHA-256, license and the existing remote inventory. Upload only those reviewed files to the explicit dataset, folder and revision with `--use-cache`; do not use `--sync`. Verify large files with anonymous Range requests and small configs with complete hashes at an immutable commit before editing the runtime manifest.
