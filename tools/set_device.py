import argparse
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))

from vwa.app.vwa_config import save_config_changes
from vwa.state.ui_state import load_ui_state, save_ui_state

parser = argparse.ArgumentParser(description='Set the portable inference device')
parser.add_argument('device', choices=['cpu', 'dml'])
args = parser.parse_args()
devices = {'separation_device': args.device, 'midi_device': args.device}
save_config_changes(devices, ROOT)
state = load_ui_state(ROOT)
changes = {}
for key in ('workflow', 'quick_preparation'):
    saved = state.get(key)
    if not isinstance(saved, dict) or not isinstance(saved.get('options'), dict):
        continue
    saved['options'].update(devices)
    if key == 'workflow':
        saved['preset'] = '自定义'
    changes[key] = saved
if changes:
    save_ui_state(changes, ROOT)
print('Inference device: ' + args.device)
