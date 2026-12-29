"""Local mock update server for testing VWA's in-app hotfix updater end-to-end without publishing.

Inspired by TuneLab's CIUtils/serve-mock-update.ps1. Pure standard-library HTTP server bound to
127.0.0.1 (no admin privileges or URL ACL needed).

Modes:
  normal     Valid channels.json + release-assets.json + VWA-Program-Update.zip (SHA-256 matches).
  stale-sha  release-assets.json advertises a mismatched SHA-256 (client must reject and not apply).
  bad-html   Update URL returns an HTML error page instead of a ZIP (client must reject).
  bad-sig    Protocol v2 release-assets.json.sig carries a tampered signature (client must fail closed).
  throttle   Valid response, streams ZIP at --throttle-kbps KB/s to inspect progress/cancel UI.

Usage:
  python -B tools/serve_mock_update.py --zip C:\\vwa\\outputs\\releases\\v4.0.4\\assets\\VWA-Program-Update.zip
  python -B tools/serve_mock_update.py --mode stale-sha --version 9.9.9 --port 8765
"""
from __future__ import annotations

import argparse
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import time
import zipfile

ROOT = Path(__file__).resolve().parents[1]


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _make_dummy_zip(version: str) -> bytes:
    import io
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("version.json", json.dumps({"version": version, "channel": "stable", "desktop_frontend": "quick"}))
        zf.writestr("update-inventory.json", json.dumps({"version": version, "files": [], "removed": []}))
    return buf.getvalue()


def build_payloads(
    *,
    version: str,
    port: int,
    zip_bytes: bytes,
    mode: str,
    channel: str = "stable",
    runtime_sha: str | None = None,
    protocol: int = 1,
    signing_key: Path | None = None,
    signing_key_id: str = "vwa-release-01",
) -> dict[str, bytes]:
    base = f"http://127.0.0.1:{port}"
    real_sha = _sha256_bytes(zip_bytes)
    advertised_sha = ("0" * 64) if mode == "stale-sha" else real_sha
    zip_name = "VWA-Program-Update.zip"
    if runtime_sha is None:
        manifest_path = ROOT / "dependencies" / "manifest.json"
        if manifest_path.is_file():
            runtime_sha = _sha256_bytes(manifest_path.read_bytes())
        else:
            runtime_sha = "f" * 64

    tag = f"v{version}"
    mirror_base = f"{base}/mirror/{tag}"
    assets_doc: dict = {
        "schema": 2,
        "version": version,
        "tag": tag,
        "channel": channel,
        "release_notes": f"Mock VWA {version} ({mode} mode).",
        "min_inplace_version": "4.0.0",
        "runtime_manifest_sha256": runtime_sha,
        "mirror_bases": [{"id": "mock-local", "base_url": mirror_base, "priority": 1, "region": "cn"}],
        "program_update": {
            "name": zip_name,
            "bytes": len(zip_bytes),
            "sha256": advertised_sha,
            "runtime_manifest_sha256": runtime_sha,
        },
        "assets": [
            {"name": zip_name, "bytes": len(zip_bytes), "sha256": advertised_sha},
        ],
    }
    if protocol == 2:
        assets_doc["full_package_required"] = True
        assets_doc["full_package_notice"] = f"Download VWA-Setup-{version}-x64.exe to upgrade."
        assets_doc.pop("program_update", None)
        assets_doc["v2"] = {
            "schema": 2,
            "product": "Transilent.VWA",
            "platform": "windows-x64",
            "layout_schema": 2,
            "minimum_engine": version,
            "minimum_inplace_version": "4.3.0",
            "program_update": {
                "name": zip_name,
                "bytes": len(zip_bytes),
                "sha256": advertised_sha,
                "runtime_id": runtime_sha,
            },
            "deltas": [],
        }

    channels_doc = {
        "schema": 1,
        "channels": {
            channel: {
                "version": version,
                "tag": tag,
                "channel": channel,
                "notes": f"Mock update {version} ({mode})",
                "assets_url": f"{mirror_base}/release-assets.json",
                "mirror_bases": [{"id": "mock-local", "base_url": mirror_base, "priority": 1, "region": "cn"}],
            }
        },
    }
    html_page = (
        f"<!doctype html><html><head><meta charset='utf-8'><title>VWA {tag}</title></head>"
        f"<body><h1>Mock Release {tag}</h1><p>Mode: {mode}</p></body></html>\n"
    ).encode("utf-8")

    assets_bytes = json.dumps(assets_doc, ensure_ascii=False, indent=2).encode("utf-8")
    routes = {
        "/channels/channels.json": json.dumps(channels_doc, ensure_ascii=False, indent=2).encode("utf-8"),
        f"/mirror/{tag}/release-assets.json": assets_bytes,
        f"/mirror/{tag}/{zip_name}": html_page if mode == "bad-html" else zip_bytes,
        f"/releases/tag/{tag}": html_page,
    }
    if protocol == 2:
        if mode == "bad-sig":
            sig_doc = {
                "schema": 1,
                "algorithm": "rsa-sha256",
                "key_id": signing_key_id,
                "payload_sha256": _sha256_bytes(assets_bytes),
                "signature": "AAAA",
            }
        elif signing_key is not None:
            import sys
            if str(ROOT / "src") not in sys.path:
                sys.path.insert(0, str(ROOT / "src"))
            from vwa.app import release_signing
            sig_doc = release_signing.sign_bytes_with_dotnet(assets_bytes, signing_key, key_id=signing_key_id)
        else:
            sig_doc = {
                "schema": 1,
                "algorithm": "rsa-sha256",
                "key_id": signing_key_id,
                "payload_sha256": _sha256_bytes(assets_bytes),
                "signature": "",
            }
        routes[f"/mirror/{tag}/release-assets.json.sig"] = (
            json.dumps(sig_doc, ensure_ascii=False, indent=2) + "\n"
        ).encode("utf-8")
    return routes


