# VWA 4.x · VERSION

## What's new

Summarize the user-visible changes and where to find them. Specify the channel and supported upgrade versions.

## Installation and updates

- **Setup** — Run `VWA-Setup-<version>-x64.exe` for guided installation or repair.
- **Core** — Extract `VWA-Windows-x64-Core.zip` and add optional models as needed.
- **Full** — Keep all `VWA-Windows-x64.zip.001` and subsequent parts together with `portable-metadata-full.json`. Use `Merge-PortableParts.ps1` and extract the merged archive.
- **Existing installations** — Check for updates in VWA and restart when prompted. Compatible hotfixes use `VWA-Program-Update.zip` and may reuse earlier portable packages.

List only available downloads and link their checksums. Start portable installations with `VWA.exe`.

## Known limitations and support

List affected workflows and workarounds. Feedback V2 supports in-app PoW submission and local ticket tracking. The [web form](https://vwa.transilent.dev/feedback) is also available. Under Admin-first Plan A, maintainers may publish selected redacted summaries as GitHub Issues. Keep attachments, credentials and tracking links out of public issues.
