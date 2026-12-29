"""Verify and assemble release metadata for canonical VWA 4.x installations."""
import argparse
from contextlib import ExitStack
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import sys
from tempfile import NamedTemporaryFile
import zipfile

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'src'), str(ROOT)]
from vwa.app.common import atomic_json
from vwa.preparation.download_sources import mirror_records, mirrored_asset
from tools.build_portable import digest
from tools.update_apply import (
    MAX_PROGRAM_BYTES, MAX_QUICK_PROGRAM_FILES, MAX_RUNTIME_PATCH_BYTES,
    QUICK_PROGRAM_REQUIRED, desktop_identity, program_name, require_inplace_versions, runtime_patch_name,
    validate_destination, validate_file, validate_quick_program, validate_runtime_patch_entry,
)

PORTABLE_VARIANTS = frozenset(json.loads((ROOT / 'packaging/migration-rules.json').read_text(
    encoding='utf-8'))['portable_variants'])


def _safe_name(name):
    if (not isinstance(name, str) or not name or name.startswith('/') or name.endswith('/') or
            '\\' in name or ':' in name or any(ord(char) < 32 for char in name)):
        raise ValueError('Invalid runtime path')
    raw_parts = name.split('/')
    if any(not part or part in ('.', '..') or part.endswith((' ', '.')) for part in raw_parts):
        raise ValueError('Invalid runtime path')
    path = PurePosixPath(name)
    if path.is_absolute() or not path.parts or '.' in path.parts or '..' in path.parts:
        raise ValueError('Invalid runtime path')
    return name


def _validate_asset_record(asset):
    if not isinstance(asset, dict):
        raise ValueError('Invalid release asset record')
    name = asset.get('name')
    _safe_name(name)
    if len(PurePosixPath(name).parts) != 1:
        raise ValueError('Invalid release asset name')
    if (type(asset.get('bytes')) is not int or not 0 < asset['bytes'] or
            not isinstance(asset.get('sha256'), str) or
            not re.fullmatch(r'[a-f0-9]{64}', asset['sha256'])):
        raise ValueError('Invalid release asset checksum record: ' + name)
    mirrored_asset(asset)
    return name


def _verified_asset(folder, asset):
    name = _validate_asset_record(asset)
    path = validate_destination(folder, name)
    if (not path.is_file() or path.stat().st_size != asset['bytes'] or digest(path) != asset['sha256']):
        raise ValueError('Release asset checksum mismatch: ' + name)
    return path


def derive_overlay_portable_metadata(
    base_metadata,
    *,
    target_version,
    base_version,
    program_update,
    variant='full',
    base_mirror_bases=None,
    target_mirror_bases=None,
):
    """Derive hotfix portable metadata that reuses base_version archives + overlays VWA-Program-Update.zip."""
    if not isinstance(base_metadata, dict):
        raise ValueError('Base portable metadata must be a JSON object')
    if variant not in PORTABLE_VARIANTS:
        raise ValueError('Unknown portable variant: ' + str(variant))
    target_ver = str(target_version).strip().removeprefix('v')
    base_ver = str(base_version).strip().removeprefix('v')
    require_inplace_versions(base_ver, target_ver)

    source = base_metadata.get('portable_downloads', {}).get(variant, base_metadata)
    archive = dict(source.get('archive') or {})
    _validate_asset_record(archive)
    parts = [dict(p) for p in (source.get('parts') or [])]
    part_sum = 0
    for part in parts:
        _validate_asset_record(part)
        part_sum += part['bytes']
    if parts and part_sum != archive['bytes']:
        raise ValueError('Base portable parts byte sum disagrees with archive bytes')

    if not isinstance(program_update, dict):
        raise ValueError('Overlay derivation requires a valid program_update record')
    program_name(program_update)
    _validate_asset_record(program_update)
    runtime_sha = str(program_update.get('runtime_sha256') or '')
    if not re.fullmatch(r'[a-f0-9]{64}', runtime_sha):
        raise ValueError('Invalid runtime_sha256 in program_update')
    base_rt = source.get('runtime_sha256')
    if base_rt and base_rt != runtime_sha:
        raise ValueError('Base portable archive runtime_sha256 differs from hotfix program_update runtime_sha256')

    raw_base_mirrors = base_mirror_bases if base_mirror_bases is not None else (
        source.get('base_mirror_bases') or source.get('mirror_bases') or base_metadata.get('mirror_bases')
    )
    resolved_base_mirrors = mirror_records(raw_base_mirrors, base=True, immutable=True) if raw_base_mirrors else []
    if raw_base_mirrors and len(resolved_base_mirrors) != len(raw_base_mirrors):
        raise ValueError('Base mirror_bases must use immutable pinned revisions')

    overlay = {
        'name': program_update['name'],
        'bytes': program_update['bytes'],
        'sha256': program_update['sha256'],
        'version': target_ver,
        'runtime_sha256': runtime_sha,
    }
    inner = {
        'version': target_ver,
        'base_version': base_ver,
        'variant': variant,
        'archive': archive,
        'parts': parts,
        'overlay_update': overlay,
        'portable_release': {'variant': variant, 'layout_root': 'VWA'},
        'layout_root': 'VWA',
        'runtime_sha256': runtime_sha,
    }
    if resolved_base_mirrors:
        inner['base_mirror_bases'] = resolved_base_mirrors
    if target_mirror_bases is not None:
        inner['mirror_bases'] = mirror_records(target_mirror_bases, base=True)

    doc = dict(inner)
    doc['portable_downloads'] = {variant: dict(inner)}
    return doc


