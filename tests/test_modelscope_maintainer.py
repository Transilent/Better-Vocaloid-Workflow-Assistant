import importlib.util
import json
from pathlib import Path
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]


def module(name):
    spec = importlib.util.spec_from_file_location(name, ROOT / 'tools' / f'{name}.py')
    result = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(result)
    return result


direct = module('modelscope_direct_cli')
inventory = module('verify_modelscope_component_inventory')


class MirrorMaintainerTests(unittest.TestCase):
    def test_fake_ip_and_local_proxy_addresses_are_never_used_by_strict_upload(self):
        for address in ('198.18.1.41', '127.0.0.1', '10.0.0.1', '::1', '::ffff:198.18.2.1', '224.0.0.1'):
            with self.subTest(address=address), self.assertRaises(OSError):
                direct.public_ip(address)
        self.assertEqual(str(direct.public_ip('1.1.1.1')), '1.1.1.1')

    def test_tun_host_needs_enabled_direct_rule_before_other_policy(self):
        direct_rule = dict(type='DomainSuffix', payload='modelscope.cn', proxy='DIRECT')
        self.assertTrue(direct.has_explicit_tun_direct('www.modelscope.cn', [direct_rule]))
        self.assertTrue(direct.has_explicit_tun_direct('modelscope.cn', [direct_rule]))
        self.assertFalse(direct.has_explicit_tun_direct('fake-modelscope.cn', [direct_rule]))
        self.assertFalse(direct.has_explicit_tun_direct('cdn.aliyuncs.com', [direct_rule]))
        self.assertFalse(direct.has_explicit_tun_direct('www.modelscope.cn', [
            dict(direct_rule, proxy='Proxy'), direct_rule]))
        self.assertFalse(direct.has_explicit_tun_direct('www.modelscope.cn', [
            dict(direct_rule, extra={'disabled': True})]))

    def test_planned_tree_does_not_allow_unreviewed_files_or_path_escape(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as temp:
            base = Path(temp)
            root = base / 'stage'
            asset = root / 'components/wheels/example.whl'
            asset.parent.mkdir(parents=True)
            asset.write_bytes(b'content')
            import hashlib
            row = {'path': 'components/wheels/example.whl', 'bytes': 7,
                   'sha256': hashlib.sha256(b'content').hexdigest()}
            plan = base / 'plan.json'
            plan.write_text(json.dumps([row]), encoding='utf8')
            self.assertEqual(inventory.inventories(plan, root), [row])
            other = asset.with_name('unreviewed.txt')
            other.write_bytes(b'local unrelated file')
            with self.assertRaisesRegex(ValueError, 'unreviewed'):
                inventory.inventories(plan, root)
            plan.write_text(json.dumps([{**row, 'path':'components/wheels/../../../secret.whl'}]), encoding='utf8')
            with self.assertRaisesRegex(ValueError, 'Unsafe'):
                inventory.inventories(plan, root)

    def test_auto_windows_adapter_classification_and_resolution(self):
        rows = [
            {'Name': 'vEthernet (WSL)', 'InterfaceDescription': 'Hyper-V Virtual Ethernet Adapter', 'ifIndex': 52, 'Status': 'Up'},
            {'Name': '以太网', 'InterfaceDescription': 'Realtek PCIe GbE Family Controller', 'ifIndex': 11, 'Status': 'Up'},
            {'Name': 'Tailscale', 'InterfaceDescription': 'Tailscale Tunnel', 'ifIndex': 12, 'Status': 'Up'},
            {'Name': 'Meta', 'InterfaceDescription': 'Meta Tunnel', 'ifIndex': 7, 'Status': 'Up'},
            {'Name': 'WLAN', 'InterfaceDescription': 'Intel Wi-Fi 6', 'ifIndex': 9, 'Status': 'Disconnected'},
        ]
        physical, tun = direct.classify_windows_adapters(rows)
        self.assertEqual(physical, {11})
        self.assertEqual(tun, 7)
        res_phys, res_tun = direct.resolve_adapter_args('auto', 'auto', detector=lambda: ({11}, 7))
        self.assertEqual((res_phys, res_tun), ({11}, 7))
        exp_phys, exp_tun = direct.resolve_adapter_args('10,11', '-', detector=lambda: (set(), None))
        self.assertEqual((exp_phys, exp_tun), ({10, 11}, None))


if __name__ == '__main__':
    unittest.main()