def make_handler(routes: dict[str, bytes], *, mode: str, throttle_kbps: int):
    class MockUpdateHandler(BaseHTTPRequestHandler):
        def log_message(self, fmt: str, *args) -> None:
            print(f"[mock-update] {self.address_string()} - {fmt % args}", flush=True)

        def do_GET(self) -> None:  # noqa: N802
            path = self.path.split("?", 1)[0]
            body = routes.get(path)
            if body is None:
                self.send_response(404)
                self.send_header("Content-Type", "text/plain; charset=utf-8")
                self.send_header("Content-Length", "9")
                self.end_headers()
                self.wfile.write(b"not found")
                return

            is_zip = path.endswith(".zip") and mode != "bad-html"
            ctype = "application/zip" if is_zip else (
                "application/json; charset=utf-8" if path.endswith(".json") else "text/html; charset=utf-8"
            )
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Accept-Ranges", "bytes")
            self.end_headers()

            if is_zip and (mode == "throttle" or throttle_kbps > 0):
                rate = max(16, throttle_kbps or 128) * 1024
                chunk = 16384
                for offset in range(0, len(body), chunk):
                    self.wfile.write(body[offset:offset + chunk])
                    self.wfile.flush()
                    time.sleep(chunk / rate)
            else:
                self.wfile.write(body)

    return MockUpdateHandler


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--version", default="9.9.9", help="Advertised version (default: 9.9.9)")
    parser.add_argument("--port", type=int, default=8765, help="Loopback TCP port (default: 8765)")
    parser.add_argument("--channel", choices=("stable", "beta"), default="stable")
    parser.add_argument("--mode", choices=("normal", "stale-sha", "bad-html", "bad-sig", "throttle"), default="normal")
    parser.add_argument("--protocol", type=int, choices=(1, 2), default=1)
    parser.add_argument("--signing-key", type=Path, default=None)
    parser.add_argument("--throttle-kbps", type=int, default=0, help="Throttle ZIP transfer in KB/s")
    parser.add_argument("--zip", dest="zip_path", type=Path, default=None, help="Existing VWA-Program-Update.zip (generates tiny dummy zip if omitted)")
    args = parser.parse_args(argv)

    version = args.version.strip().removeprefix("v")
    zip_bytes = args.zip_path.read_bytes() if args.zip_path else _make_dummy_zip(version)
    routes = build_payloads(
        version=version, port=args.port, zip_bytes=zip_bytes, mode=args.mode,
        channel=args.channel, protocol=args.protocol, signing_key=args.signing_key,
    )
    server = ThreadingHTTPServer(("127.0.0.1", args.port), make_handler(routes, mode=args.mode, throttle_kbps=args.throttle_kbps))
    print(f"Serving mock VWA update at http://127.0.0.1:{args.port}", flush=True)
    print(f"  version  = {version} ({args.channel})", flush=True)
    print(f"  mode     = {args.mode} (zip={len(zip_bytes)} B)", flush=True)
    print(f"  channels = http://127.0.0.1:{args.port}/channels/channels.json", flush=True)
    print(f"  assets   = http://127.0.0.1:{args.port}/mirror/v{version}/release-assets.json", flush=True)
    print("Press Ctrl+C to stop.", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped.", flush=True)
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