def _portable_variant_record(folder, variant, metadata, target_sha):
    if not isinstance(metadata, dict):
        raise ValueError('Portable variant metadata must be an object: ' + variant)
    if 'mirror_bases' in metadata:
        mirror_records(metadata['mirror_bases'], base=True)
    if 'base_mirror_bases' in metadata:
        mirror_records(metadata['base_mirror_bases'], base=True)
    downloads = metadata.get('portable_downloads')
    if downloads is not None:
        if not isinstance(downloads, dict) or not isinstance(downloads.get(variant), dict):
            raise ValueError('Portable metadata lacks its requested variant: ' + variant)
        selected = downloads[variant]
        for key in ('archive', 'parts', 'portable_release', 'layout_root', 'mirror_bases',
                    'base_version', 'base_mirror_bases', 'overlay_update'):
            if key in metadata and metadata[key] != selected.get(key):
                raise ValueError('Portable metadata wrapper disagrees with its variant: ' + variant)
        metadata = selected
    reported = []
    if 'variant' in metadata:
        reported.append(metadata['variant'])
    release = metadata.get('portable_release')
    if release is not None:
        if not isinstance(release, dict):
            raise ValueError('Invalid portable release metadata: ' + variant)
        if 'variant' in release:
            reported.append(release['variant'])
        if 'layout_root' in release and release['layout_root'] not in ('VWA',):
            raise ValueError('Invalid portable layout root: ' + variant)
    if 'layout_root' in metadata and metadata['layout_root'] not in ('VWA',):
        raise ValueError('Invalid portable layout root: ' + variant)
    if any(value != variant for value in reported):
        raise ValueError('Portable metadata is under the wrong variant: ' + variant)
    archive = metadata.get('archive')
    if not isinstance(archive, dict):
        raise ValueError('Portable variant lacks an archive record: ' + variant)
    parts = metadata.get('parts', [])
    if not isinstance(parts, list):
        raise ValueError('Portable variant parts must be a list: ' + variant)

    overlay = metadata.get('overlay_update')
    if overlay is not None:
        if not isinstance(overlay, dict):
            raise ValueError('Invalid overlay_update metadata: ' + variant)
        base_ver = str(metadata.get('base_version') or '').strip().removeprefix('v')
        target_ver = str(metadata.get('version') or '').strip().removeprefix('v')
        if not base_ver or not target_ver:
            raise ValueError('Overlay portable metadata requires both version and base_version: ' + variant)
        require_inplace_versions(base_ver, target_ver)
        program_name(overlay)
        _verified_asset(folder, overlay)
        if overlay.get('runtime_sha256') and target_sha and overlay['runtime_sha256'] != target_sha:
            raise ValueError('Overlay update targets a different runtime: ' + variant)
        if overlay.get('version') and str(overlay['version']).strip().removeprefix('v') != target_ver:
            raise ValueError('Overlay update version disagrees with portable metadata: ' + variant)
        _validate_asset_record(archive)
        names = [archive['name']]
        part_bytes = 0
        for part in parts:
            _validate_asset_record(part)
            names.append(part['name'])
            part_bytes += part['bytes']
        if len(names) != len(set(names)):
            raise ValueError('Portable variant contains duplicate asset names: ' + variant)
        if parts and part_bytes != archive['bytes']:
            raise ValueError('Overlay base parts byte sum does not match archive bytes: ' + variant)
        if 'runtime_sha256' in metadata and target_sha and metadata['runtime_sha256'] != target_sha:
            raise ValueError('Portable variant targets a different runtime: ' + variant)
        return dict(metadata)

    _verified_asset(folder, archive)
    names = [archive['name']]
    part_bytes = 0
    combined = hashlib.sha256()
    for part in parts:
        if not isinstance(part, dict):
            raise ValueError('Invalid portable part record: ' + variant)
        part_path = _verified_asset(folder, part)
        with part_path.open('rb') as stream:
            for block in iter(lambda: stream.read(1024 * 1024), b''):
                combined.update(block)
        names.append(part['name'])
        part_bytes += part['bytes']
    if len(names) != len(set(names)):
        raise ValueError('Portable variant contains duplicate asset names: ' + variant)
    if parts and (part_bytes != archive['bytes'] or combined.hexdigest() != archive['sha256']):
        raise ValueError('Portable parts do not reconstruct the archive: ' + variant)
    if 'runtime_sha256' in metadata and metadata['runtime_sha256'] != target_sha:
        raise ValueError('Portable variant targets a different runtime: ' + variant)
    return dict(metadata)


