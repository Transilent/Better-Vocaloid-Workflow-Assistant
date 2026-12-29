"""Canonical updater error codes decoupled from user-facing UI copy."""
from __future__ import annotations

import errno
from typing import Any

from vwa.app.i18n import tr

UPDATE_ERROR_CODES = frozenset({
    'post_apply_health_failed',
    'rollback_incomplete',
    'installation_busy',
    'wait_exit_timeout',
    'desktop_identity_mismatch',
    'runtime_changed',
    'target_not_newer',
    'version_too_old',
    'signature_invalid',
    'base_manifest_mismatch',
    'package_integrity_failed',
    'plan_invalid',
    'missing_plan_version',
    'invalid_plan_version',
    'version_mismatch',
    'invalid_installed_version',
    'invalid_plan',
    'disk_space_insufficient',
    'network_error',
    'download_timeout',
    'permission_or_file_lock',
    'helper_launch_failed',
    'checksum_mismatch',
    'apply_failed',
})

_CANONICAL_ALIASES = {
    'invalid_plan': 'plan_invalid',
    'missing_plan_version': 'plan_invalid',
    'invalid_plan_version': 'plan_invalid',
    'version_mismatch': 'plan_invalid',
    'invalid_installed_version': 'plan_invalid',
    'checksum_mismatch': 'package_integrity_failed',
}


def normalize_update_error_code(code: Any, *, default: str = 'apply_failed') -> str:
    text = str(code or '').strip().lower()
    if not text:
        return default
    if text in UPDATE_ERROR_CODES:
        return text
    return default


def classify_update_error(exc: BaseException | str | None, *, default: str = 'apply_failed') -> str:
    """Classify an updater exception into a stable machine-readable error code."""
    if exc is None:
        return default
    explicit = getattr(exc, 'error_code', None) or getattr(exc, 'code', None)
    if isinstance(explicit, str) and explicit.strip():
        return normalize_update_error_code(explicit, default=default)
    if isinstance(exc, TimeoutError):
        text = str(exc)
        if '退出' in text:
            return 'wait_exit_timeout'
        return 'download_timeout'
    winerr = getattr(exc, 'winerror', None)
    err_no = getattr(exc, 'errno', None)
    if err_no == errno.ENOSPC or winerr in (112, 39):
        return 'disk_space_insufficient'
    if isinstance(exc, PermissionError) or winerr in (5, 32, 33):
        return 'permission_or_file_lock'

    text = str(exc)
    low = text.casefold()
    if '健康检查' in text or '基础校验' in text or 'post_apply_health' in low:
        return 'post_apply_health_failed'
    if '空间不足' in text or 'no space left' in low:
        return 'disk_space_insufficient'
    if '退出' in text and '超时' in text or '未能退出' in text:
        return 'wait_exit_timeout'
    if '超时' in text or 'timed out' in low or 'timeout' in low:
        return 'download_timeout'
    if any(token in text for token in ('正在运行', '请先关闭', '仍有音乐任务', '仍在安装或使用中', '仍有语言模型在下载')):
        return 'installation_busy'
    if any(token in text for token in ('界面或 Qt', 'Qt 版本', 'Qt 运行库')):
        return 'desktop_identity_mismatch'
    if any(token in text for token in ('signature_invalid', '数字签名', '签名校验', '签名无效')):
        return 'signature_invalid'
    if 'base_manifest_mismatch' in low:
        return 'base_manifest_mismatch'
    if any(token in text for token in ('基础运行库版本已改变', '当前运行库版本已变化', '与当前运行库不匹配', '源版本不匹配')):
        return 'runtime_changed'
    if '不高于当前安装版本' in text or 'target_not_newer' in low:
        return 'target_not_newer'
    if '在线安装器或数据迁移器' in text:
        return 'version_too_old'
    if any(token in text for token in ('校验失败', '已改变', '校验信息无效', '与文件清单不一致', '超过限制', '重复文件', '未完成的更新临时文件')):
        return 'package_integrity_failed'
    if any(token in text for token in ('更新计划', '暂存目录', '目标版本', '待安装计划', '版本号无效')):
        return 'plan_invalid'
    if isinstance(exc, OSError) or any(token in text for token in ('网络', '下载源', '连接', '发布清单', '版本信息')):
        return 'network_error'
    return default


