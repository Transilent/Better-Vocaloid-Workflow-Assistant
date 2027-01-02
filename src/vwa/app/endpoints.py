"""Single source of truth for external HTTPS service endpoints.

Pure-stdlib leaf module with zero Qt, heavy scientific, or intra-VWA imports.
Inbound URL-matching regexes and localhost bridge addresses stay with their
respective parsers/servers; all outbound external service URLs live here.
"""
from __future__ import annotations

from dataclasses import dataclass, fields


GITHUB_REPO = 'Transilent/Better-Vocaloid-Workflow-Assistant'
CHANNELS_TAG = 'channels'
CHANNELS_NAME = 'channels.json'
MODELSCOPE_MIRROR_DATASET = 'Transilent/vwa-release-mirror'
HF_MIRROR_HOST = 'hf-mirror.com'

_GITHUB_REPO_URL = f'https://github.com/{GITHUB_REPO}'
_GITHUB_RELEASES_URL = f'{_GITHUB_REPO_URL}/releases'
_MODELSCOPE_MIRROR_BASE = f'https://www.modelscope.cn/datasets/{MODELSCOPE_MIRROR_DATASET}'
_FOXJOY_MIRROR_BASE = (
    f'{_MODELSCOPE_MIRROR_BASE}/resolve/'
    '6b98eb7f4fdebbe4e04f18cbcefe14083286fd22/components/models/'
)
_FOXJOY_UPSTREAM_BASE = (
    'https://modelscope.cn/models/pengzhendong/uvr-mdx-net/resolve/'
    'a08e65a10d6e95e75d24cc72d4693a3cfbc2822f/'
)
_JIZURA_ARCHIVE_URL = (
    f'{_MODELSCOPE_MIRROR_BASE}/resolve/'
    'cc803b04207598933851e135d77378077c28f431/components/jizura-pv/'
    'dca14f434439929f5690118054571dd0e0479c1cf8ea2366a355a5b6181f47fb/'
    'jizura-pv-0.14.0.zip'
)


@dataclass(frozen=True)
class GithubEndpoints:
    repo_url: str = _GITHUB_REPO_URL
    releases_url: str = _GITHUB_RELEASES_URL
    releases_api_url: str = f'https://api.github.com/repos/{GITHUB_REPO}/releases/latest'
    channels_url: str = f'{_GITHUB_RELEASES_URL}/download/{CHANNELS_TAG}/{CHANNELS_NAME}'
    feedback_url: str = f'{_GITHUB_REPO_URL}/issues/new/choose'


@dataclass(frozen=True)
class SupportEndpoints:
    website_url: str = 'https://vwa.transilent.dev'
    feedback_base_url: str = 'https://vwa.transilent.dev/feedback'


@dataclass(frozen=True)
class ModelScopeEndpoints:
    mirror_base: str = _MODELSCOPE_MIRROR_BASE
    channels_url: str = f'{_MODELSCOPE_MIRROR_BASE}/resolve/master/channels/{CHANNELS_NAME}'
    releases_url: str = f'{_MODELSCOPE_MIRROR_BASE}/files'
    foxjoy_model_url: str = f'{_FOXJOY_MIRROR_BASE}Reverb_HQ_By_FoxJoy.onnx'
    foxjoy_model_upstream_url: str = f'{_FOXJOY_UPSTREAM_BASE}Reverb_HQ_By_FoxJoy.onnx'
    foxjoy_meta_url: str = f'{_FOXJOY_MIRROR_BASE}model_data.json'
    foxjoy_meta_upstream_url: str = f'{_FOXJOY_UPSTREAM_BASE}model_data/model_data.json'
    jizura_archive_url: str = _JIZURA_ARCHIVE_URL