def _validate_portable_variants(folder, variants, target_sha):
    if variants is None:
        return {}
    if not isinstance(variants, dict):
        raise ValueError('portable_variants must be an object keyed by core, jpn and full')
    unknown = set(variants) - PORTABLE_VARIANTS
    if unknown:
        raise ValueError('Unknown portable variants: ' + ', '.join(sorted(unknown)))
    result, asset_names = {}, set()
    for variant, metadata in variants.items():
        record = _portable_variant_record(folder, variant, metadata, target_sha)
        result[variant] = record
        names = {record['archive']['name']}
        names.update(part['name'] for part in record.get('parts', []))
        if asset_names & names:
            raise ValueError('Portable variants share a release asset name')
        asset_names.update(names)
    return result


def _verify_quick_program_asset(catalog, folder, asset, runtime_sha):
    program_name(asset)
    identity = desktop_identity(asset)
    if asset.get('runtime_sha256') != runtime_sha:
        raise ValueError('Quick program update targets a different runtime')
    with zipfile.ZipFile(_verified_asset(folder, asset)) as zipped:
        inventory = json.loads(zipped.read('update-inventory.json'))
        entries = inventory['entries']
        version = json.loads(zipped.read('version.json'))
        names = {entry['file'] for entry in entries}
        infos = zipped.infolist()
        if (desktop_identity(inventory) != identity or desktop_identity(version) != identity
                or inventory['runtime_sha256'] != runtime_sha
                or inventory['version'] != catalog['version'] or version['version'] != catalog['version']
                or len(infos) > MAX_QUICK_PROGRAM_FILES or sum(info.file_size for info in infos) > MAX_PROGRAM_BYTES
                or len(names) != len(entries) or len(infos) != len(entries) + 1
                or {info.filename for info in infos} != names | {'update-inventory.json'}):
            raise ValueError('Quick program update and its inventory disagree')
        validate_quick_program(names)
        for entry in entries:
            validate_file(entry)
            raw = zipped.read(entry['file'])
            if len(raw) != entry['bytes'] or hashlib.sha256(raw).hexdigest() != entry['sha256']:
                raise ValueError('Quick program update member checksum mismatch: ' + entry['file'])


