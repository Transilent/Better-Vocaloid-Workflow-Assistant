"""Zero-dependency RSA-SHA256 release manifest signing & verification and canonical runtime_id.

Verification uses pure Python stdlib (RFC 8017 EMSA-PKCS1-v1_5 SHA-256 + constant-time digest
comparison) so packaged VWA runtimes require zero third-party cryptography wheels.
Signing and key generation use Windows built-in .NET Framework 4.8 RSACryptoServiceProvider.
"""
from __future__ import annotations

import base64
from datetime import datetime, timezone
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
from typing import Any

SIGNATURE_SCHEMA = 1
ALGORITHM = 'rsa-sha256'
MIN_RSA_BITS = 2048
MAX_RSA_BITS = 8192
# RFC 8017 Section 9.2 DigestInfo DER prefix for SHA-256 (32-byte digest follows)
SHA256_DIGEST_INFO_PREFIX = bytes.fromhex('3031300d060960864801650304020105000420')
_HEX64_RE = re.compile(r'^[a-f0-9]{64}$')
_VALID_CLASSES = frozenset(('program', 'runtime', 'native', 'resource', 'license'))
DEFAULT_KEYS_REL = Path('packaging') / 'release-signing-keys.json'


class SignatureVerificationError(ValueError):
    """Raised when a release manifest signature is missing, malformed, or cryptographically invalid."""

    error_code = 'signature_invalid'


def _powershell_exe() -> str:
    sysroot = Path(os.environ.get('SystemRoot') or r'C:\Windows')
    candidate = sysroot / 'System32' / 'WindowsPowerShell' / 'v1.0' / 'powershell.exe'
    return str(candidate) if candidate.is_file() else 'powershell'


def _default_keys_path(root: Path | None = None) -> Path:
    if root is not None:
        base = Path(root).resolve()
        for rel in (Path('packaging/release-signing-keys.json'), Path('release-signing-keys.json')):
            cand = base / rel
            if cand.is_file():
                return cand
        return base / DEFAULT_KEYS_REL
    from vwa import APP_ROOT, INSTALL_ROOT
    for base in (APP_ROOT, INSTALL_ROOT, Path(__file__).resolve().parents[3]):
        for rel in (Path('packaging/release-signing-keys.json'), Path('release-signing-keys.json')):
            cand = Path(base) / rel
            if cand.is_file():
                return cand
    return Path(APP_ROOT) / DEFAULT_KEYS_REL


def load_public_keys(keys_path: Path | str | None = None, *, root: Path | None = None) -> dict[str, dict[str, Any]]:
    """Load public RSA release signing keys from release-signing-keys.json."""
    override = os.environ.get('VWA_TEST_SIGNING_KEYS', '').strip()
    if keys_path is None and override and os.environ.get('VWA_TESTING') == '1':
        keys_path = Path(override)
    path = Path(keys_path).resolve() if keys_path is not None else _default_keys_path(root)
    if not path.is_file():
        raise SignatureVerificationError(f'Missing release signing keys file: {path}')
    try:
        doc = json.loads(path.read_text(encoding='utf-8-sig'))
    except (OSError, ValueError) as exc:
        raise SignatureVerificationError(f'Invalid release signing keys JSON: {exc}') from exc
    if not isinstance(doc, dict) or doc.get('schema') != 1 or not isinstance(doc.get('keys'), list):
        raise SignatureVerificationError('Invalid release-signing-keys.json schema')
    keys: dict[str, dict[str, Any]] = {}
    for row in doc['keys']:
        if not isinstance(row, dict):
            continue
        key_id = str(row.get('key_id') or '').strip()
        algo = str(row.get('algorithm') or '').strip().lower()
        mod = str(row.get('modulus_b64') or '').strip()
        exp = str(row.get('exponent_b64') or '').strip()
        status = str(row.get('status') or 'active').strip().lower()
        if not key_id or algo != ALGORITHM or not mod or not exp:
            continue
        keys[key_id] = {
            'key_id': key_id,
            'algorithm': ALGORITHM,
            'modulus_b64': mod,
            'exponent_b64': exp,
            'status': status,
        }
    if not keys:
        raise SignatureVerificationError('No valid RSA public keys found in release-signing-keys.json')
    return keys


