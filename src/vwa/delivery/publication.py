"""Create immutable, editable publication bundles from finished videos."""
if __package__ in (None, ""):
    import sys
    from pathlib import Path

    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import argparse
import datetime as dt
import json
import math
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

from uuid import uuid4

from vwa.app.vwa_io import replace_file, resilient_tempdir
from vwa.app.common import DATA_ROOT, atomic_json, file_hash, load_config, app_path

XIAOHONGSHU = 'xiaohongshu'
XIAOHONGSHU_CREATOR_URL = 'https://creator.xiaohongshu.com/'
PUBLICATION_LIMITS = {'bilibili': (80, 2000), XIAOHONGSHU: (20, 1000)}
AI_REQUIRED = '请先确认小红书笔记是否包含 AI 生成或合成内容。'
AI_PLATFORM_HINT = '含 AI 内容：请在小红书发布页使用“笔记内容声明”，选择“笔记含 AI 合成内容”。'


def clean_path(value):
    return app_path(value)


class SourceInfoError(ValueError):
    """A missing or unreadable publication source that can be selected again."""


def read_source_info(job):
    if job is None or not str(job).strip().strip('"').strip():
        raise SourceInfoError("请先选择来源任务，或读取本家 BV 资料。")
    job = clean_path(job)
    path = job / "source-info.json"
    if not path.is_file():
        raise SourceInfoError("来源任务资料不存在，可能已移动或清理。请重新选择任务，或读取本家 BV 资料。")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise SourceInfoError("来源资料无法读取。请重新选择来源任务，或重新读取本家 BV 资料。") from exc
    if not isinstance(data, dict) or not isinstance(data.get("title"), str):
        raise SourceInfoError("来源资料格式不完整。请重新选择来源任务，或重新读取本家 BV 资料。")
    if "owner" in data and not isinstance(data["owner"], dict):
        raise SourceInfoError("来源资料格式不完整。请重新选择来源任务，或重新读取本家 BV 资料。")
    return data


from vwa.formats.project_io import inspect_video


def extract_cover(video, destination, seconds, ffmpeg=None, *, require_audio=False):
    video = clean_path(video)
    info = inspect_video(video, ffmpeg, require_audio=require_audio)
    duration = float(info["duration"])
    raw_seconds = float(seconds)
    if not math.isfinite(raw_seconds):
        raw_seconds = 0.0
    clamped = min(max(0.0, raw_seconds), max(0.0, duration - 0.05))
    destination = Path(destination)
    destination.parent.mkdir(parents=True, exist_ok=True)
    pending = destination.with_name(f".{destination.stem}.{uuid4().hex[:8]}.pending.jpg")
    result = subprocess.run([ffmpeg or load_config()["ffmpeg"], "-hide_banner", "-loglevel", "error", "-y",
                             "-ss", str(clamped), "-i", str(video), "-map", "0:v:0",
                             "-frames:v", "1", "-q:v", "2", str(pending)],
                            capture_output=True, encoding="utf-8", errors="replace",
                            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0), timeout=90)
    if result.returncode or not pending.is_file() or pending.stat().st_size < 100:
        pending.unlink(missing_ok=True)
        raise RuntimeError("封面截取失败：" + result.stderr[-800:])
    replace_file(pending, destination)
    return {"source": str(video), "seconds": clamped, "sha256": file_hash(destination)}


def source_draft(job):
    read_source_info(job)
    job = clean_path(job)
    path = job / "发布简介草稿.txt"
    if not path.is_file():
        raise SourceInfoError("这个来源任务缺少简介草稿。请重新选择已读取资料的任务，或重新读取本家 BV 资料。")
    try:
        return path.read_text(encoding="utf-8-sig")
    except (OSError, ValueError) as exc:
        raise SourceInfoError("来源简介无法读取。请重新选择来源任务，或重新读取本家 BV 资料。") from exc


def cached_source_info(job):
    try:
        return read_source_info(job)
    except (OSError, ValueError):
        return {}