def _verify_runtime_patch(catalog, folder, asset, runtime_sha):
    runtime_patch_name(asset)
    identity = desktop_identity(catalog)
    with zipfile.ZipFile(_verified_asset(folder, asset)) as archive:
        plan = json.loads(archive.read('runtime-patch.json'))
        if (not identity or desktop_identity(asset) != identity or desktop_identity(plan) != identity
                or plan.get('version') != catalog['version']
                or plan.get('target_runtime_sha256') != runtime_sha
                or asset.get('target_runtime_sha256') != runtime_sha
                or plan.get('source_runtime_sha256') != asset.get('source_runtime_sha256')
                or not re.fullmatch('[a-f0-9]{64}', str(plan.get('source_runtime_sha256', '')))):
            raise ValueError('Runtime patch and release metadata disagree')
        entries = plan['entries']
        names = {entry['file'] for entry in entries}
        infos = archive.infolist()
        if (len(entries) != len(names) or len(infos) != len(entries) + 1
                or sum(info.file_size for info in infos) > MAX_RUNTIME_PATCH_BYTES
                or {info.filename for info in infos} != names | {'runtime-patch.json'}):
            raise ValueError('Runtime patch members and inventory disagree')
        removed = plan.get('removed', [])
        if not isinstance(removed, list):
            raise ValueError('Runtime patch removal inventory must be a list')
        removed_names = set()
        for item in removed:
            if not isinstance(item, dict):
                raise ValueError('Invalid runtime patch removal entry')
            validate_runtime_patch_entry(item)
            name = item['file']
            if name in names or name in removed_names or name in QUICK_PROGRAM_REQUIRED:
                raise ValueError('Invalid runtime patch removal: ' + name)
            removed_names.add(name)
        for entry in entries:
            validate_runtime_patch_entry(entry)
            with archive.open(entry['file']) as stream:
                if hashlib.file_digest(stream, 'sha256').hexdigest() != entry['sha256']:
                    raise ValueError('Runtime patch member checksum mismatch: ' + entry['file'])
            if archive.getinfo(entry['file']).file_size != entry['bytes']:
                raise ValueError('Runtime patch member size mismatch: ' + entry['file'])
        manifest = next((entry for entry in entries if entry['file'] == 'dependencies/manifest.json'), None)
        if manifest is None or manifest['sha256'] != runtime_sha:
            raise ValueError('Runtime patch must contain the verified target manifest')


def _verify_v2_section(catalog, folder, v2):
    if not isinstance(v2, dict):
        raise ValueError('Protocol v2 section must be a JSON object')
    if v2.get('schema') != 2 or v2.get('layout_schema') != 2 or v2.get('product') != 'Transilent.VWA':
        raise ValueError('Invalid Protocol v2 schema, layout_schema, or product')
    if v2.get('platform') != 'windows-x64':
        raise ValueError('Invalid Protocol v2 platform')
    for key in ('setup', 'app_manifest', 'core_archive', 'program_update', 'pack_catalog'):
        asset = v2.get(key)
        if asset is not None:
            _verified_asset(folder, asset)
    deltas = v2.get('deltas', [])
    if not isinstance(deltas, list):
        raise ValueError('v2.deltas must be a list')
    seen_bases = set()
    for delta in deltas:
        _verified_asset(folder, delta)
        base_sha = str(delta.get('base_manifest_sha256') or '').strip().lower()
        if not re.fullmatch(r'[a-f0-9]{64}', base_sha):
            raise ValueError('v2 delta missing valid base_manifest_sha256')
        if base_sha in seen_bases:
            raise ValueError('Duplicate v2 delta base_manifest_sha256')
        seen_bases.add(base_sha)


def verify_catalog_assets(catalog, folder, *, target_manifest=None):
    folder = Path(folder).resolve()
    if 'mirror_bases' in catalog:
        mirror_records(catalog['mirror_bases'], base=True)
    require_inplace_versions(catalog['version'], catalog['version'])
    if not desktop_identity(catalog):
        raise ValueError('VWA 4.x release metadata must declare its Quick runtime identity')
    if {'update', 'updates', 'runtime_upgrade', 'compatibility_tool'} & catalog.keys():
        raise ValueError('Older installations upgrade through the online installer or data migrator')
    runtime_sha = digest(Path(target_manifest or ROOT / 'dependencies/manifest.json'))
    if catalog.get('target_runtime_sha256', runtime_sha) != runtime_sha:
        raise ValueError('Catalog targets a different runtime')
    if (program := catalog.get('program_update')) is not None:
        if desktop_identity(program) != desktop_identity(catalog):
            raise ValueError('Program update targets a different desktop identity')
        _verify_quick_program_asset(catalog, folder, program, runtime_sha)
    patches = catalog.get('runtime_patches', [])
    if not isinstance(patches, list):
        raise ValueError('runtime_patches must be a list')
    seen = set()
    for patch in patches:
        key = patch.get('source_runtime_sha256')
        if key in seen:
            raise ValueError('Duplicate source runtime patch')
        seen.add(key)
        _verify_runtime_patch(catalog, folder, patch, runtime_sha)
    variants = catalog.get('portable_variants')
    if variants is not None:
        _validate_portable_variants(folder, variants, runtime_sha)
    if 'archive' in catalog:
        _portable_variant_record(folder, 'full', catalog, runtime_sha)
    if 'v2' in catalog:
        _verify_v2_section(catalog, folder, catalog['v2'])
    return catalog


