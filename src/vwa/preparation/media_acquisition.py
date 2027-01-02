"""Media acquisition stages: metadata fetching, Bilibili/local download, and audio/cover decode."""
from __future__ import annotations

from collections.abc import Callable
import copy
import hashlib
import http.client
import json
from pathlib import Path
import re
import shutil
import ssl
import time
from typing import Any
import urllib.error
import urllib.parse

from vwa.app.common import (
    BV_PATTERN,
    app_path,
    atomic_json,
    clean_lyrics,
    extract_bv,
    file_hash,
    native_path,
)
from vwa.app.endpoints import BILIBILI, bilibili_video_url

HEADERS = {"User-Agent": "Mozilla/5.0", "Referer": BILIBILI.referer}
_URL_IN_ERROR = re.compile(r"https?://[^\s]+", re.I)
_SECRET_URL_FIELD = re.compile(r"(?i)\b(token|upsig|deadline|oi|os|sig)=([^&\s]+)")


def singer_candidate(description: str, title: str = "") -> str:
    lead = re.search(r"(?im)^\s*(?:歌|演唱|主唱|虚拟歌手|歌手|歌姬|vocal)\s*[:：]\s*(.+)$", description)
    if not lead:
        lead = re.search(r"(?m)^\s*原唱\s*[:：]\s*(.+)$", description)
    if not lead:
        lead = re.search(r"【([^】]+?)(?:原创|翻唱|翻调|[Cc]over)[^】]*】", title)
    harmony = re.search(r"(?m)^\s*和声\s*[:：]\s*(.+)$", description)
    return (
        (lead.group(1).strip() if lead else "[虚拟歌手待核对]")
        + (f"（和声：{harmony.group(1).strip()}）" if harmony else "")
    )


def prepare_metadata(
    job: Path,
    request: dict[str, Any],
    *,
    get_view_fn: Callable[[str, dict[str, Any]], dict[str, Any]],
) -> None:
    if request.get("source_kind") == "local":
        title = request["source_title"]
        atomic_json(
            job / "source-info.json",
            {
                "kind": "local",
                "bvid": None,
                "title": title,
                "desc": "",
                "owner": {"name": ""},
                **(
                    {
                        "source_provenance": request["source_provenance"],
                        "local_audio_sha256": request["local_audio_sha256"],
                    }
                    if request.get("source_provenance")
                    else {}
                ),
            },
        )
        atomic_json(job / "upstream-info.json", [])
        (job / "发布简介草稿.txt").write_text(
            f"本家：待填写（本地音乐导入）\n歌曲：{title}\n原作者 / 虚拟歌手：待填写\nSTAFF：待填写",
            encoding="utf-8",
        )
        (job / "参考歌词.txt").write_text(request["lyrics"], encoding="utf-8")
        (job / "歌词候选_需核对.txt").write_text("", encoding="utf-8")
        print(f"已准备本地音乐：{title}；本家与 STAFF 可在发布页手填。", flush=True)
        return

    data = get_view_fn(request["bv"], request.get("tools", {}))
    candidate = singer_candidate(data.get("desc") or "", data.get("title") or "")
    if not candidate.startswith("[虚拟歌手待核对]"):
        data["singer_candidate"] = candidate
    atomic_json(job / "source-info.json", data)
    (job / "原视频简介.txt").write_text(data.get("desc", ""), encoding="utf-8")
    linked = [x for x in dict.fromkeys(BV_PATTERN.findall(data.get("desc", ""))) if x != request["bv"]]
    upstream = []
    # Keep one-hop citations as citations: do not silently change the input.
    for bv in linked[:5]:
        try:
            detail = get_view_fn(bv, request.get("tools", {}))
            upstream.append(detail)
        except Exception as exc:
            upstream.append({"bvid": bv, "desc": "", "retrieval_error": str(exc)})
            print(f"来源 {bv} 的简介暂时读取失败，草稿中保留 BV 号。", flush=True)
    atomic_json(job / "upstream-info.json", upstream)
    description = [
        f"本家：{request['bv']}/@{data.get('owner', {}).get('name', '待填写')}/{singer_candidate(data.get('desc', ''), data.get('title', ''))}",
        f"本家视频：{data.get('title', '')}",
        request["url"],
        "",
        "本家简介及 STAFF（原文，发布前可编辑）：",
        data.get("desc", ""),
    ]
    for detail in upstream:
        description += [
            "",
            f"本家引用来源：{detail['bvid']}/@{detail.get('owner', {}).get('name', '待核对')}/{singer_candidate(detail.get('desc', ''), detail.get('title', ''))}",
            bilibili_video_url(detail["bvid"]),
            detail.get("desc", ""),
        ]
    (job / "发布简介草稿.txt").write_text("\n".join(description), encoding="utf-8")
    # Only labeled lyric sections qualify as candidates. They are never
    # automatically submitted without review, and empty input means ASR.
    candidate = ""
    marker = re.search(r"(?m)^\s*(?:歌词|Lyrics)\s*[:：]\s*", data.get("desc", ""), re.I)
    if marker:
        remaining = data["desc"][marker.end():]
        candidate = re.split(
            r"\n\s*\n|\n\s*(?:STAFF|作词|作曲|编曲|调教|混音|曲绘|PV)\s*[:：]",
            remaining,
            maxsplit=1,
            flags=re.I,
        )[0]
    (job / "歌词候选_需核对.txt").write_text(clean_lyrics(candidate), encoding="utf-8")
    (job / "参考歌词.txt").write_text(request["lyrics"], encoding="utf-8")
    print(f"已读取：{data['title']}，作者：{data['owner']['name']}。", flush=True)
    print(
        "简介未标出歌词；使用本地自动识别。" if not request["lyrics"] and not candidate else "已保存参考歌词或歌词候选。",
        flush=True,
    )