def verify_rsa_pkcs1v15_sha256(
    payload_bytes: bytes,
    signature_bytes: bytes,
    *,
    modulus_b64: str,
    exponent_b64: str,
) -> bool:
    """Verify an RSASSA-PKCS1-v1_5 SHA-256 signature using pure Python stdlib."""
    if not isinstance(payload_bytes, (bytes, bytearray)) or not isinstance(signature_bytes, (bytes, bytearray)):
        return False
    try:
        mod_bytes = base64.b64decode(modulus_b64, validate=True)
        exp_bytes = base64.b64decode(exponent_b64, validate=True)
    except (ValueError, TypeError):
        return False
    if not mod_bytes or mod_bytes[0] == 0:
        return False
    n = int.from_bytes(mod_bytes, 'big')
    e = int.from_bytes(exp_bytes, 'big')
    bits = n.bit_length()
    if bits < MIN_RSA_BITS or bits > MAX_RSA_BITS or e < 3 or (e & 1) == 0:
        return False
    k = (bits + 7) // 8
    if len(signature_bytes) != k:
        return False
    s = int.from_bytes(signature_bytes, 'big')
    if s < 0 or s >= n:
        return False
    em = pow(s, e, n).to_bytes(k, 'big')
    t = SHA256_DIGEST_INFO_PREFIX + hashlib.sha256(payload_bytes).digest()
    ps_len = k - len(t) - 3
    if ps_len < 8:
        return False
    expected_em = b'\x00\x01' + (b'\xff' * ps_len) + b'\x00' + t
    return hmac.compare_digest(em, expected_em)


def verify_signature_document(
    payload_bytes: bytes,
    sig_doc: dict[str, Any] | bytes | str,
    *,
    keys: dict[str, dict[str, Any]] | None = None,
    keys_path: Path | str | None = None,
    root: Path | None = None,
) -> dict[str, Any]:
    """Verify release-assets.json.sig against raw release-assets.json bytes (fail-closed)."""
    if not isinstance(payload_bytes, (bytes, bytearray)):
        raise SignatureVerificationError('Payload must be raw bytes')
    if isinstance(sig_doc, (bytes, bytearray)):
        try:
            sig_obj = json.loads(bytes(sig_doc).decode('utf-8-sig'))
        except (UnicodeError, ValueError) as exc:
            raise SignatureVerificationError(f'Malformed signature JSON: {exc}') from exc
    elif isinstance(sig_doc, str):
        try:
            sig_obj = json.loads(sig_doc.lstrip('\ufeff'))
        except ValueError as exc:
            raise SignatureVerificationError(f'Malformed signature JSON: {exc}') from exc
    elif isinstance(sig_doc, dict):
        sig_obj = sig_doc
    else:
        raise SignatureVerificationError('Missing or invalid signature document')

    if not isinstance(sig_obj, dict):
        raise SignatureVerificationError('Signature document must be a JSON object')
    if type(sig_obj.get('schema')) is not int or sig_obj.get('schema') != SIGNATURE_SCHEMA:
        raise SignatureVerificationError('Unsupported signature schema')
    if str(sig_obj.get('algorithm') or '').strip().lower() != ALGORITHM:
        raise SignatureVerificationError('Unsupported signature algorithm')
    key_id = str(sig_obj.get('key_id') or '').strip()
    if not key_id:
        raise SignatureVerificationError('Signature missing key_id')
    declared_sha = str(sig_obj.get('payload_sha256') or '').strip().lower()
    if not _HEX64_RE.fullmatch(declared_sha):
        raise SignatureVerificationError('Signature payload_sha256 is invalid')
    sig_b64 = str(sig_obj.get('signature') or '').strip()
    if not sig_b64:
        raise SignatureVerificationError('Signature bytes missing')
    try:
        sig_bytes = base64.b64decode(sig_b64, validate=True)
    except (ValueError, TypeError) as exc:
        raise SignatureVerificationError('Signature base64 is invalid') from exc

    actual_sha = hashlib.sha256(payload_bytes).hexdigest()
    if not hmac.compare_digest(actual_sha, declared_sha):
        raise SignatureVerificationError('Signature payload_sha256 does not match payload bytes')

    key_map = keys if keys is not None else load_public_keys(keys_path, root=root)
    key = key_map.get(key_id)
    if not isinstance(key, dict):
        raise SignatureVerificationError(f'Unknown signing key_id: {key_id}')
    if str(key.get('status') or 'active').strip().lower() == 'revoked':
        raise SignatureVerificationError(f'Signing key is revoked: {key_id}')

    ok = verify_rsa_pkcs1v15_sha256(
        bytes(payload_bytes),
        sig_bytes,
        modulus_b64=str(key['modulus_b64']),
        exponent_b64=str(key['exponent_b64']),
    )
    if not ok:
        raise SignatureVerificationError('RSA-SHA256 cryptographic verification failed')
    return {
        'ok': True,
        'schema': SIGNATURE_SCHEMA,
        'algorithm': ALGORITHM,
        'key_id': key_id,
        'payload_sha256': actual_sha,
    }