def _infer_channel(version, channel=None):
    if channel is not None:
        clean = str(channel).strip().lower()
        if clean not in ('stable', 'beta'):
            raise ValueError('Release channel must be stable or beta')
        if clean == 'stable' and '-' in version:
            raise ValueError('Stable channel version cannot carry a prerelease suffix')
        return clean
    return 'beta' if '-' in version else 'stable'


def verify_channels_manifest(manifest):
    from vwa.app.updater import version_key
    if not isinstance(manifest, dict) or manifest.get('schema') != 1:
        raise ValueError('Invalid channels manifest schema')
    channels = manifest.get('channels')
    if not isinstance(channels, dict) or not channels or set(channels) - {'stable', 'beta'}:
        raise ValueError('Channels manifest must declare stable and/or beta entries')
    for name, row in channels.items():
        if not isinstance(row, dict):
            raise ValueError('Invalid channel entry: ' + name)
        ver = row.get('version')
        if not isinstance(ver, str) or not ver.strip():
            raise ValueError('Missing version in channel entry: ' + name)
        key = version_key(ver)
        if name == 'stable' and key[3] == 0:
            raise ValueError('Stable channel cannot point to prerelease: ' + ver)
        require_inplace_versions(ver, ver)
        if row.get('channel') not in (None, name):
            raise ValueError('Channel entry mismatch: ' + name)
        if 'mirror_bases' in row:
            mirror_records(row['mirror_bases'], base=True)
    return manifest


def _channels_document(path, *, version, channel=None, notes='', mirror_bases=None):
    """Prepare a validated static dual-channel manifest."""
    from vwa.app.updater import asset_url
    target_path = Path(path).resolve()
    resolved_channel = _infer_channel(version, channel)
    if target_path.is_file():
        manifest = json.loads(target_path.read_text(encoding='utf-8-sig'))
        if not isinstance(manifest, dict) or manifest.get('schema') != 1 or not isinstance(manifest.get('channels'), dict):
            raise ValueError('Existing channels manifest has invalid structure')
    else:
        manifest = {'schema': 1, 'channels': {}}
    entry = {
        'version': version,
        'tag': 'v' + version.removeprefix('v'),
        'channel': resolved_channel,
        'notes': notes,
        'assets_url': asset_url(version, 'release-assets.json'),
    }
    if mirror_bases is not None:
        entry['mirror_bases'] = mirror_records(mirror_bases, base=True)
    manifest['channels'][resolved_channel] = entry
    verify_channels_manifest(manifest)
    return manifest


def update_channels_manifest(path, **options):
    manifest = _channels_document(path, **options)
    atomic_json(Path(path).resolve(), manifest)
    return manifest


