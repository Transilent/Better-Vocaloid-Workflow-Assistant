"""User-facing failure classification and safe retry choices."""
import json
import re
from pathlib import Path
from vwa.app.common import atomic_json
from vwa.state.project_state import read_preparation_status


def explain(error, stage='', cancelled=False, paused=False):
    from vwa.app.vwa_errors import VwaError

    if isinstance(error, VwaError) and not cancelled and not paused:
        info = error.explain()
        return {'title': info['title'], 'message': info['message'], 'action': info['action'], 'code': info['code']}
    raw = str(error)
    text = raw.casefold()
    if paused:
        return {'title': '任务已暂停', 'message': '已完成的中间步骤已安全保留，可随时继续处理。', 'action': 'resume'}
    if cancelled:
        return {'title': '任务已停止', 'message': '已完成的阶段已保留，可以继续处理。', 'action': 'resume'}
    if stage == 'midi':
        from vwa.app.operation_diagnostics import error_text, is_asr_timeout
        if is_asr_timeout(text):
            title, message = error_text('asr_timeout')
            return {'title': title, 'message': message, 'action': 'cpu'}
    rules = [
        (('b站登录', 'b站，完成登录', '登录状态不可读取'), 'B站登录需要更新',
         '请在准备页点击「导入 B 站登录文件…」，重新导入浏览器登录文件后再继续；也可以关闭下载登录。', 'workflow'),
        (('notesoverlappederror', 'notes overlapped near bar'), '工程含有重叠音符',
         'MIDI 和分轨音频已保留。请导入已生成的 MIDI，核对同一声部中相邻音符的起止位置。', 'workflow'),
        (('没有可用的 midi 歌词事件',), '字幕缺少歌词时间',
         'MIDI 音符已经保留。可以打开字幕工具，导入歌词后编辑时间再导出。', 'subtitles'),
        (('out of memory', '显存', '0x8007000e', 'bad allocation'), '内存或显存不足',
         '关闭占用显存的软件后重试，或改用 CPU。已完成的音频会保留。', 'cpu'),
        (('887a0001', '887a0004', '887a0005', '887a0006', '887a0007', '887a0020',
          'dxgi_error_unsupported', 'directml 推理中断', 'vk_error_device_lost', 'device lost',
          '3221225477', '0xc0000005', '-1073741819', 'c0000005', 'access violation',
          '3221226505', '0xc0000409', '-1073740791'), '显卡推理被中断',
         '已完成的阶段已保留。可以重试当前阶段；若仍失败，改用 CPU 继续，并查看日志中的设备错误。', 'cpu'),
        (('webgpuexecutionprovider failed', 'failed to create webgpu', 'webgpu error', 'dawn error',
          'vulkan error', 'hip error', 'rocm error', 'cuda error', 'cuda runtime error',
          'cuda is not available', 'cuda unavailable', 'no cuda gpus', 'not compiled with cuda',
          'invalid device ordinal', 'cuda initialization', 'cudaexecutionprovider failed', 'directml error',
          'dmlexecutionprovider failed', 'failed to create dml', 'device removed', 'd3d12 error',
          '当前环境无法使用 webgpu'), '推理设备不可用',
         '可以切换为 CPU 后继续，也可以在工作流中检查设备设置。', 'cpu'),
        (('no space', 'disk full', '磁盘空间不足', '空间不足', 'winerror 112'), '磁盘空间不足',
         '请前往「设置 → 下载与存储」清理临时缓存或释放硬盘空间，完成后可从失败阶段继续。', 'storage'),
        (('no module named', 'dll load failed', '运行库缺失', '模型缺失', '组件尚未安装', '模型路径不存在',
          '模型与组件', 'qwen3-asr', '同时缺少', '缺少：', '配套文件中恢复', '运行库与模型',
          'midi 提取', '音高分析（rmvpe）', 'tifa 歌词对齐'), '所需组件未就绪',
         '请前往「模型与组件」安装或检查缺失组件，恢复后即可继续当前任务。', 'components'),
        (('timed out', 'timeout', 'urlopen', 'connection', 'http error', 'winerror 10060', 'http 403', 'http 412', '读取 b站'), '网络请求未完成',
         '检查网络或视频访问权限后重试。组件下载可在模型页面切换下载源。', 'resume'),
        (('路径不存在', 'no such file', '找不到', 'not found', '权重', '组件', '模型路径'), '缺少文件或组件',
         '检查模型是否安装、输入文件是否被移动。修改配置后可用原输入重新处理。', 'workflow'),
        (('任务目录不能是', '不能将程序根目录直接设为任务目录', '不能将程序内部目录设为任务保存位置',
          '不能将旧版只读安装目录设为任务保存位置', '任务目录不能使用符号链接或目录联接',
          '保存位置是文件', '所选文件夹是单个任务', '无法在所选目录创建任务文件夹'), '输出目录不可用',
         '当前工程保存目录不可用（系统目录、磁盘根目录、程序内部目录或无写权限）。请点击「更改输出目录…」选择一个普通本地文件夹后重试。',
         'output_directory'),
        (('permission', '拒绝访问', '权限', 'winerror 5'), '无法读写文件',
         '关闭正在占用文件的程序，并检查保存目录的写入权限。', 'resume'),
        (('长度不一致', '音频格式', '解码', '音频验证', '无效采样', '无效数值', '音频缓存'), '输入音频需要检查',
         '确认音频可播放。外部分轨应从同一起点导出完整长度，包含开头静音。', 'workflow'),
    ]
    for words, title, message, action in rules:
        if any(word in text for word in words):
            if title == '网络请求未完成' and stage in ('metadata', 'download'):
                return {'title': 'B站连接未完成',
                        'message': 'B站资料和媒体使用直连。请检查网络是否能访问 B站，再继续／重试；视频访问限制可在日志中查看。',
                        'action': 'resume'}
            return {'title': title, 'message': message, 'action': action}
    if stage == 'midi' and "'utf-8' codec can't decode byte" in text:
        return {
            'title': '显卡推理被中断',
            'message': '显卡驱动返回了非 UTF-8 本地错误，已识别为 DirectML 兼容异常。建议改用 CPU 继续，已完成的阶段会保留。',
            'action': 'cpu',
        }
    return {'title': '处理未完成', 'message': '已完成的阶段已保留。可重试，或查看日志了解失败原因。', 'action': 'resume'}


