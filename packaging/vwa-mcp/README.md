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