def stamp_mirrors(folder, version, mirror_bases, *, output='release-assets.json', channels_manifest=None,
                  channel=None, target_manifest=None):
    """Stamp already-built metadata without rebuilding the release or changing payload pins."""
    folder = Path(folder).resolve()
    bases = mirror_records(mirror_bases, base=True, immutable=True)
    if not bases or len(bases) != len(mirror_bases):
        raise ValueError('Mirror stamping requires public routes with pinned ModelScope revisions')

    def load(path):
        return json.loads(path.read_text(encoding='utf-8-sig'))

    def stamp(document):
        document['mirror_bases'] = bases
        for key in ('portable_variants', 'portable_downloads', 'variants'):
            for record in document.get(key, {}).values():
                stamp(record)
        return document

    catalog_path = validate_destination(folder, output)
    catalog = stamp(load(catalog_path))
    if catalog.get('version') != version:
        raise ValueError('Existing release catalog version does not match --version')
    verify_catalog_assets(catalog, folder, target_manifest=target_manifest)
    if catalog.get('portable_variants'):
        downloads = catalog.setdefault('portable_downloads', {})
        for variant, metadata in catalog.get('portable_variants', {}).items():
            record = metadata.get('portable_downloads', {}).get(variant, metadata)
            downloads.setdefault(variant, record)
    docs = {catalog_path: catalog}
    for variant in sorted(PORTABLE_VARIANTS):
        path = validate_destination(folder, f'portable-metadata-{variant}.json')
        if path.is_file():
            doc = stamp(load(path))
            if doc.get('version') != version:
                raise ValueError('Existing portable metadata version does not match --version: ' + variant)
            _portable_variant_record(folder, variant, doc, catalog.get('target_runtime_sha256'))
            docs[path] = doc
    channels_path = (Path(channels_manifest).resolve() if channels_manifest is not None
                     else validate_destination(folder, 'channels.json'))
    if channels_path in docs:
        raise ValueError('Channels manifest must be separate from release metadata')
    docs[channels_path] = _channels_document(channels_path, version=version,
                                            channel=channel or catalog.get('channel'),
                                            notes=catalog.get('release_notes', ''), mirror_bases=bases)
    contents = {path: (json.dumps(doc, ensure_ascii=False, indent=2) + '\n').encode('utf-8')
                for path, doc in docs.items()}
    sums = validate_destination(folder, 'SHA256SUMS.txt')
    if sums.is_file():
        rows = []
        for path in sorted(set(folder.iterdir()) | {p for p in contents if p.parent == folder},
                           key=lambda p: p.name.casefold()):
            if path == sums or path.is_symlink() or path.suffix.casefold() == '.sha256':
                continue
            if path in contents:
                checksum = hashlib.sha256(contents[path]).hexdigest()
            elif path.is_file():
                checksum = digest(path)
            else:
                continue
            rows.append(f'{checksum}  {path.name}\n')
        contents[sums] = ''.join(rows).encode('utf-8')

    # Stage all replacements before touching the release metadata. Each file is
    # replaced atomically, with the previous bytes available if a rename fails.
    with ExitStack() as cleanup:
        def stage(path, data):
            path.parent.mkdir(parents=True, exist_ok=True)
            with NamedTemporaryFile(dir=path.parent, prefix='.' + path.name + '-', delete=False) as stream:
                temp = Path(stream.name)
                cleanup.callback(temp.unlink, missing_ok=True)
                stream.write(data)
                stream.flush()
                os.fsync(stream.fileno())
            return temp

        before = {path: stage(path, path.read_bytes()) if path.exists() else None for path in contents}
        pending = {path: stage(path, data) for path, data in contents.items()}
        replaced = []
        try:
            for path, temp in pending.items():
                os.replace(temp, path)
                replaced.append(path)
        except OSError as error:
            for path in reversed(replaced):
                try:
                    if before[path] is None:
                        path.unlink()
                    else:
                        os.replace(before[path], path)
                except OSError as rollback_error:
                    error.add_note(f'Could not restore {path.name}: {rollback_error}')
            raise
    return catalog


def build(folder, version, *, program_update=None, runtime_patches=(), portable_variants=None,
          notes='', output='release-assets.json', target_manifest=None, mirror_bases=None,
          channel=None, channels_manifest=None, min_inplace_version='4.0.0',
          full_package_required=False, full_package_notice='', v2=None):
    folder = Path(folder).resolve()
    metadata = json.loads((ROOT / 'packaging/version.json').read_text(encoding='utf-8'))
    resolved_channel = _infer_channel(version, channel)
    result = {'version': version, 'channel': resolved_channel, 'release_notes': notes, **desktop_identity(metadata),
              'min_inplace_version': str(min_inplace_version or '4.0.0'),
              'target_runtime_sha256': digest(Path(target_manifest or ROOT / 'dependencies/manifest.json'))}
    if full_package_required:
        result['full_package_required'] = True
    if full_package_notice:
        result['full_package_notice'] = str(full_package_notice).strip()
    if mirror_bases is not None:
        result['mirror_bases'] = mirror_records(mirror_bases, base=True)
    if program_update is not None:
        result['program_update'] = program_update
    if runtime_patches:
        result['runtime_patches'] = list(runtime_patches)
    if portable_variants:
        result['portable_variants'] = portable_variants
    if v2 is not None:
        result['v2'] = v2
    verify_catalog_assets(result, folder, target_manifest=target_manifest)
    atomic_json(validate_destination(folder, output), result)
    if channels_manifest is not None:
        update_channels_manifest(
            channels_manifest,
            version=version,
            channel=resolved_channel,
            notes=notes,
            mirror_bases=result.get('mirror_bases'),
        )
    return result