def _download_error_summary(error: object) -> str:
    """Keep diagnostics useful without exposing signed CDN URLs or query secrets."""
    text = _URL_IN_ERROR.sub("<redacted-url>", str(error).strip())
    text = _SECRET_URL_FIELD.sub(r"\1=<redacted>", text)
    text = re.sub(r"\s+", " ", text)
    return text[:320]


def _download_error_is_retryable(error: object) -> bool:
    text = str(error).casefold()
    permanent = (
        "unsupported url",
        "requested format is not available",
        "video unavailable",
        "video does not exist",
        "deleted video",
        "private video",
        "copyright",
    )
    return not any(marker in text for marker in permanent)


class BilibiliDownloadError(RuntimeError):
    """Bilibili CDN failure with safe, machine-readable recovery guidance."""

    def __init__(self, attempts: list[dict[str, Any]], cause: object) -> None:
        message = (
            f"B站媒体下载失败：已尝试 {len(attempts)} 条官方或备用 CDN 路由。"
            "请先重试准备阶段；若仍失败，请取得同一视频的 WAV 音频后改用本地音频导入。"
        )
        super().__init__(message)
        self.code = "bilibili_download_failed"
        self.component = "download"
        self.retryable = _download_error_is_retryable(cause)
        self.remediation = [
            "重新运行准备任务；下载器会刷新播放链接并再次尝试官方和备用 CDN。",
            "若提示登录、会员或地区限制，请刷新 B站登录，并确认视频能在浏览器中直接播放。",
            "若网络持续失败，请将同一视频的 WAV 音频放入 allowed_asset_roots，再改用本地音频准备；可用 source_url 保留未经验证的来源声明。",
        ]
        self.details = {
            "attempted_routes": attempts,
            "fallback_exhausted": True,
            "next_action": "retry_preparation",
            "local_import": {
                "supported": True,
                "instructions": [
                    "在“音乐来源”选择存在且非空的本地音频文件。",
                    "通过 source_url 保存调用方声明的原视频链接；系统不会自动验证音频同源。",
                ],
            },
            "last_error": _download_error_summary(cause),
        }