def _log_cause(text):
    # Windows native libraries can write UTF-16 diagnostics into an otherwise
    # UTF-8 child stream. Null removal recovers their ASCII HRESULT without
    # interpreting normal provider-selection messages as failures.
    text = text.replace('\x00', '')
    exceptions = re.findall(
        r'(?m)^((?:[A-Za-z_]\w*\.)*[A-Za-z_]\w*(?:Error|Exception):[^\r\n]*)', text,
    )
    if not exceptions:
        return ''
    cause = exceptions[-1].strip()
    device = re.search(r'(?i)\b(?:0x)?(887a000[14567]|887a0020)\b', text)
    is_utf8_masked = "'utf-8' codec can't decode byte" in cause
    # ONNX Runtime sometimes masks the actual device error with a decoding
    # exception when the driver emits a localized message. Recover that code
    # only for the failing exception, not for unrelated earlier log messages.
    if device and (is_utf8_masked or device[1].casefold() in cause.casefold()):
        code = '0x' + device[1].upper()
        reason = {
            '887a0001': '显卡调用参数无效',
            '887a0004': '显卡接口或功能级别不受支持',
            '887a0005': '显卡设备连接中断',
            '887a0006': '显卡执行停止响应',
            '887a0007': '显卡设备被重置',
            '887a0020': '显卡驱动内部错误',
        }[device[1].casefold()]
        return f'DirectML 推理中断：{reason}（{code}）。'
    lowered = text.casefold()
    if is_utf8_masked and any(token in lowered for token in (
        'onnxruntime', 'dmlexecutionprovider', 'on dml', 'provider: dml', 'directml',
    )):
        return 'DirectML 推理中断：显卡驱动返回了非 UTF-8 本地错误（已识别为 GPU 兼容异常）。'
    return cause


def failure(job):
    job = Path(job)
    try:
        state = read_preparation_status(job)
    except (OSError, ValueError):
        state = {}
    raw = state.get('error', '处理进程提前结束，请查看 pipeline.log。')
    # Child-process failures use a short outer message; classify the actual cause.
    cause = ''
    label = re.search(r'([a-zA-Z_][a-zA-Z_0-9]*) 失败（退出码', raw)
    state_name = state.get('state', '')
    if state_name not in ('cancelled', 'paused') and label:
        for name in (label[1]+'.log',):
            path = job / name
            if path.is_file():
                with path.open('rb') as stream:
                    stream.seek(max(0, path.stat().st_size - 16000))
                    cause = _log_cause(stream.read().decode('utf-8', errors='replace'))
    return {**explain(cause or raw, state.get('current_step', ''),
                      cancelled=(state_name == 'cancelled'), paused=(state_name == 'paused')),
            'raw': cause + '\n' + raw if cause else raw, 'summary': raw,
            'stage': state.get('current_step', '')}


def retry_with_cpu(job):
    job = Path(job)
    path = job / 'request.json'
    request = json.loads(path.read_text(encoding='utf-8'))
    try:
        status = read_preparation_status(job) or {}
    except (OSError, ValueError, TypeError):
        status = {}
    steps = status.get('steps') if isinstance(status, dict) else {}
    sep_done = (
        isinstance(steps, dict)
        and isinstance(steps.get('separation'), dict)
        and steps['separation'].get('state') == 'done'
        and status.get('current_step') != 'separation'
    )
    tools = request.setdefault('tools', {})
    tools['midi_device'] = 'cpu'
    if not sep_done:
        tools['separation_device'] = 'cpu'
        if (request.get('single_separator') or request.get('voice_mode')) in (
            'roformer', 'roformer_onnx', 'duality', 'duality_karaoke',
        ):
            request['roformer_device'] = 'cpu'
    atomic_json(path, request)