def compute_runtime_id(file_records: list[dict[str, Any]]) -> str:
    """Deterministic canonical runtime_id shared byte-for-byte with ManifestVerifier.cs.

    Filters records with class in ('runtime', 'native'), sorts by exact POSIX path (Unicode
    code point ordinal order), serializes compact UTF-8 JSON with sorted keys and no BOM,
    and returns its lowercase SHA-256 hex digest.
    """
    runtime_rows = []
    for row in file_records:
        if not isinstance(row, dict):
            raise ValueError('Manifest file record must be a dict')
        cls = str(row.get('class') or '')
        if cls not in _VALID_CLASSES:
            raise ValueError(f'Invalid manifest file class: {cls!r}')
        if cls not in ('runtime', 'native'):
            continue
        path = str(row.get('path') or '')
        size = row.get('bytes')
        sha = str(row.get('sha256') or '').lower()
        if not path or type(size) is not int or size < 0 or not _HEX64_RE.fullmatch(sha):
            raise ValueError(f'Invalid runtime manifest record: {path!r}')
        runtime_rows.append({
            'bytes': size,
            'class': cls,
            'path': path,
            'sha256': sha,
        })
    runtime_rows.sort(key=lambda item: item['path'])
    canonical = json.dumps(runtime_rows, ensure_ascii=False, separators=(',', ':'), sort_keys=True)
    return hashlib.sha256(canonical.encode('utf-8')).hexdigest()


def generate_keypair_with_dotnet(
    private_xml_path: Path | str,
    key_id: str = 'vwa-release-01',
    *,
    key_size: int = 2048,
    restrict_acl: bool = False,
) -> dict[str, Any]:
    """Generate an RSA keypair via Windows .NET 4.8 RSACryptoServiceProvider.

    Saves the private XML ONLY to ``private_xml_path`` and returns the public key entry dict.
    """
    if os.name != 'nt':
        raise RuntimeError('generate_keypair_with_dotnet requires Windows .NET Framework 4.8')
    if key_size < MIN_RSA_BITS or key_size > MAX_RSA_BITS:
        raise ValueError(f'key_size must be between {MIN_RSA_BITS} and {MAX_RSA_BITS}')
    priv_path = Path(private_xml_path).resolve()
    priv_path.parent.mkdir(parents=True, exist_ok=True)
    ps_code = (
        "$ErrorActionPreference = 'Stop'\n"
        "$bits = [int]$env:VWA_RSA_BITS\n"
        "$outXml = $env:VWA_RSA_PRIV_XML\n"
        "$rsa = New-Object System.Security.Cryptography.RSACryptoServiceProvider($bits)\n"
        "try {\n"
        "  $rsa.PersistKeyInCsp = $false\n"
        "  $privXml = $rsa.ToXmlString($true)\n"
        "  $utf8 = New-Object System.Text.UTF8Encoding($false)\n"
        "  [System.IO.File]::WriteAllText($outXml, $privXml, $utf8)\n"
        "  $pub = $rsa.ExportParameters($false)\n"
        "  $result = @{\n"
        "    modulus_b64 = [System.Convert]::ToBase64String($pub.Modulus)\n"
        "    exponent_b64 = [System.Convert]::ToBase64String($pub.Exponent)\n"
        "  }\n"
        "  Write-Output (ConvertTo-Json -Compress $result)\n"
        "} finally {\n"
        "  $rsa.Dispose()\n"
        "}\n"
    )
    env = dict(os.environ, VWA_RSA_BITS=str(key_size), VWA_RSA_PRIV_XML=str(priv_path))
    with tempfile.NamedTemporaryFile('w', suffix='.ps1', encoding='utf-8', delete=False) as tf:
        tf.write(ps_code)
        ps_file = Path(tf.name)
    try:
        proc = subprocess.run(
            [_powershell_exe(), '-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', str(ps_file)],
            env=env,
            capture_output=True,
            text=True,
            encoding='utf-8',
            errors='replace',
            timeout=30,
        )
        if proc.returncode != 0:
            raise RuntimeError(f'.NET RSA keygen failed: {(proc.stdout + proc.stderr).strip()}')
        parsed = json.loads(proc.stdout.strip().splitlines()[-1])
    finally:
        ps_file.unlink(missing_ok=True)

    if restrict_acl:
        user = os.environ.get('USERNAME') or ''
        if user:
            subprocess.run(
                ['icacls', str(priv_path), '/inheritance:r', '/grant:r', f'{user}:(R,W)'],
                capture_output=True,
                text=True,
                timeout=15,
            )

    return {
        'key_id': str(key_id).strip(),
        'algorithm': ALGORITHM,
        'modulus_b64': str(parsed['modulus_b64']),
        'exponent_b64': str(parsed['exponent_b64']),
        'status': 'active',
        'created_at': datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ'),
    }