def get_bilibili_reference(bv, job='', saved=None):
    info = saved if isinstance(saved, dict) and saved.get('bvid') == bv else {}
    if not info and job:
        cached = cached_source_info(job)
        if cached.get('bvid') == bv:
            info = cached
    if not info:
        from vwa.preparation.bilibili_session import fetch_view
        info = fetch_view(bv, {'use_login': False})
    if info.get('bvid') != bv or not isinstance(info.get('title'), str):
        raise ValueError('本家资料不完整，请核对 BV 号。')
    owner = info.get('owner')
    return {'bvid': bv, 'title': info['title'], 'desc': str(info.get('desc') or ''),
            'owner': {'name': str(owner.get('name') or '')} if isinstance(owner, dict) else {'name': ''},
            'pic': str(info.get('pic') or '')}


def reference_text(info):
    return '\n'.join(filter(None, (
        f"本家视频：{info['title']}",
        f"原 UP：{info['owner']['name']}" if info['owner']['name'] else '',
        f"https://www.bilibili.com/video/{info['bvid']}/",
        f"本家简介：\n{info['desc']}" if info['desc'] else '',
    )))


DELIVERY_TITLE_LIMITS = {'bilibili': 80, 'xiaohongshu': 20, 'general': 120}


def publication_text(draft):
    title = str(draft.get('title') or '').strip()
    description = str(draft.get('description') or '').strip()
    if draft.get('ai_declaration'):
        description = '\n\n'.join(filter(None, (description, '本作品包含 AI 合成歌声。')))
    tags = [str(tag).strip() for tag in (draft.get('tags') or ()) if str(tag).strip()]
    tag_line = (' '.join(f'#{tag}' for tag in tags) if draft.get('platform') == 'xiaohongshu'
                else '、'.join(tags))
    return '\n\n'.join(filter(None, (title, description, tag_line)))


def pack_warnings(draft):
    """Return non-blocking inline warnings for publishing metadata and missing stale paths."""
    warnings = []
    title = str(draft.get('title') or '').strip()
    platform = draft.get('platform') or 'bilibili'
    limit = DELIVERY_TITLE_LIMITS.get(platform, 80)
    if title and len(title) > limit:
        warnings.append(f'作品标题超过当前平台建议的 {limit} 字上限，仍可打包并在平台页微调。')
    video = str(draft.get('last_mp4_path') or '').strip()
    cover = str(draft.get('cover_path') or '').strip()
    if video and not Path(video).is_file():
        warnings.append('原记录的成品视频已移动或删除，打包时将跳过该视频。')
    if cover and not Path(cover).is_file():
        warnings.append('原记录的封面已移动或删除，打包时将跳过该封面。')
    return warnings


def pack_blocker(draft):
    title = str(draft.get('title') or '').strip()
    description = str(draft.get('description') or '').strip()
    tags = [str(tag).strip() for tag in (draft.get('tags') or ()) if str(tag).strip()]
    video = str(draft.get('last_mp4_path') or '').strip()
    cover = str(draft.get('cover_path') or '').strip()
    has_video = bool(video and Path(video).is_file())
    has_cover = bool(cover and Path(cover).is_file())
    if not (has_video or has_cover or title or description or tags):
        return '请先导出成品视频、选择封面或填写任意文案后再生成发布包。'
    return ''


def _stage_video_file(source: Path, destination: Path) -> None:
    """Prefer same-volume hardlink to avoid duplicating multi-GB MP4s; fall back to copy2."""
    try:
        os.link(source, destination)
    except OSError:
        shutil.copy2(source, destination)


def build_pack(job, draft, stop):
    if reason := pack_blocker(draft):
        raise ValueError(reason)
    raw_video = str(draft.get('last_mp4_path') or '').strip()
    raw_cover = str(draft.get('cover_path') or '').strip()
    video = Path(raw_video) if raw_video and Path(raw_video).is_file() else None
    cover = Path(raw_cover) if raw_cover and Path(raw_cover).is_file() else None
    platform = draft.get('platform') or 'bilibili'
    if stop.is_set():
        raise InterruptedError
    if job and Path(job).is_dir():
        parent = Path(job)
    elif video is not None:
        parent = video.parent
    elif cover is not None:
        parent = cover.parent
    else:
        parent = DATA_ROOT / 'publish-packages'
    parent.mkdir(parents=True, exist_ok=True)
    bundle = parent / '交付发布包'
    if bundle.exists():
        bundle = parent / f'交付发布包-{uuid4().hex[:8]}'
    with resilient_tempdir(parent, '.delivery-') as staging:
        contents = staging / 'pack'
        contents.mkdir()
        if video is not None:
            _stage_video_file(video, contents / video.name)
        image = None
        if cover is not None:
            image = contents / ('cover' + cover.suffix.lower())
            shutil.copy2(cover, image)
        elif video is not None:
            image = contents / 'cover.jpg'
            extract_cover(video, image, 0, require_audio=False)
        if image is not None and platform == 'bilibili':
            prepare_bilibili_covers(contents, image=image, named_variants=True)
        (contents / '发布文案.txt').write_text(publication_text(draft) + '\n', encoding='utf-8-sig')
        if stop.is_set():
            raise InterruptedError
        contents.rename(bundle)
    return bundle