def main(argv=None):
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument('folder', type=Path)
    cli.add_argument('--version', required=True)
    cli.add_argument('--channel', choices=('stable', 'beta'), help='Release channel; inferred from version suffix if omitted')
    cli.add_argument('--channels-manifest', type=Path, help='Optional static channels.json to create or update')
    cli.add_argument('--program', type=Path, help='Program update asset record in JSON')
    cli.add_argument('--runtime-patch', type=Path, action='append', default=[])
    cli.add_argument('--portable', nargs=2, metavar=('VARIANT', 'METADATA'), action='append', default=[])
    cli.add_argument('--derive-overlay-portable', nargs=3, metavar=('VARIANT', 'BASE_METADATA', 'BASE_VERSION'),
                     action='append', default=[],
                     help='Derive portable-metadata-<variant>.json reusing BASE_VERSION archives + --program overlay')
    cli.add_argument('--omit-portable-variants', action='store_true',
                     help='Omit portable_variants from release-assets.json to safely neutralize legacy beta.3/beta.4 broken migrators while VWA-Setup uses standalone portable-metadata-*.json')
    cli.add_argument('--full-package-required', action='store_true')
    cli.add_argument('--full-package-notice', default='')
    cli.add_argument('--v2-manifest', type=Path, help='Optional JSON object describing the Protocol v2 payload section')
    cli.add_argument('--mirror-bases', type=Path, help='JSON list of public mirror base routes')
    cli.add_argument('--stamp-mirrors', action='store_true', help='Stamp existing release metadata using --mirror-bases')
    cli.add_argument('--target-manifest', type=Path)
    cli.add_argument('--min-inplace-version', default='4.0.0')
    cli.add_argument('--notes', default='')
    cli.add_argument('--output', default='release-assets.json')
    args = cli.parse_args(argv)
    def load(path):
        return json.loads(Path(path).read_text(encoding='utf-8-sig'))
    if args.stamp_mirrors:
        if not args.mirror_bases or args.program or args.runtime_patch or args.portable:
            cli.error('--stamp-mirrors requires --mirror-bases and existing release metadata')
        result = stamp_mirrors(args.folder, args.version, load(args.mirror_bases), output=args.output,
                               channels_manifest=args.channels_manifest, channel=args.channel,
                               target_manifest=args.target_manifest)
        print(json.dumps(result, indent=2, ensure_ascii=False))
        return
    if args.derive_overlay_portable:
        if not args.program:
            cli.error('--derive-overlay-portable requires --program')
        prog_record = load(args.program)
        target_mirrors = load(args.mirror_bases) if args.mirror_bases else None
        derived_outputs = {}
        for variant, base_meta_path, base_ver in args.derive_overlay_portable:
            derived = derive_overlay_portable_metadata(
                load(base_meta_path),
                target_version=args.version,
                base_version=base_ver,
                program_update=prog_record,
                variant=variant,
                target_mirror_bases=target_mirrors,
            )
            out_path = validate_destination(args.folder, f'portable-metadata-{variant}.json')
            atomic_json(out_path, derived)
            derived_outputs[variant] = str(out_path)
        if not args.channels_manifest and not args.notes and args.output == 'release-assets.json' and not args.omit_portable_variants and not args.portable:
            print(json.dumps(derived_outputs, indent=2, ensure_ascii=False))
            return
    variants = {} if args.omit_portable_variants else dict((name, load(path)) for name, path in args.portable)
    if not args.omit_portable_variants and len(variants) != len(args.portable):
        cli.error('Each portable variant may be specified once.')
    result = build(args.folder, args.version, program_update=load(args.program) if args.program else None,
                   runtime_patches=[load(path) for path in args.runtime_patch],
                   portable_variants=variants or None, target_manifest=args.target_manifest, output=args.output,
                   mirror_bases=load(args.mirror_bases) if args.mirror_bases else None,
                   channel=args.channel, channels_manifest=args.channels_manifest,
                   notes=args.notes, min_inplace_version=args.min_inplace_version,
                   full_package_required=args.full_package_required,
                   full_package_notice=args.full_package_notice,
                   v2=load(args.v2_manifest) if args.v2_manifest else None)
    print(json.dumps(result, indent=2, ensure_ascii=False))


if __name__ == '__main__':
    main()