def sign_bytes_with_dotnet(
    payload_bytes: bytes,
    private_key_xml_path: Path | str,
    key_id: str = 'vwa-release-01',
) -> dict[str, Any]:
    """Sign raw payload bytes using Windows .NET 4.8 RSACryptoServiceProvider (RSASSA-PKCS1-v1_5 SHA-256)."""
    if os.name != 'nt':
        raise RuntimeError('sign_bytes_with_dotnet requires Windows .NET Framework 4.8')
    priv_path = Path(private_key_xml_path).resolve()
    if not priv_path.is_file():
        raise FileNotFoundError(f'Private signing key XML not found: {priv_path}')
    ps_code = (
        "$ErrorActionPreference = 'Stop'\n"
        "$xmlPath = $env:VWA_RSA_PRIV_XML\n"
        "$payloadPath = $env:VWA_RSA_PAYLOAD\n"
        "$utf8 = New-Object System.Text.UTF8Encoding($false)\n"
        "$xml = [System.IO.File]::ReadAllText($xmlPath, $utf8)\n"
        "$data = [System.IO.File]::ReadAllBytes($payloadPath)\n"
        "$rsa = New-Object System.Security.Cryptography.RSACryptoServiceProvider\n"
        "try {\n"
        "  $rsa.PersistKeyInCsp = $false\n"
        "  $rsa.FromXmlString($xml)\n"
        "  $oid = [System.Security.Cryptography.CryptoConfig]::MapNameToOID('SHA256')\n"
        "  $sig = $rsa.SignData($data, $oid)\n"
        "  Write-Output ([System.Convert]::ToBase64String($sig))\n"
        "} finally {\n"
        "  $rsa.Dispose()\n"
        "}\n"
    )
    with tempfile.TemporaryDirectory(prefix='vwa-sign-', ignore_cleanup_errors=True) as tmp:
        payload_file = Path(tmp) / 'payload.bin'
        ps_file = Path(tmp) / 'sign.ps1'
        payload_file.write_bytes(payload_bytes)
        ps_file.write_text(ps_code, encoding='utf-8', newline='\n')
        env = dict(os.environ, VWA_RSA_PRIV_XML=str(priv_path), VWA_RSA_PAYLOAD=str(payload_file))
        proc = subprocess.run(
            [_powershell_exe(), '-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', str(ps_file)],
            env=env,
            capture_output=True,
            text=True,
            encoding='utf-8',
            errors='replace',
            timeout=30,
        )
        if proc.returncode != 0:
            raise RuntimeError(f'.NET RSA signing failed: {(proc.stdout + proc.stderr).strip()}')
        sig_b64 = proc.stdout.strip().splitlines()[-1].strip()
    return {
        'schema': SIGNATURE_SCHEMA,
        'algorithm': ALGORITHM,
        'key_id': str(key_id).strip(),
        'payload_sha256': hashlib.sha256(payload_bytes).hexdigest(),
        'signature': sig_b64,
    }


def sign_file_with_dotnet(
    payload_path: Path | str,
    private_key_xml_path: Path | str,
    *,
    key_id: str = 'vwa-release-01',
    output_path: Path | str | None = None,
) -> dict[str, Any]:
    """Sign a release manifest file and write `<payload>.sig` (pure LF UTF-8 JSON)."""
    source = Path(payload_path).resolve()
    payload_bytes = source.read_bytes()
    sig_doc = sign_bytes_with_dotnet(payload_bytes, private_key_xml_path, key_id=key_id)
    target = Path(output_path).resolve() if output_path is not None else source.with_name(source.name + '.sig')
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(sig_doc, ensure_ascii=False, indent=2) + '\n', encoding='utf-8', newline='\n')
    return sig_doc