def format_update_error(
    code: str | None,
    *,
    rolled_back: bool = False,
    version: str = '',
    stage: str = '',
) -> str:
    """Return localized, user-facing update error copy decoupled from raw exceptions."""
    norm = normalize_update_error_code(code, default='apply_failed')
    canonical = _CANONICAL_ALIASES.get(norm, norm)
    ver = str(version or '').strip().removeprefix('v')

    if canonical == 'post_apply_health_failed':
        if rolled_back:
            return tr('更新安装后基础校验未通过，已自动回滚到更新前版本。请重新下载更新或从发布页获取完整包。')
        return tr('更新安装后基础校验未通过，请前往发布页下载最新完整包覆盖修复。')
    if canonical == 'rollback_incomplete':
        return tr('更新安装失败且部分文件未能完全回滚，请前往发布页下载完整包覆盖修复（你的任务与设置会保留）。')
    if canonical == 'installation_busy':
        return tr('当前仍有主程序或后台任务在运行，请关闭相关窗口后重试安装更新。')
    if canonical == 'wait_exit_timeout':
        return tr('等待主程序退出超时，更新尚未安装。请手动关闭程序后重新启动再试。')
    if canonical == 'desktop_identity_mismatch':
        return tr('此更新包与当前界面或运行库版本不匹配，请前往发布页下载适用的完整包。')
    if canonical == 'runtime_changed':
        return tr('本机基础运行库已发生变化，当前更新包已失效，请重新检查更新。')
    if canonical == 'target_not_newer':
        if ver:
            return tr('待安装的目标版本 v{0} 不高于当前已安装版本，已自动跳过，请重新检查更新。', ver)
        return tr('待安装的目标版本不高于当前已安装版本，已自动跳过，请重新检查更新。')
    if canonical == 'version_too_old':
        return tr('当前版本跨度较大，请前往发布页下载最新完整包升级（保留原数据目录即可）。')
    if canonical == 'signature_invalid':
        return tr('更新清单的数字签名校验未通过，已拒绝安装并阻止降级。请检查网络环境或稍后重试。')
    if canonical == 'base_manifest_mismatch':
        return tr('本机程序清单与增量更新基线不一致，请重新检查更新以获取完整核心更新。')
    if canonical == 'package_integrity_failed':
        return tr('更新包文件校验未通过或已被修改，请切换下载源后重新下载。')
    if canonical == 'plan_invalid':
        return tr('待安装的更新计划已失效或版本不匹配，请重新检查更新。')
    if canonical == 'disk_space_insufficient':
        return tr('程序所在磁盘可用空间不足，请清理空间后重试更新。')
    if canonical == 'download_timeout':
        return tr('连接更新服务器超时，请检查网络或在设置中切换下载源后重试。')
    if canonical == 'network_error':
        if stage == 'check':
            return tr('暂时无法连接到更新服务器，请检查网络或切换下载源后重试。')
        if stage == 'download':
            return tr('更新下载未能完成，请检查网络或切换下载源后重试。')
        return tr('更新请求未能完成，请检查网络连接或切换下载源后重试。')
    if canonical == 'permission_or_file_lock':
        return tr('更新文件被系统或其他程序占用，请关闭占用的窗口或杀毒拦截后重试。')
    if canonical == 'helper_launch_failed':
        return tr('更新安装程序启动失败，请关闭占用窗口或杀毒拦截后重试（更新文件已保留，可重试或重新检查更新）。')
    if rolled_back:
        return tr('上次更新安装未完成，已自动回滚到更新前版本。请重新检查更新或查看本机诊断。')
    return tr('更新操作未能完成，请重试或前往发布页下载完整包。')