def _bilibili_cid(job: Path, request: dict[str, Any]) -> tuple[str, int]:
    try:
        info = json.loads((job / "source-info.json").read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise RuntimeError("B站媒体元数据缺少视频分P信息。") from error
    page_number = 1
    try:
        query = urllib.parse.parse_qs(urllib.parse.urlsplit(request.get("url") or "").query)
        raw_page = (query.get("p") or query.get("page") or [str(request.get("bilibili_page") or 1)])[-1]
        page_number = max(1, int(raw_page))
    except (TypeError, ValueError):
        page_number = 1
    pages = info.get("pages") if isinstance(info, dict) else None
    cid = info.get("cid") if isinstance(info, dict) else None
    if isinstance(pages, list) and 0 < page_number <= len(pages):
        page = pages[page_number - 1]
        if isinstance(page, dict):
            cid = page.get("cid") or cid
    try:
        cid = int(cid)
    except (TypeError, ValueError):
        cid = 0
    if cid <= 0:
        raise RuntimeError("B站媒体元数据缺少有效的 cid。")
    try:
        bvid = extract_bv(request.get("bv") or request.get("url") or "")
    except ValueError as error:
        raise RuntimeError("B站媒体地址缺少有效的 BV 号。") from error
    return bvid, cid


def _download_urls(value: Any) -> list[str]:
    result: list[str] = []
    pending = list(value) if isinstance(value, (list, tuple)) else [value]
    while pending:
        raw = pending.pop(0)
        if isinstance(raw, (list, tuple)):
            pending[:0] = raw
            continue
        if not isinstance(raw, str) or any(char in raw for char in "\r\n\x00"):
            continue
        url = "https:" + raw if raw.startswith("//") else raw
        parsed = urllib.parse.urlsplit(url)
        if parsed.scheme not in ("http", "https") or not parsed.hostname:
            continue
        if url not in result:
            result.append(url)
    return result


def _bilibili_mirror_variants(formats: list[dict[str, Any]], play_info: dict[str, Any]) -> list[list[dict[str, Any]]]:
    """Return base and corresponding backupUrl variants without changing yt-dlp."""
    lookup: dict[str, list[str]] = {}
    streams: list[dict[str, Any]] = []
    dash = play_info.get("dash") if isinstance(play_info, dict) else None
    if isinstance(dash, dict):
        for group in ("audio", "video"):
            rows = dash.get(group)
            if isinstance(rows, list):
                streams.extend(row for row in rows if isinstance(row, dict))
    durl = play_info.get("durl") if isinstance(play_info, dict) else None
    if isinstance(durl, list):
        streams.extend(row for row in durl if isinstance(row, dict))
    for row in streams:
        urls = _download_urls([
            row.get("baseUrl"),
            row.get("base_url"),
            row.get("url"),
            row.get("backupUrl"),
            row.get("backup_url"),
            row.get("backup_urls"),
        ])
        if not urls:
            continue
        for base in (row.get("baseUrl"), row.get("base_url"), row.get("url")):
            base_urls = _download_urls(base)
            if base_urls:
                lookup[base_urls[0]] = urls
    if not lookup:
        return [copy.deepcopy(formats)]
    route_count = 1
    for fmt in formats:
        route_count = max(route_count, len(lookup.get(fmt.get("url", ""), [])))
    variants: list[list[dict[str, Any]]] = []
    seen = set()
    for index in range(route_count):
        variant = []
        for fmt in formats:
            item = copy.deepcopy(fmt)
            candidates = lookup.get(fmt.get("url", ""), _download_urls(fmt.get("url")))
            if candidates:
                # Different streams may have different backup counts. Keep
                # the last available mirror instead of returning to a known
                # broken primary while trying another stream's later mirror.
                item["url"] = candidates[index] if index < len(candidates) else candidates[-1]
            fragments = item.get("fragments")
            if isinstance(fragments, list):
                for fragment in fragments:
                    if not isinstance(fragment, dict):
                        continue
                    fragment_candidates = lookup.get(fragment.get("url", ""), _download_urls(fragment.get("url")))
                    if fragment_candidates:
                        fragment["url"] = (
                            fragment_candidates[index] if index < len(fragment_candidates) else fragment_candidates[-1]
                        )
            variant.append(item)
        signature = tuple(
            (item.get("url"), tuple(fragment.get("url") for fragment in item.get("fragments") or []))
            for item in variant
        )
        if signature not in seen:
            variants.append(variant)
            seen.add(signature)
    return variants


def _bilibili_route_info(
    info: dict[str, Any],
    request: dict[str, Any],
    formats: list[dict[str, Any]],
) -> dict[str, Any]:
    """Build a fresh yt-dlp video result for one verified URL/format route."""
    source_url = request.get("url") or bilibili_video_url(str(request.get("bv")))
    headers = copy.deepcopy(info.get("http_headers") or {})
    headers.setdefault("Referer", source_url)
    result = {
        "_type": "video",
        "id": info.get("id") or request.get("bv"),
        "display_id": info.get("display_id") or info.get("id") or request.get("bv"),
        "title": info.get("title"),
        "duration": info.get("duration"),
        "webpage_url": info.get("webpage_url") or source_url,
        "original_url": info.get("original_url") or source_url,
        "extractor": info.get("extractor") or "BiliBili",
        "extractor_key": info.get("extractor_key") or "BiliBili",
        "http_headers": headers,
        "formats": copy.deepcopy(formats),
    }
    return {key: value for key, value in result.items() if value is not None}


def _download_attempt(
    index: int,
    transport: str,
    formats: list[dict[str, Any]] | None = None,
    error: object = None,
) -> dict[str, Any]:
    hosts: set[str] = set()
    for fmt in formats or []:
        if isinstance(fmt, dict) and fmt.get("url"):
            host = urllib.parse.urlsplit(fmt["url"]).hostname
            if host:
                hosts.add(host)
    row: dict[str, Any] = {
        "route": "baseUrl" if index == 0 else f"backupUrl[{index}]",
        "transport": transport,
        # These are candidates in the format set; yt-dlp may select only some.
        "candidate_servers": sorted(hosts),
        "result": "failed" if error is not None else "success",
    }
    if error is not None:
        row["error_type"] = type(error).__name__
        row["error"] = _download_error_summary(error)
    return row


def bilibili_download_with_fallback(
    job: Path,
    request: dict[str, Any],
    options: dict[str, Any],
    cookies: Any,
    source: Path,
    first_error: Exception,
    *,
    retry_media_fn: Callable[..., tuple[dict[str, Any], list[dict[str, Any]]]],
    cancel: Callable[[Path], Any],
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Refresh Bilibili formats and retry base/backup CDNs without accepting bad output."""
    import yt_dlp
    from vwa.preparation.bilibili_session import configure_downloader

    attempts = [_download_attempt(0, "standard", error=first_error)]
    source_url = request["url"]
    metadata = None
    play_info = None
    formats = None
    try:
        with yt_dlp.YoutubeDL(options) as downloader:
            if cookies:
                configure_downloader(downloader, cookies)
            metadata = downloader.extract_info(source_url, download=False)
            if isinstance(metadata, dict) and metadata.get("_type") not in (None, "video"):
                entries = metadata.get("entries") or []
                if len(entries) == 1 and isinstance(entries[0], dict):
                    metadata = entries[0]
            try:
                play_info, formats = retry_media_fn(downloader, job, request)
            except InterruptedError:
                raise
            except Exception as error:
                attempts.append(_download_attempt(0, "playback-refresh", error=error))
    except InterruptedError:
        raise
    except Exception as error:
        attempts.append(_download_attempt(0, "metadata-refresh", error=error))

    if not isinstance(metadata, dict):
        metadata = {"id": request.get("bv"), "title": request.get("bv"), "http_headers": {}}
    if not formats:
        formats = [fmt for fmt in metadata.get("formats", []) if isinstance(fmt, dict)]
    if not formats:
        raise BilibiliDownloadError(attempts, first_error)

    variants = _bilibili_mirror_variants(formats, play_info or {})
    last_error: Exception = first_error
    for transport in ("standard", "chunked"):
        for index, route_formats in enumerate(variants):
            cancel(job)
            source.unlink(missing_ok=True)
            retry_options = dict(options)
            if transport == "chunked":
                retry_options["http_chunk_size"] = 4 * 1024**2
                retry_options["http_headers"] = {"Connection": "close"}
            try:
                with yt_dlp.YoutubeDL(retry_options) as downloader:
                    if cookies:
                        configure_downloader(downloader, cookies)
                    info = downloader.process_ie_result(
                        _bilibili_route_info(metadata, request, route_formats), download=True
                    )
                if not source.is_file() or source.stat().st_size < 1024:
                    source.unlink(missing_ok=True)
                    raise RuntimeError("没有得到完整的 source.mp4。")
                attempts.append(_download_attempt(index, transport, route_formats))
                print(f'B站媒体已通过 {attempts[-1]["route"]}（{transport}）下载。', flush=True)
                return info, attempts
            except InterruptedError:
                raise
            except Exception as error:
                last_error = error
                attempts.append(_download_attempt(index, transport, route_formats, error))
    raise BilibiliDownloadError(attempts, last_error)


def download_media(
    job: Path,
    request: dict[str, Any],
    *,
    resolve_tools_fn: Callable[[dict[str, Any]], dict[str, Any]],
    retry_media_fn: Callable[..., tuple[dict[str, Any], list[dict[str, Any]]]],
    cancel: Callable[[Path], Any],
) -> None:
    if request.get("source_kind") == "local":
        source = Path(native_path(app_path(request["source_audio"])))
        if not source.is_file():
            raise FileNotFoundError("本地音乐文件已移动，请重新选择文件。")
        target = Path(native_path(job / request["input_file"]))
        target.parent.mkdir(exist_ok=True)
        temporary = target.with_name(target.name + ".part")
        before = source.stat()
        digest = hashlib.sha256()
        try:
            for copy_attempt in range(2):
                digest = hashlib.sha256()
                with source.open("rb") as reader, temporary.open("wb") as writer:
                    for block in iter(lambda: reader.read(4 * 1024**2), b""):
                        cancel(job)
                        digest.update(block)
                        writer.write(block)
                after = source.stat()
                if before.st_size == after.st_size and temporary.stat().st_size == before.st_size:
                    break
                if copy_attempt == 0:
                    before = after
                    time.sleep(0.1)
                    continue
                raise ValueError("音乐文件在导入时大小发生变化，请等待文件写入完成后重试。")
            if request.get("local_audio_sha256") and digest.hexdigest() != request["local_audio_sha256"]:
                raise ValueError("本地音乐与计划摘要不一致，请重新生成准备计划。")
            temporary.replace(target)
        except BaseException:
            temporary.unlink(missing_ok=True)
            raise
        atomic_json(
            job / "import-report.json",
            {"kind": "local", "file": request["input_file"], "bytes": before.st_size, "sha256": digest.hexdigest()},
        )
        print("已保存本地音乐副本；原文件保持不变。", flush=True)
        return

    import yt_dlp
    from vwa.preparation.bilibili_session import (
        bilibili_proxy_policy,
        configure_downloader,
        download_cookies,
        task_options as download_options,
        verify_login,
    )

    settings = download_options(request.get("tools", {}))
    cookies = download_cookies(settings)
    if cookies:
        try:
            verify_login(cookies, settings["timeout"])
        except (urllib.error.URLError, TimeoutError, ConnectionError, OSError) as exc:
            print(
                f"提示：B站登录状态校验遇到临时网络波动（{type(exc).__name__}），将继续使用已保存的登录信息尝试下载。",
                flush=True,
            )
    source = job / "video/source.mp4"
    report_path = job / "download-report.json"
    if source.is_file():
        try:
            old = json.loads(report_path.read_text(encoding="utf-8"))
            if old.get("sha256") == file_hash(source) and bool(old.get("authenticated", False)) == settings["use_login"]:
                print("原视频已校验，可以继续使用。", flush=True)
                return
        except (OSError, ValueError):
            pass
        # Called only for a new/interrupted/invalidated download stage. Detach a
        # stale final snapshot so yt-dlp cannot silently accept it with no-overwrite.
        source.unlink()
    last = [0.0]

    def progress(info: dict[str, Any]) -> None:
        cancel(job)
        now = time.monotonic()
        if info["status"] == "finished":
            print("一个媒体轨下载完成。", flush=True)
        elif now - last[0] > 5:
            last[0] = now
            total = info.get("total_bytes") or info.get("total_bytes_estimate") or 0
            current = info.get("downloaded_bytes", 0)
            from vwa.state.progress_state import publish

            speed = info.get("speed") or 0
            publish(
                job,
                "download",
                "下载媒体轨",
                current,
                total,
                speed=speed,
                downloaded=current,
                bytes_total=total,
                eta=info.get("eta"),
            )
            print(
                f"下载进度：{current / 1048576:.1f} MB" + (f" / {total / 1048576:.1f} MB" if total else ""),
                flush=True,
            )

    _allow_proxy, ytdlp_proxy = bilibili_proxy_policy(request.get("tools", {}))
    options: dict[str, Any] = {
        "noplaylist": True,
        "cachedir": False,
        "quiet": True,
        "noprogress": True,
        "format": "bestvideo[ext=mp4][vcodec^=avc1]+bestaudio[ext=m4a]/bestvideo[ext=mp4]+bestaudio/best[ext=mp4]/best",
        "outtmpl": str(job / "video/source.%(ext)s"),
        "merge_output_format": "mp4",
        "ffmpeg_location": resolve_tools_fn(request["tools"])["ffmpeg"],
        "progress_hooks": [progress],
        "socket_timeout": settings["timeout"],
        "retries": settings["retries"],
        "fragment_retries": settings["retries"],
        "overwrites": False,
    }
    if ytdlp_proxy is not None:
        options["proxy"] = ytdlp_proxy
    (job / "video").mkdir(exist_ok=True)
    attempts = []
    used_fallback = False
    try:
        with yt_dlp.YoutubeDL(options) as downloader:
            if cookies:
                configure_downloader(downloader, cookies)
            info = downloader.extract_info(request["url"], download=True)
        attempts.append(_download_attempt(0, "standard", info.get("requested_formats") or [info]))
    except InterruptedError:
        raise
    except Exception as first_error:
        print("官方 CDN 下载失败，正在刷新播放信息并切换备用 CDN。", flush=True)
        info, attempts = bilibili_download_with_fallback(
            job,
            request,
            options,
            cookies,
            source,
            first_error,
            retry_media_fn=retry_media_fn,
            cancel=cancel,
        )
        used_fallback = True

    selected = [
        {k: item.get(k) for k in ("format_id", "width", "height", "vcodec", "acodec", "abr")}
        for item in info.get("requested_formats", [info])
    ]
    if not source.is_file() or source.stat().st_size < 1024:
        raise RuntimeError("没有得到完整的 source.mp4。")
    atomic_json(
        report_path,
        {
            "title": info.get("title"),
            "duration": info.get("duration"),
            "formats": selected,
            "sha256": file_hash(source),
            "authenticated": bool(cookies),
            "used_fallback": used_fallback,
            "download_attempts": attempts,
        },
    )
    print("原视频下载完成。", flush=True)


def extract_audio_and_cover(
    job: Path,
    request: dict[str, Any],
    *,
    resolve_tools_fn: Callable[[dict[str, Any]], dict[str, Any]],
    run_process_fn: Callable[..., Any],
    check_audio_fn: Callable[..., Any],
) -> None:
    (job / "audio").mkdir(exist_ok=True)
    ffmpeg = resolve_tools_fn(request["tools"])["ffmpeg"]
    local = request.get("source_kind") == "local"
    source = str(job / (request["input_file"] if local else "video/source.mp4"))
    # Earlier development jobs shared source WAVs via hard links. Detach
    # this job's old output before ffmpeg opens it for rewriting.
    (job / "audio/source.wav").unlink(missing_ok=True)
    run_process_fn(
        [
            ffmpeg, "-hide_banner", "-loglevel", "error", "-y", "-i", source,
            "-map", "0:a:0", "-vn", "-ar", "44100", "-ac", "2", "-c:a", "pcm_f32le",
            str(job / "audio/source.wav"),
        ],
        job,
        "extract_audio",
    )
    info = check_audio_fn(job / "audio/source.wav")
    if local:
        atomic_json(
            job / "audio-info.json",
            {
                "sample_rate": info.samplerate,
                "samples": info.frames,
                "duration": info.duration,
                "source_kind": "local",
                "cover_kind": None,
            },
        )
        print(f"已解码完整本地音乐：{info.duration:.3f} 秒，44100Hz 双声道浮点 WAV。", flush=True)
        return

    from vwa.delivery.cover_art import job_cover

    try:
        image, art = job_cover(job)
    except (urllib.error.URLError, TimeoutError, ConnectionError, http.client.HTTPException, ssl.SSLError) as exc:
        # The full PCM is verified. Artwork is fetched independently at delivery.
        atomic_json(
            job / "audio-info.json",
            {
                "sample_rate": info.samplerate,
                "samples": info.frames,
                "duration": info.duration,
                "cover_kind": "deferred",
            },
        )
        print(f"原封面暂不可用（{type(exc).__name__}），已保留完整音频，继续准备。", flush=True)
        return
    if image.read_bytes().startswith(b"\xff\xd8\xff"):
        shutil.copy2(image, job / "cover.jpg")
    else:
        run_process_fn(
            [ffmpeg, "-hide_banner", "-loglevel", "error", "-y", "-i", str(image), "-frames:v", "1", "-q:v", "2", str(job / "cover.jpg")],
            job,
            "cover",
        )
    atomic_json(
        job / "audio-info.json",
        {
            "sample_rate": info.samplerate,
            "samples": info.frames,
            "duration": info.duration,
            "cover_kind": "original",
            "cover_url": art["url"],
        },
    )
    print(f"已提取完整音频：{info.duration:.3f} 秒；已保存本家原始封面。", flush=True)