def validate_content(content, platform, *, require_ai=False):
    if platform not in PUBLICATION_LIMITS:
        raise ValueError("未知发布平台。")
    if not isinstance(content, dict):
        raise ValueError("发布内容格式无效。")
    warnings = []
    title = str(content.get("title") or "")
    description = str(content.get("description") or "")
    if not title.strip():
        warnings.append("发布标题为空，建议在平台发布前补充标题。")
    if not description.strip():
        warnings.append("发布简介为空，建议保留本家与 STAFF 信息。")
    # Advisory platform length hints; never truncate or block packaging.
    limits = PUBLICATION_LIMITS[platform]
    for label, text, limit in (("标题", title, limits[0]), ("简介", description, limits[1])):
        if len(text) > limit:
            warnings.append(f"{platform} {label}超过平台建议的 {limit} 字上限，请在平台发布页确认。")
    if platform == XIAOHONGSHU and (require_ai or 'ai_generated' in content):
        if type(content.get('ai_generated')) is not bool:
            raise ValueError(AI_REQUIRED)
    return warnings


def prepare_bilibili_covers(bundle, *, image=None, named_variants=False):
    """Keep the source JPEG and fit it into each required ratio without cropping."""
    bundle = Path(bundle)
    image = bundle / "cover.jpg" if image is None else Path(image)
    probe = subprocess.run([load_config()["ffmpeg"], "-hide_banner", "-i", str(image)],
                           capture_output=True, encoding="utf-8", errors="replace", timeout=30,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    size = re.search(r"Video:.*?\b(\d{2,5})x(\d{2,5})\b", probe.stderr)
    if not size:
        raise ValueError("无法读取封面尺寸。")
    width, height = map(int, size.groups())
    variants = {"policy": "contain"}
    for ratio, w, h, filename in (("4:3", 1440, 1080, "cover-bilibili-4-3.jpg"),
                                  ("16:9", 1920, 1080, "cover-bilibili-16-9.jpg")):
        if not named_variants and width * h == height * w:
            destination, actual_w, actual_h = image, width, height
        else:
            destination, actual_w, actual_h = bundle / filename, w, h
            result = subprocess.run([load_config()["ffmpeg"], "-hide_banner", "-loglevel", "error", "-y",
                                     "-i", str(image), "-vf",
                                     f"scale={w}:{h}:force_original_aspect_ratio=decrease:force_divisible_by=2,"
                                     f"pad={w}:{h}:(ow-iw)/2:(oh-ih)/2:color=black,setsar=1",
                                     "-frames:v", "1", "-q:v", "2", str(destination)],
                                    capture_output=True, timeout=60,
                                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            if result.returncode or not destination.is_file():
                raise ValueError("封面补边生成失败。")
        variants[ratio] = {"file": destination.name, "sha256": file_hash(destination),
                           "width": actual_w, "height": actual_h}
    return variants


def prepare(job, video, content, cover_seconds=20, cover_file=None, parent=None, cover_mode="original",
            *, expected_video=None, check=None, register=True):
    """Snapshot only deliberate inputs; finished video stays in its location."""
    warnings = []
    job = clean_path(job)
    request_path = job / "request.json"
    if request_path.is_file():
        request = json.loads(request_path.read_text(encoding="utf-8"))
    else:
        request = {}
    raw_bv = request.get('bv')
    # A local source has no BV. Keep that absence explicit in the manifest
    # instead of turning it into an empty string that looks like a blank ID.
    bv = raw_bv if isinstance(raw_bv, str) and raw_bv.strip() else None
    try:
        if expected_video is None or bv:
            source_draft(job)
    except SourceInfoError as exc:
        warnings.append(str(exc))

    def cancelled():
        if check and check():
            raise InterruptedError('已取消准备发布资料。')

    cancelled()
    if not content:
        raise ValueError("至少选择一个发布平台。")
    for platform, fields in content.items():
        warnings.extend(validate_content(fields, platform, require_ai=True))
    info = inspect_video(video, require_audio=False)
    stamp = dt.datetime.now(dt.timezone(dt.timedelta(hours=8))).strftime("%Y%m%d-%H%M%S-%f")
    prefix = bv if isinstance(bv, str) and re.fullmatch(r'BV[0-9a-zA-Z]{10}', bv) else 'Local'
    bundle = Path(parent or DATA_ROOT / "publish-packages") / f"{prefix}_{stamp}"
    bundle.mkdir(parents=True)
    try:
        if cover_file or cover_mode == "original":
            art = None
            if cover_file:
                image = clean_path(cover_file)
            elif expected_video is not None:
                from vwa.delivery.cover_art import cached_cover
                found = cached_cover(read_source_info(job), job)
                if found is None:
                    raise ValueError('任务中的本家原封面已失效，请改用成品截图或选择图片。')
                image, art = found
            else:
                from vwa.delivery.cover_art import job_cover
                image, art = job_cover(job)
            if not image.is_file():
                raise ValueError("找不到选择的封面图片。")
            if image.suffix.lower() not in (".jpg", ".jpeg", ".png", ".webp", ".bmp"):
                raise ValueError("请选择 JPG、PNG、WebP 或 BMP 封面。")
            destination = bundle / "cover.jpg"
            raw_jpeg = image.read_bytes().startswith(b"\xff\xd8\xff")
            argv = [load_config()["ffmpeg"], "-hide_banner", "-loglevel", "error", "-y", "-i", str(image), "-frames:v", "1"]
            result = subprocess.run(argv + (["-f", "null", "-"] if raw_jpeg else ["-q:v", "2", str(destination)]),
                                    capture_output=True, timeout=60, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            if raw_jpeg and result.returncode == 0:
                shutil.copy2(image, destination)
            if result.returncode or not (bundle / "cover.jpg").is_file():
                raise ValueError("封面图片无法读取。")
            if expected_video is not None and art and file_hash(image, check=check) != art['sha256']:
                raise ValueError('本家原封面在生成期间已变化，请重新选择。')
            cover = {"kind": "original" if art else "custom", "source": str(image), "seconds": None,
                     "url": art["url"] if art else None, "sha256": file_hash(destination)}
        elif cover_mode in ("frame", "original-frame"):
            use_source = cover_mode == 'original-frame' or expected_video is None
            original = job / "video/source.mp4" if use_source else Path(info['path'])
            if not original.is_file():
                raise ValueError("任务中没有原视频；请先完成下载，或选择封面图片。")
            cover = extract_cover(original, bundle / "cover.jpg", cover_seconds, require_audio=False)
            cover["kind"] = "frame"
            cover["frame_source"] = 'original' if use_source else 'finished'
        else:
            raise ValueError("未知封面来源。")
        cancelled()
        for name in ("source-info.json", "upstream-info.json", "发布简介草稿.txt"):
            path = job / name
            if path.exists():
                shutil.copy2(path, bundle / name)
        platform_covers = {"bilibili": prepare_bilibili_covers(bundle)} if "bilibili" in content else {}
        manifest = {"version": 2, "state": "prepared", "source_job": str(job), "source_bv": bv,
                    "video": {**info, "sha256": file_hash(info["path"], check=check)}, "cover": cover,
                    "platform_covers": platform_covers,
                    "content": content, "created_at": stamp, "final_publish": "human_only"}
        if warnings:
            manifest["warnings"] = warnings
        atomic_json(bundle / "manifest.json", manifest)
        for platform, fields in content.items():
            (bundle / (platform + "_标题.txt")).write_text(str(fields.get("title") or ""), encoding="utf-8")
            (bundle / (platform + "_简介.txt")).write_text(str(fields.get("description") or ""), encoding="utf-8")
        checklist = (
            f"成品：{info['path']}\n本家：{request.get('bv') or '待填写（本地音乐）'}\n时长：{info['duration']:.2f} 秒\n"
            f"封面来源：{ {'original':'本家原始封面','frame':'视频画面截图','custom':'手选图片'}[cover['kind']] }。\n"
            "标题与简介使用你在助手中填写的版本。\n"
        )
        if 'bilibili' in content:
            checklist += (
                "\nB站：封面按4:3、16:9分别适配，比例不同时补黑边，保留完整原图。\n"
                "上传后请在网页核对封面、分区、标签、原创/转载及其他必填项，再手动发布。\n"
            )
        if XIAOHONGSHU in content:
            ai_generated = content[XIAOHONGSHU]['ai_generated']
            checklist += (
                "\n小红书：请在官方网页或 App 手动上传成品和 cover.jpg，并粘贴标题与正文。\n"
                f"创作中心：{XIAOHONGSHU_CREATOR_URL}\n"
                f"AI 生成或合成内容（本地选择）：{'含有' if ai_generated else '不含'}。\n"
                + (AI_PLATFORM_HINT + '\n' if ai_generated else '若编辑后加入 AI 生成或合成内容，请在平台更新声明。\n')
                + "本地选择不会替你设置平台声明。发布前请核对原创/转载、署名与授权。\n"
            )
        (bundle / "发布前核对.txt").write_text(checklist, encoding="utf-8")
        # Only unchanged generated files can later be offered for cleanup.
        # Edited drafts, unknown files and legacy bundles remain protected.
        atomic_json(bundle / 'cleanup-inventory.json', {'version':1,'kind':'publication-generated',
            'entries':[{'file':path.name,'bytes':path.stat().st_size,'sha256':file_hash(path)}
                       for path in sorted(bundle.iterdir()) if path.is_file()]})
        cancelled()
        if not register:
            return bundle.resolve()
        from vwa.state.task_contract import register_publication
        if expected_video is None and check is None:
            register_publication(job, bundle)
        else:
            register_publication(job, bundle, expected_video=expected_video, check=check)
        return bundle.resolve()
    except Exception:
        # Preserve diagnostics without presenting an incomplete bundle as ready.
        atomic_json(bundle / "status.json", {"state": "prepare_failed"})
        raise


def load_bundle(bundle, platform, verify_hash=True, *, require_ai=False):
    bundle = clean_path(bundle)
    data = json.loads((bundle / "manifest.json").read_text(encoding="utf-8"))
    warnings = list(data.get("warnings") or [])
    warnings.extend(validate_content(data["content"].get(platform, {}), platform, require_ai=require_ai))
    video = clean_path(data["video"]["path"])
    cover = bundle / "cover.jpg"
    if not video.is_file() or not cover.is_file():
        raise ValueError("视频或封面已经移动，请重新准备发布包。")
    if verify_hash:
        if file_hash(video) != data["video"].get("sha256"):
            warnings.append("成品视频已在磁盘修改，请发布前确认最新成片。")
        if file_hash(cover) != data["cover"].get("sha256"):
            warnings.append("封面已在磁盘修改，将使用当前编辑后的封面。")
    variants = data.get("platform_covers", {}).get(platform, {})
    for ratio in ("4:3", "16:9"):
        if ratio not in variants:
            continue
        asset = variants[ratio]
        if Path(asset["file"]).name != asset["file"]:
            raise ValueError("发布包封面文件路径无效。")
        path = bundle / asset["file"]
        if not path.is_file():
            raise ValueError("平台封面已移动，请重新准备发布包。")
        if verify_hash and file_hash(path) != asset.get("sha256"):
            warnings.append(f"平台封面 {asset['file']} 已在磁盘修改，将使用当前版本。")
    if warnings:
        data["warnings"] = warnings
    return data


def publication_file_stamp(path):
    info = Path(path).stat()
    return info.st_dev, info.st_ino, info.st_mtime_ns, info.st_ctime_ns, info.st_size


def main():
    parser = argparse.ArgumentParser(description="从成品和原视频制作发布资料包")
    parser.add_argument("--job", required=True)
    parser.add_argument("--video", required=True)
    parser.add_argument("--content-json", required=True, help="各平台 title/description JSON 文件")
    parser.add_argument("--cover-seconds", type=float, default=20)
    parser.add_argument("--cover-file")
    parser.add_argument("--cover-mode", choices=("original", "frame"), default="original")
    args = parser.parse_args()
    content = json.loads(Path(args.content_json).read_text(encoding="utf-8-sig"))
    print(prepare(args.job, args.video, content, args.cover_seconds, args.cover_file, cover_mode=args.cover_mode), flush=True)


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    main()