@dataclass(frozen=True)
class DownloadMirrorEndpoints:
    pypi_tuna: str = 'https://mirrors.tuna.tsinghua.edu.cn/pypi/web/'
    pypi_aliyun: str = 'https://mirrors.aliyun.com/pypi/'
    pypi_ustc: str = 'https://mirrors.ustc.edu.cn/pypi/'
    pytorch_sjtu: str = 'https://mirror.sjtu.edu.cn/pytorch-wheels/'
    gitproxy: str = 'https://api.gitproxy.dev/'
    gh_proxy: str = 'https://gh-proxy.com/'
    hf_mirror_url: str = f'https://{HF_MIRROR_HOST}/'
    roformer_hf_base: str = (
        'https://huggingface.co/becruily/bs-roformer-karaoke/resolve/'
        'f7849ae934209184dc288d1018cd8a76a7fc8b3c/'
    )
    roformer_github_release_base: str = (
        'https://github.com/nomadkaraoke/python-audio-separator/'
        'releases/download/model-configs/'
    )
    roformer_modelscope_base: str = (
        'https://modelscope.cn/models/CCYellowStar/bs_roformer_karaoke_frazer_becruily/'
        'resolve/17b19a737fbf3dec88b6b770aec5778297b42423/'
    )


@dataclass(frozen=True)
class BilibiliEndpoints:
    referer: str = 'https://www.bilibili.com/'
    video_base: str = 'https://www.bilibili.com/video/'
    api_view: str = 'https://api.bilibili.com/x/web-interface/view'
    api_nav: str = 'https://api.bilibili.com/x/web-interface/nav'


@dataclass(frozen=True)
class NeteaseEndpoints:
    base_url: str = 'https://music.163.com/'
    referer: str = 'https://music.163.com/'
    song_page_base: str = 'https://music.163.com/song?id='


@dataclass(frozen=True)
class OfflineStripEndpoints:
    google_fonts_css2: str = 'https://fonts.googleapis.com/css2'
    google_fonts_base: str = 'https://fonts.googleapis.com'
    google_fonts_static: str = 'https://fonts.gstatic.com'


GITHUB = GithubEndpoints()
SUPPORT = SupportEndpoints()
MODELSCOPE = ModelScopeEndpoints()
DOWNLOAD_MIRRORS = DownloadMirrorEndpoints()
BILIBILI = BilibiliEndpoints()
NETEASE = NeteaseEndpoints()
OFFLINE_STRIP = OfflineStripEndpoints()

ENDPOINT_GROUPS = (
    GITHUB,
    SUPPORT,
    MODELSCOPE,
    DOWNLOAD_MIRRORS,
    BILIBILI,
    NETEASE,
    OFFLINE_STRIP,
)


def bilibili_video_url(bvid: str) -> str:
    """Return the canonical Bilibili video page URL for a BV identifier."""
    return f'{BILIBILI.video_base}{bvid}/'


def netease_song_url(song_identifier: str) -> str:
    """Return the canonical NetEase Cloud Music song URL for a song ID."""
    return f'{NETEASE.song_page_base}{song_identifier}'


def all_endpoint_urls() -> dict[str, str]:
    """Return every registered HTTPS endpoint keyed by ``GroupClass.field``."""
    urls: dict[str, str] = {}
    for group in ENDPOINT_GROUPS:
        prefix = type(group).__name__
        for item in fields(group):
            urls[f'{prefix}.{item.name}'] = getattr(group, item.name)
    return urls


__all__ = [
    'BILIBILI',
    'BilibiliEndpoints',
    'CHANNELS_NAME',
    'CHANNELS_TAG',
    'DOWNLOAD_MIRRORS',
    'DownloadMirrorEndpoints',
    'ENDPOINT_GROUPS',
    'GITHUB',
    'GITHUB_REPO',
    'GithubEndpoints',
    'HF_MIRROR_HOST',
    'MODELSCOPE',
    'MODELSCOPE_MIRROR_DATASET',
    'ModelScopeEndpoints',
    'NETEASE',
    'NeteaseEndpoints',
    'OFFLINE_STRIP',
    'OfflineStripEndpoints',
    'SUPPORT',
    'SupportEndpoints',
    'all_endpoint_urls',
    'bilibili_video_url',
    'netease_song_url',
]
