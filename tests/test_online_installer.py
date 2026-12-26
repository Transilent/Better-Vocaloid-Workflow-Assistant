"""End-to-end tests for the zero-dependency VWA Online Bootstrapper Installer (.NET 4.8 WPF)."""
from __future__ import annotations

import hashlib
from http.server import BaseHTTPRequestHandler
import json
import os
from pathlib import Path
import subprocess
import tempfile
import threading
import time
import unittest
import zipfile

from mirror_http_fixture import LoopbackServer, backup_bytes, serve

APP = Path(__file__).resolve().parents[1]
BUILD_SCRIPT = APP / 'tools/build_setup.ps1'
CSC_PATH = Path(r'C:\Windows\Microsoft.NET\Framework64\v4.0.30319\csc.exe')


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _make_portable_zip(zip_path: Path, version: str = '4.0.0', *, include_qwen: bool = True, pad_bytes: int = 40000) -> bytes:
    with zipfile.ZipFile(zip_path, 'w', compression=zipfile.ZIP_STORED) as zf:
        zf.writestr('VWA/version.json', json.dumps({'version': version, 'channel': 'stable', 'desktop_frontend': 'quick'}))
        zf.writestr('VWA/VWA.exe', b'MZ-vwa-4.0.0-stub')
        zf.writestr('VWA/src/launch.py', b'print("vwa 4.0.0")\n')
        zf.writestr('VWA/src/vwa/__init__.py', b'')
        zf.writestr('VWA/config.example.json', json.dumps({
            'python': '@/dependencies/vocal2midi/python/python.exe',
            'theme': 'dark',
            'new_v3_flag': True,
        }))
        zf.writestr('VWA/payload.bin', b'VWA3' * (pad_bytes // 4))
        if include_qwen:
            zf.writestr(
                'VWA/dependencies/vocal2midi/experiments/Qwen3-ASR-1.7B-dml/qwen3_asr_llm.f16.gguf',
                b'official-qwen-full',
            )
    return zip_path.read_bytes()


def _start_range_server(files: dict[str, bytes]):
    stats = {'range_hits': 0, 'get_hits': 0}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, _fmt, *_args):
            return

        def do_GET(self):
            key = self.path.lstrip('/')
            data = files.get(key)
            if data is None:
                self.send_error(404)
                return
            stats['get_hits'] += 1
            rng = self.headers.get('Range')
            if rng and rng.startswith('bytes='):
                stats['range_hits'] += 1
                s_str, e_str = rng.removeprefix('bytes=').split('-', 1)
                start = int(s_str)
                end = min(len(data) - 1, int(e_str) if e_str else len(data) - 1)
                chunk = data[start:end + 1]
                self.send_response(206)
                self.send_header('Accept-Ranges', 'bytes')
                self.send_header('Content-Range', f'bytes {start}-{end}/{len(data)}')
                self.send_header('Content-Length', str(len(chunk)))
                self.end_headers()
                self.wfile.write(chunk)
                return
            self.send_response(200)
            self.send_header('Accept-Ranges', 'bytes')
            self.send_header('Content-Length', str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    srv = LoopbackServer(('127.0.0.1', 0), Handler)
    srv.daemon_threads = True
    threading.Thread(target=srv.serve_forever, kwargs={'poll_interval': .02}, daemon=True).start()
    return srv, f'http://127.0.0.1:{srv.server_address[1]}', stats



ROUTE_HARNESS = r'''
using System;
using System.Collections.Generic;
using System.IO;
using System.Net;
using System.Net.Http;
using System.Reflection;
using System.Threading;
using System.Threading.Tasks;
using System.Web.Script.Serialization;

public static class RouteHarness
{
    sealed class DiscoveryFixture : HttpMessageHandler
    {
        internal readonly List<string> Requests = new List<string>();
        internal const string Mirror = "https://www.modelscope.cn/datasets/example/releases/resolve/";
        internal static readonly string Pinned = Mirror + new string('a', 40) + "/beta/";
        internal const string Cdn = "https://public_cdn.oss.aliyuncs.com/path/a%2525b/?signature=fixture";
        internal string Redirect = Cdn;
        internal string BetaVersion = "4.0.0-beta.4";

        protected override Task<HttpResponseMessage> SendAsync(HttpRequestMessage request, CancellationToken token)
        {
            string url = request.RequestUri.AbsoluteUri;
            Requests.Add(url);
            var response = new HttpResponseMessage(HttpStatusCode.OK);
            if (url.EndsWith("/resolve/master/channels/channels.json"))
            {
                response.Content = new StringContent("{\"schema\":1,\"channels\":{\"stable\":{\"version\":\"9.0.0\"}," +
                    "\"beta\":{\"version\":\"" + BetaVersion + "\",\"mirror_bases\":[{\"id\":\"modelscope\",\"base_url\":\"" +
                    Pinned + "\"}]}}}");
            }
            else if (url == Pinned + "release-assets.json")
            {
                response.StatusCode = HttpStatusCode.Redirect;
                response.Headers.TryAddWithoutValidation("Location", Redirect);
            }
            else if (url == Cdn)
            {
                response.Content = new StringContent("{\"version\":\"" + BetaVersion + "\",\"portable_variants\":{\"core\":{" +
                    "\"archive\":{\"name\":\"VWA-Windows-x64-Core.zip\",\"bytes\":1,\"sha256\":\"" +
                    new string('f', 64) + "\"}}}}");
            }
            else response.StatusCode = HttpStatusCode.NotFound;
            return Task.FromResult(response);
        }
    }

    [System.Runtime.InteropServices.DllImport("kernel32.dll", CharSet = System.Runtime.InteropServices.CharSet.Unicode)]
    static extern Microsoft.Win32.SafeHandles.SafeFileHandle CreateFile(
        string path, uint access, uint share, IntPtr security, uint creation, uint flags, IntPtr template);

    static MethodInfo Method(Type type, string name)
    {
        return type.GetMethod(name, BindingFlags.Public | BindingFlags.NonPublic | BindingFlags.Static);
    }

    public static int Main(string[] args)
    {
        var asm = Assembly.LoadFrom(args[0]);
        var engine = asm.GetType("VwaOnlineInstaller.DownloadEngine");
        var catalog = asm.GetType("VwaOnlineInstaller.ReleaseCatalog");
        var partType = asm.GetType("VwaOnlineInstaller.AssetPart");
        var json = new JavaScriptSerializer();
        try
        {
            if (args[1] == "locked-root")
            {
                var migration = asm.GetType("VwaOnlineInstaller.MigrationEngine");
                // FILE_LIST_DIRECTORY without FILE_SHARE_DELETE, as held by a directory reader.
                using (var held = CreateFile(args[2], 1, 3, IntPtr.Zero, 3, 0x02000000, IntPtr.Zero))
                {
                    if (held.IsInvalid) throw new IOException("failed to lock test root");
                    Method(migration, "MigrateForUpgrade").Invoke(null,
                        new object[] { args[2], args[3], args[2], System.Threading.CancellationToken.None });
                }
                return 0;
            }
            if (args[1] == "lockprobe")
            {
                var migration = asm.GetType("VwaOnlineInstaller.MigrationEngine");
                var probe = Method(migration, "IsFolderLockedByVwa");
                var file = Path.Combine(args[2], "cache", "VWA.lock");
                Directory.CreateDirectory(Path.GetDirectoryName(file));
                File.WriteAllText(file, "0");
                File.SetAttributes(file, FileAttributes.ReadOnly);
                try
                {
                    if ((bool)probe.Invoke(null, new object[] { args[2] })) return 8;
                    using (var held = File.Open(file, FileMode.Open, FileAccess.Read, FileShare.None))
                        if (!(bool)probe.Invoke(null, new object[] { args[2] })) return 9;
                    if ((File.GetAttributes(file) & FileAttributes.ReadOnly) == 0) return 10;
                }
                finally { File.SetAttributes(file, FileAttributes.Normal); }
                return 0;
            }
            if (args[1] == "discover")
            {
                var rulesType = asm.GetType("VwaMigration.MigrationRules");
                var targetField = rulesType.GetField("TargetVersion", BindingFlags.Public | BindingFlags.NonPublic | BindingFlags.Static);
                string targetVer = targetField == null ? "4.0.0-beta.4" : (string)targetField.GetValue(null);
                string expectedBeta = targetVer.Contains("-") ? targetVer : "4.0.0-beta.4";
                var handler = new DiscoveryFixture { BetaVersion = expectedBeta };
                using (var client = new HttpClient(handler))
                {
                    var task = (Task)Method(catalog, "FetchReleaseAsync").Invoke(null,
                        new object[] { client, targetVer.Contains("-") ? "" : expectedBeta, "modelscope", null, CancellationToken.None });
                    task.GetAwaiter().GetResult();
                    object result = task.GetType().GetProperty("Result").GetValue(task);
                    object plan = result.GetType().GetField("CorePlan").GetValue(result);
                    object part = ((System.Collections.IList)plan.GetType().GetField("Parts").GetValue(plan))[0];
                    var method = catalog.GetMethod("CandidateUrls", new[] { partType, typeof(string), typeof(bool) });
                    Console.WriteLine(json.Serialize(new { requests = handler.Requests,
                        urls = method.Invoke(null, new object[] { part, "modelscope", false }),
                        version = result.GetType().GetField("Version").GetValue(result),
                        expected_beta = expectedBeta }));
                }
                return 0;
            }
            if (args[1] == "redirect")
            {
                var handler = new DiscoveryFixture { Redirect = args[2] };
                using (var client = new HttpClient(handler))
                using (var request = new HttpRequestMessage(HttpMethod.Get, DiscoveryFixture.Pinned + "release-assets.json"))
                {
                    var task = (Task<HttpResponseMessage>)Method(catalog, "SendPublicAsync").Invoke(null,
                        new object[] { client, request, HttpCompletionOption.ResponseHeadersRead, CancellationToken.None });
                    using (task.GetAwaiter().GetResult()) { }
                }
                return 0;
            }
            if (args[1] == "config")
            {
                var integration = asm.GetType("VwaOnlineInstaller.WindowsIntegration");
                Method(integration, "WriteInitialConfigIfNeeded").Invoke(null,
                    new object[] { args[2], "ja", "modelscope", "custom", "http://proxy.example.org:8080" });
                return 0;
            }
            if (args[1] == "catalog")
            {
                var meta = json.DeserializeObject(File.ReadAllText(args[2]));
                object plan = Method(catalog, "ParseVariantPlan").Invoke(null,
                    new object[] { meta, "4.0.0", "full", null, null });
                var parts = (System.Collections.IList) plan.GetType().GetField("Parts").GetValue(plan);
                object part = parts[0];
                var method = catalog.GetMethod("CandidateUrls", new[] { partType, typeof(string), typeof(bool) });
                Console.WriteLine(json.Serialize(method.Invoke(null, new object[] { part, "mirror", false })));
                Console.WriteLine(Method(catalog, "RouteLabel").Invoke(null,
                    new object[] { ((List<string>)partType.GetField("MirrorUrls").GetValue(part))[1], part }));
                return 0;
            }
            var optionsType = asm.GetType("VwaOnlineInstaller.InstallOptions");
            object opts = Activator.CreateInstance(optionsType, true);
            optionsType.GetField("ChunkBytes").SetValue(opts, 128 * 1024);
            optionsType.GetField("Workers").SetValue(opts, 2);
            optionsType.GetField("ParallelMinBytes").SetValue(opts, (long)1);
            optionsType.GetField("MinRateBytesPerSecond").SetValue(opts, (long)(128 * 1024));
            optionsType.GetField("SlowGraceSeconds").SetValue(opts, .14);
            optionsType.GetField("SlowWindowSeconds").SetValue(opts, .30);
            object asset = Activator.CreateInstance(partType, true);
            partType.GetField("Name").SetValue(asset, "fixture.bin");
            partType.GetField("Bytes").SetValue(asset, long.Parse(args[3]));
            partType.GetField("Sha256").SetValue(asset, args[4]);
            var urls = new List<string>(args[5].Split('|'));
            var seen = new List<string>();
            var demoted = new HashSet<string>();
            using (var client = (HttpClient)Method(engine, "CreateHttpClient").Invoke(null, new object[] { "direct", "" }))
            using (var cancel = new CancellationTokenSource(args[1] == "stall" ? 40000 : 8000))
            {
                var transfer = (Task)Method(engine, "DownloadOnePartAsync").Invoke(null, new object[]
                {
                    client, asset, args[2], urls, opts, (Action<long>)delegate { }, cancel.Token,
                    (Action<string>)(url => seen.Add(new Uri(url).AbsolutePath)), demoted
                });
                transfer.GetAwaiter().GetResult();
            }
            Console.WriteLine(json.Serialize(new { routes = seen, demoted = demoted }));
            return 0;
        }
        catch (Exception ex)
        {
            var cause = ex is TargetInvocationException ? ex.InnerException : ex;
            Console.Error.WriteLine(cause.GetType().Name + ": " + cause.Message);
            return 1;
        }
    }
}
'''


class OnlineInstallerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmpdir = None
        cls.exe_path = None
        cls.route_harness = None
        if os.name == 'nt' and CSC_PATH.is_file():
            cls._tmpdir = tempfile.TemporaryDirectory(dir=APP / 'work', prefix='online-inst-', ignore_cleanup_errors=True)
            cls.exe_path = Path(cls._tmpdir.name) / 'VWA-Online-Installer.exe'
            ps_exe = Path(r'C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe')
            ps_bin = str(ps_exe) if ps_exe.is_file() else 'powershell.exe'
            res = subprocess.run(
                [
                    ps_bin, '-NoProfile', '-ExecutionPolicy', 'Bypass',
                    '-File', str(BUILD_SCRIPT),
                    '-OutputPath', str(cls.exe_path),
                    '-Version', '4.0.0',
                ],
                capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=60,
            )
            if res.returncode != 0:
                raise RuntimeError(f'Failed to compile online installer:\n{res.stdout}\n{res.stderr}')

            harness_source = cls.exe_path.with_name('RouteHarness.cs')
            harness_source.write_text(ROUTE_HARNESS, encoding='utf-8')
            cls.route_harness = cls.exe_path.with_name('RouteHarness.exe')
            res = subprocess.run(
                [str(CSC_PATH), '/nologo', '/target:exe', '/r:System.Net.Http.dll',
                 '/r:System.Web.Extensions.dll', f'/out:{cls.route_harness}', str(harness_source)],
                capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=30,
            )
            if res.returncode:
                raise RuntimeError(f'Failed to compile installer transfer tests: {res.stdout} {res.stderr}')

    @classmethod
    def tearDownClass(cls):
        if cls._tmpdir is not None:
            cls._tmpdir.cleanup()

    def test_01_sources_and_build_script_exist(self):
        required = (
            'packaging/online-installer/app.manifest',
            'packaging/online-installer/I18n.cs',
            'packaging/online-installer/ReleaseCatalog.cs',
            'packaging/online-installer/DownloadEngine.cs',
            'packaging/online-installer/MigrationEngine.cs',
            'packaging/online-installer/WindowsIntegration.cs',
            'packaging/online-installer/InstallerWindow.cs',
            'packaging/online-installer/InstallerWindow.Migration.cs',
            'packaging/online-installer/Program.cs',
            'tools/build_setup.ps1',
        )
        for rel in required:
            self.assertTrue((APP / rel).is_file(), f'Missing unified setup file: {rel}')

    def test_02_e2e_split_full_range_install_and_jpn_upgrade_preserves_user_data(self):
        if self.exe_path is None:
            self.skipTest('Built-in .NET 4.x csc.exe not available on this host')

        with tempfile.TemporaryDirectory(dir=APP / 'work', ignore_cleanup_errors=True) as tmp:
            base = Path(tmp)
            # Build 2-part Full archive + single-file JPN archive
            full_raw = _make_portable_zip(base / 'full.zip', version='4.0.0', include_qwen=True, pad_bytes=64000)
            mid = len(full_raw) // 2
            fp1, fp2 = full_raw[:mid], full_raw[mid:]
            jpn_raw = _make_portable_zip(base / 'jpn.zip', version='4.0.0', include_qwen=False, pad_bytes=32000)

            files = {
                'release-assets.json': json.dumps({'version': '4.0.0', 'release_notes': 'VWA 4.0.0'}).encode('utf-8'),
                'portable-metadata-full.json': json.dumps({
                    'archive': {'name': 'VWA-Windows-x64.zip', 'bytes': len(full_raw), 'sha256': _sha256(full_raw)},
                    'parts': [
                        {'name': 'VWA-Windows-x64.zip.001', 'bytes': len(fp1), 'sha256': _sha256(fp1)},
                        {'name': 'VWA-Windows-x64.zip.002', 'bytes': len(fp2), 'sha256': _sha256(fp2)},
                    ],
                }).encode('utf-8'),
                'portable-metadata-jpn.json': json.dumps({
                    'archive': {'name': 'VWA-Windows-x64-JPN.zip', 'bytes': len(jpn_raw), 'sha256': _sha256(jpn_raw)},
                    'parts': [
                        {'name': 'VWA-Windows-x64-JPN.zip', 'bytes': len(jpn_raw), 'sha256': _sha256(jpn_raw)},
                    ],
                }).encode('utf-8'),
                'VWA-Windows-x64.zip.001': fp1,
                'VWA-Windows-x64.zip.002': fp2,
                'VWA-Windows-x64-JPN.zip': jpn_raw,
            }
            srv, base_url, stats = _start_range_server(files)
            try:
                # 1) Fresh 2-part Full install with multi-threaded Range chunks
                fresh_dir = base / 'FreshFull'
                r1 = subprocess.run(
                    [
                        str(self.exe_path), '--headless',
                        '--manifest-base', base_url,
                        '--version', '4.0.0',
                        '--variant', 'full',
                        '--target-dir', str(fresh_dir),
                        '--route', 'direct',
                        '--proxy-mode', 'direct',
                        '--workers', '3',
                        '--chunk-bytes', '12000',
                        '--parallel-min', '4096',
                        '--lang', 'en',
                        '--no-shortcuts', '--no-launch',
                    ],
                    capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=60,
                )
                self.assertEqual(r1.returncode, 0, f'Full install failed:\n{r1.stdout}\n{r1.stderr}')
                self.assertGreaterEqual(stats['range_hits'], 4, 'Expected parallel HTTP Range 206 chunk requests')
                self.assertTrue((fresh_dir / 'VWA.exe').is_file())
                self.assertEqual(json.loads((fresh_dir / 'version.json').read_text(encoding='utf-8'))['version'], '4.0.0')
                self.assertTrue((fresh_dir / 'dependencies/vocal2midi/experiments/Qwen3-ASR-1.7B-dml/qwen3_asr_llm.f16.gguf').is_file())
                self.assertEqual(json.loads((fresh_dir / 'cache/appearance.json').read_text(encoding='utf-8'))['ui_language'], 'en')

                # 2) In-place upgrade of existing 2.1.0 directory using JPN variant -> preserves user data
                upg_dir = base / 'ExistingV210'
                (upg_dir / 'jobs/demo').mkdir(parents=True)
                (upg_dir / 'jobs/demo/request.json').write_text('{"song":"keep-me"}', encoding='utf-8')
                (upg_dir / 'user-presets').mkdir(parents=True)
                (upg_dir / 'user-presets/my.json').write_text('{"ok":true}', encoding='utf-8')
                (upg_dir / 'cache/accounts/bili').mkdir(parents=True)
                (upg_dir / 'cache/accounts/bili/cookie.json').write_text('{"session":1}', encoding='utf-8')
                (upg_dir / 'dependencies/optional/bs-roformer').mkdir(parents=True)
                (upg_dir / 'dependencies/optional/bs-roformer/installed.json').write_text('{"tier":"cuda"}', encoding='utf-8')
                manual_q = upg_dir / 'dependencies/vocal2midi/experiments/Qwen3-ASR-1.7B-dml/qwen3_asr_llm.f16.gguf'
                manual_q.parent.mkdir(parents=True, exist_ok=True)
                manual_q.write_bytes(b'manual-user-qwen')
                (upg_dir / 'version.json').write_text(json.dumps({'version': '2.1.0'}), encoding='utf-8')
                (upg_dir / 'config.json').write_text(json.dumps({
                    'python': 'C:/stale/old/python.exe',
                    'theme': 'light',
                    'user_custom': 777,
                }), encoding='utf-8')

                r2 = subprocess.run(
                    [
                        str(self.exe_path), '--headless',
                        '--manifest-base', base_url,
                        '--version', '4.0.0',
                        '--variant', 'jpn',
                        '--target-dir', str(upg_dir),
                        '--route', 'direct',
                        '--proxy-mode', 'direct',
                        '--no-shortcuts', '--no-launch',
                    ],
                    capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=60,
                )
                self.assertEqual(r2.returncode, 0, f'Upgrade install failed:\n{r2.stdout}\n{r2.stderr}')
                self.assertEqual(json.loads((upg_dir / 'version.json').read_text(encoding='utf-8'))['version'], '4.0.0')
                cfg = json.loads((upg_dir / 'config.json').read_text(encoding='utf-8'))
                self.assertEqual(cfg['theme'], 'light')
                self.assertEqual(cfg['user_custom'], 777)
                self.assertEqual(cfg['python'], '@/dependencies/vocal2midi/python/python.exe')
                self.assertTrue((upg_dir / 'jobs/demo/request.json').is_file())
                self.assertTrue((upg_dir / 'user-presets/my.json').is_file())
                self.assertTrue((upg_dir / 'cache/accounts/bili/cookie.json').is_file())
                self.assertTrue((upg_dir / 'dependencies/optional/bs-roformer/installed.json').is_file())
                self.assertEqual(manual_q.read_bytes(), b'manual-user-qwen')
            finally:
                srv.shutdown()
                srv.server_close()

    def test_core_edition_from_standalone_metadata(self):
        if self.exe_path is None:
            self.skipTest('Built-in .NET 4.x csc.exe not available on this host')
        with tempfile.TemporaryDirectory(dir=APP / 'work', ignore_cleanup_errors=True) as temp:
            root = Path(temp)
            archive = 'VWA-Windows-x64-Core.zip'
            data = _make_portable_zip(root / archive, include_qwen=False)
            files = {'release-assets.json': b'{"version":"4.0.0"}', archive: data,
                     'portable-metadata-core.json': json.dumps(
                         {'version': '4.0.0', 'variant': 'core',
                          'archive': {'name': archive, 'bytes': len(data), 'sha256': _sha256(data)}}).encode()}
            server, url, _stats = _start_range_server(files)
            try:
                destination = root / 'core edition'
                result = subprocess.run(
                    [str(self.exe_path), '--headless', '--manifest-base', url, '--version', '4.0.0',
                     '--variant', 'core', '--target-dir', str(destination), '--no-launch', '--no-shortcuts'],
                    capture_output=True, timeout=60)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertTrue((destination / 'VWA.exe').is_file())
                self.assertFalse((destination / 'dependencies/vocal2midi/experiments/Qwen3-ASR-1.7B-dml').exists())
            finally:
                server.shutdown()
                server.server_close()

    def test_03_tampered_sha256_and_zip_slip_rejected(self):
        if self.exe_path is None:
            self.skipTest('Built-in .NET 4.x csc.exe not available on this host')

        with tempfile.TemporaryDirectory(dir=APP / 'work', ignore_cleanup_errors=True) as tmp:
            base = Path(tmp)
            # Case A: Tampered SHA-256
            bad_bytes = b'TAMPERED_CONTENT_123456'
            files_a = {
                'release-assets.json': json.dumps({'version': '4.0.0'}).encode('utf-8'),
                'portable-metadata-jpn.json': json.dumps({
                    'archive': {'name': 'VWA-Windows-x64-JPN.zip', 'bytes': len(bad_bytes), 'sha256': '0' * 64},
                    'parts': [{'name': 'VWA-Windows-x64-JPN.zip', 'bytes': len(bad_bytes), 'sha256': '0' * 64}],
                }).encode('utf-8'),
                'VWA-Windows-x64-JPN.zip': bad_bytes,
            }
            srv_a, url_a, _ = _start_range_server(files_a)
            try:
                out_a = base / 'OutTamper'
                ra = subprocess.run(
                    [str(self.exe_path), '--headless', '--manifest-base', url_a, '--version', '4.0.0',
                     '--variant', 'jpn', '--target-dir', str(out_a), '--proxy-mode', 'direct',
                     '--no-shortcuts', '--no-launch'],
                    capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=30,
                )
                self.assertNotEqual(ra.returncode, 0)
                self.assertFalse(out_a.exists())
            finally:
                srv_a.shutdown()
                srv_a.server_close()

            # Case B: Valid SHA-256 archive containing Zip Slip traversal
            evil_zip_path = base / 'evil.zip'
            with zipfile.ZipFile(evil_zip_path, 'w') as zf:
                zf.writestr('../escaped.txt', b'pwned')
                zf.writestr('version.json', '{"version":"4.0.0"}')
            evil_bytes = evil_zip_path.read_bytes()
            files_b = {
                'release-assets.json': json.dumps({'version': '4.0.0'}).encode('utf-8'),
                'portable-metadata-jpn.json': json.dumps({
                    'archive': {'name': 'VWA-Windows-x64-JPN.zip', 'bytes': len(evil_bytes), 'sha256': _sha256(evil_bytes)},
                    'parts': [{'name': 'VWA-Windows-x64-JPN.zip', 'bytes': len(evil_bytes), 'sha256': _sha256(evil_bytes)}],
                }).encode('utf-8'),
                'VWA-Windows-x64-JPN.zip': evil_bytes,
            }
            srv_b, url_b, _ = _start_range_server(files_b)
            try:
                out_b = base / 'OutSlip'
                rb = subprocess.run(
                    [str(self.exe_path), '--headless', '--manifest-base', url_b, '--version', '4.0.0',
                     '--variant', 'jpn', '--target-dir', str(out_b), '--proxy-mode', 'direct',
                     '--no-shortcuts', '--no-launch'],
                    capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=30,
                )
                self.assertNotEqual(rb.returncode, 0)
                self.assertFalse((base / 'escaped.txt').exists())
            finally:
                srv_b.shutdown()
                srv_b.server_close()

    def test_04_resume_from_chunk_state_and_cjk_spaces_path(self):
        if self.exe_path is None:
            self.skipTest('Built-in .NET 4.x csc.exe not available on this host')

        with tempfile.TemporaryDirectory(dir=APP / 'work', ignore_cleanup_errors=True) as tmp:
            base = Path(tmp)
            jpn_raw = _make_portable_zip(base / 'jpn_resume.zip', version='4.0.0', include_qwen=False, pad_bytes=48000)
            jpn_sha = _sha256(jpn_raw)
            chunk_bytes = 12000
            total_chunks = (len(jpn_raw) + chunk_bytes - 1) // chunk_bytes

            files = {
                'release-assets.json': json.dumps({'version': '4.0.0'}).encode('utf-8'),
                'portable-metadata-jpn.json': json.dumps({
                    'archive': {'name': 'VWA-Windows-x64-JPN.zip', 'bytes': len(jpn_raw), 'sha256': jpn_sha},
                    'parts': [{'name': 'VWA-Windows-x64-JPN.zip', 'bytes': len(jpn_raw), 'sha256': jpn_sha}],
                }).encode('utf-8'),
                'VWA-Windows-x64-JPN.zip': jpn_raw,
            }
            srv, base_url, stats = _start_range_server(files)
            try:
                # Target directory with CJK characters and spaces + pre-populated resume cache on target drive
                target_dir = base / '测试 目录 3.0' / 'VWA'
                cache_dir = target_dir.parent / '.vwa-installer-cache' / '4.0.0-jpn'
                cache_dir.mkdir(parents=True, exist_ok=True)
                part_file = cache_dir / 'VWA-Windows-x64-JPN.zip.part'
                buf = bytearray(len(jpn_raw))
                buf[:chunk_bytes] = jpn_raw[:chunk_bytes]
                part_file.write_bytes(bytes(buf))
                (cache_dir / 'VWA-Windows-x64-JPN.zip.part.state.json').write_text(
                    json.dumps({'bytes': len(jpn_raw), 'sha256': jpn_sha, 'completed': [0]}),
                    encoding='utf-8',
                )
                r = subprocess.run(
                    [
                        str(self.exe_path), '--headless',
                        '--manifest-base', base_url,
                        '--version', '4.0.0',
                        '--variant', 'jpn',
                        '--target-dir', str(target_dir),
                        '--route', 'direct',
                        '--proxy-mode', 'direct',
                        '--workers', '3',
                        '--chunk-bytes', str(chunk_bytes),
                        '--parallel-min', '4096',
                        '--no-shortcuts', '--no-launch',
                    ],
                    capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=60,
                )
                self.assertEqual(r.returncode, 0, f'Resume/CJK install failed:\n{r.stdout}\n{r.stderr}')
                # Route selection uses actual transfers. Only unfinished chunks are requested.
                self.assertEqual(stats['range_hits'], total_chunks - 1)
                self.assertTrue((target_dir / 'VWA.exe').is_file())
                self.assertEqual(json.loads((target_dir / 'version.json').read_text(encoding='utf-8'))['version'], '4.0.0')
                self.assertFalse((target_dir.parent / '.vwa-installer-cache').exists())
            finally:
                srv.shutdown()
                srv.server_close()


    def run_harness(self, *args, timeout=15):
        if self.route_harness is None:
            self.skipTest('Built-in .NET 4.x csc.exe not available on this host')
        return subprocess.run([str(self.route_harness), str(self.exe_path), *map(str, args)],
                              capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=timeout)

    def test_locked_root_rolls_back_then_retries_without_losing_models(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            old, stage = Path(tmp) / 'VWA', Path(tmp) / 'stage'
            for root, version in ((old, '4.0.0-beta.4'), (stage, '4.0.0-beta.5')):
                (root / 'dependencies').mkdir(parents=True)
                (root / 'version.json').write_text(json.dumps({'version': version}))
                (root / 'VWA.exe').write_text(version)
            (old / 'jobs').mkdir()
            song = old / 'jobs/song.txt'
            song.write_text('song')
            (old / 'cache/tuning-sessions').mkdir(parents=True)
            session = old / 'cache/tuning-sessions/s1.json'
            session.write_text('{"ok": true}')
            (old / 'dependencies/runtimes/ort-webgpu').mkdir(parents=True)
            rt_file = old / 'dependencies/runtimes/ort-webgpu/ort.dll'
            rt_file.write_bytes(b'ort')
            (old / 'BVWA.exe').write_text('legacy')
            model = old / 'dependencies/optional/test.bin'
            model.parent.mkdir()
            model.write_bytes(b'model')
            conflict = stage / 'dependencies/optional'
            conflict.write_bytes(b'blocking file')
            failed = self.run_harness('locked-root', old, stage)
            self.assertNotEqual(failed.returncode, 0)
            self.assertEqual((old / 'VWA.exe').read_text(), '4.0.0-beta.4')
            self.assertEqual(model.read_bytes(), b'model')
            self.assertEqual(song.read_text(), 'song')
            self.assertEqual(session.read_text(), '{"ok": true}')
            self.assertEqual(rt_file.read_bytes(), b'ort')
            self.assertTrue((old / 'BVWA.exe').is_file())
            conflict.unlink()
            result = self.run_harness('locked-root', old, stage)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual((old / 'VWA.exe').read_text(), '4.0.0-beta.5')
            self.assertEqual(model.read_bytes(), b'model')
            self.assertEqual(song.read_text(), 'song')
            self.assertEqual(session.read_text(), '{"ok": true}')
            self.assertEqual(rt_file.read_bytes(), b'ort')
            self.assertFalse((old / 'BVWA.exe').exists())
            self.assertFalse(stage.exists())
            backups = list(old.parent.glob('VWA.old-*'))
            self.assertEqual(len(backups), 1, 'The replaced old program files must remain available as a safety backup')
            self.assertEqual((backups[0] / 'VWA.exe').read_text(), '4.0.0-beta.4')
            receipt = json.loads((old / 'cache/updates/migration-receipt.json').read_text(encoding='utf-8'))
            self.assertTrue(receipt['backup_retained'])
            self.assertEqual(Path(receipt['backup_root']), backups[0])
            self.assertGreaterEqual(receipt['summary']['files_transferred'], 1)
            self.assertEqual(receipt['summary']['config_migrated'], False, 'No config existed in this old root')

    def test_v3_upgrade_preserves_flat_config_output_dir_and_qwen_runtime(self):
        from vwa.app import vwa_config
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            old, stage = Path(tmp) / 'VWA', Path(tmp) / 'stage'
            custom_jobs = Path(tmp) / 'CustomSongs'
            custom_jobs.mkdir()
            for root, version in ((old, '3.0.0'), (stage, '4.0.0')):
                (root / 'dependencies').mkdir(parents=True)
                (root / 'version.json').write_text(json.dumps({'version': version}))
                (root / 'VWA.exe').write_text(version)
            # v3.0.0 schema_version=2 flat config + workspace.json output_directory + Qwen runtime DLL
            (old / 'config.json').write_text(json.dumps({
                'schema_version': 2,
                'theme': 'light',
                'download_source': 'direct',
                'download_workers': 6,
                'check_for_updates': False,
            }), encoding='utf-8')
            (old / 'cache').mkdir()
            (old / 'cache/workspace.json').write_text(json.dumps({
                'output_directory': str(custom_jobs),
            }), encoding='utf-8')
            qwen_dll = old / 'dependencies/vocal2midi/inference/qwen3asr_dml/bin/llama.dll'
            qwen_dll.parent.mkdir(parents=True)
            qwen_dll.write_bytes(b'llama-bin')
            # v4 config.example.json with nested default sections
            (stage / 'config.example.json').write_text(
                (APP / 'packaging/config.example.json').read_text(encoding='utf-8'),
                encoding='utf-8',
            )
            result = self.run_harness('locked-root', old, stage)
            self.assertEqual(result.returncode, 0, result.stderr)
            merged_raw = json.loads((old / 'config.json').read_text(encoding='utf-8'))
            self.assertEqual(merged_raw.get('schema_version'), 2)
            self.assertNotIn('general', merged_raw)
            self.assertTrue(qwen_dll.is_file())
            self.assertEqual(qwen_dll.read_bytes(), b'llama-bin')
            # Verify vwa_config migrates v3 flat keys + workspace.json output_directory cleanly
            migrated, _ = vwa_config.load_validated_config(old)
            self.assertEqual(migrated['general']['theme'], 'light')
            self.assertEqual(migrated['network_storage']['preferred_mirror'], 'direct')
            self.assertEqual(migrated['network_storage']['max_parallel_downloads'], 6)
            self.assertFalse(migrated['updates']['auto_check'])
            self.assertEqual(Path(migrated['network_storage']['default_jobs_dir']).resolve(), custom_jobs.resolve())
            self.assertEqual(Path(migrated['output_directory']).resolve(), custom_jobs.resolve())

    def test_readonly_stale_marker_and_exclusive_handle(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            result = self.run_harness('lockprobe', tmp)
            self.assertEqual(result.returncode, 0, result.stderr)

    def test_discovery_prefers_pinned_beta_and_skips_missing_variants(self):
        result = self.run_harness('discover')
        self.assertEqual(result.returncode, 0, result.stderr)
        outcome = json.loads(result.stdout)
        self.assertEqual(outcome['version'], outcome['expected_beta'])
        discovery, manifest, cdn = outcome['requests']
        self.assertIn('/resolve/master/channels/channels.json', discovery)
        self.assertIn('/resolve/' + 'a' * 40 + '/beta/release-assets.json', manifest)
        self.assertIn('public_cdn.oss.aliyuncs.com/path/a%2525b/', cdn)
        self.assertEqual(outcome['urls'][0], manifest.replace('release-assets.json', 'VWA-Windows-x64-Core.zip'))

    def test_config_smart_merge_and_redirect_validation(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as directory:
            path = Path(directory) / 'config.json'
            original = {'schema_version': 4, 'general': {'language': 'zh_CN', 'theme': 'dark'},
                        'network_storage': {'preferred_mirror': 'direct', 'max_parallel_downloads': 7}}
            path.write_text(json.dumps(original))
            result = self.run_harness('config', directory)
            self.assertEqual(result.returncode, 0, result.stderr)
            config = json.loads(path.read_text())
            self.assertEqual(config['general'], {'language': 'ja', 'theme': 'dark'})
            self.assertEqual(config['network_storage'], {'preferred_mirror': 'modelscope', 'proxy_mode': 'custom',
                             'proxy_url': 'http://proxy.example.org:8080', 'max_parallel_downloads': 7})
            self.assertEqual(json.loads(path.with_suffix('.json.setup.bak').read_text()), original)
        for target in ('http://cdn.example.org/file', 'https://127.0.0.1/file', 'https://host.internal/file',
                       'https://x@cdn.example.org/file', 'https://cdn.example.org/a#',
                       'https://cdn.example.org/%252e%252e/file', '../file'):
            with self.subTest(target=target):
                result = self.run_harness('redirect', target)
                self.assertNotEqual(result.returncode, 0, result.stdout)
                self.assertIn('InvalidDataException', result.stderr)

    def test_final_route_read_stall_has_a_deadline(self):
        payload = b'x' * 1024
        with serve(payload) as (port, _), tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as directory:
            target = Path(directory) / 'stall.bin'
            start = time.monotonic()
            result = self.run_harness('stall', target, len(payload), _sha256(payload),
                                      f'http://127.0.0.1:{port}/stall', timeout=35)
            self.assertLess(time.monotonic() - start, 34)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn('TimeoutException', result.stderr)
            self.assertFalse(target.exists())

    def test_05_manifest_mirrors_and_public_url_validation(self):
        manifest = {
            'archive': {'name': 'fixture.zip', 'bytes': 1024, 'sha256': 'a'*64, 'mirrors': [
                {'id': 'github-release', 'url': 'https://github.com/example/app/releases/download/v1/fixture.zip'},
                {'id': 'ghfast', 'url': 'https://ghfast.top/example/fixture.zip', 'priority': 0},
            ]},
            'mirror_bases': [
                {'id': 'r2', 'base_url': 'https://download.example.org/v1/', 'priority': 0},
                {'id': 'modelscope', 'base_url': 'https://modelscope.cn/datasets/example/test/resolve/' + 'f'*40, 'priority': 50},
            ],
        }
        with tempfile.TemporaryDirectory(dir=APP/'work', ignore_cleanup_errors=True) as temporary:
            data = Path(temporary)/'test.json'
            data.write_text(json.dumps(manifest), encoding='utf-8')
            result = self.run_harness('catalog', data)
            self.assertEqual(result.returncode, 0, result.stderr)
            lines = result.stdout.splitlines()
            urls = json.loads(lines[0])
            self.assertEqual([url.split('/')[2] for url in urls[:3]],
                             ['modelscope.cn', 'download.example.org', 'github.com'])
            self.assertFalse(any('ghfast.top' in url for url in urls))
            self.assertTrue(any(url.startswith('https://api.gitproxy.dev/github.com/') for url in urls))
            self.assertEqual(lines[1], 'Cloudflare R2')
            for bad in ('http://download.example.org/a', 'https://127.0.0.1/a', 'https://host.internal/a',
                        'https://download.example.org/%252e%252e/a', 'https://download.example.org/a?x=1'):
                manifest['mirror_bases'][0]['base_url'] = bad
                data.write_text(json.dumps(manifest), encoding='utf-8')
                result = self.run_harness('catalog', data)
                self.assertNotEqual(result.returncode, 0)
                self.assertNotIn(bad, result.stderr)

    def test_06_slow_route_disconnect_and_checksum_fail_over(self):
        payload = bytes(range(256))*2048
        pin = _sha256(payload)
        for mode in ('slow', 'drop', 'corrupt', 'dirty-drop'):
            with (self.subTest(mode=mode), serve(payload) as (port, requests),
                  serve(payload, '127.0.0.2') as (backup_port, backup_requests),
                  tempfile.TemporaryDirectory(dir=APP/'work', ignore_cleanup_errors=True) as temp):
                target = Path(temp)/'fixture.bin'
                urls = f'http://127.0.0.1:{port}/{mode}|http://127.0.0.2:{backup_port}/good'
                started = time.monotonic()
                result = self.run_harness('download', target, len(payload), pin, urls)
                elapsed = time.monotonic() - started
                self.assertEqual(result.returncode, 0, (result.stderr, requests, backup_requests))
                outcome = json.loads(result.stdout)
                routes = ['/' + mode, '/good']
                if mode == 'dirty-drop':
                    routes.append('/good')
                self.assertEqual(outcome['routes'], routes)
                self.assertEqual(target.read_bytes(), payload)
                self.assertFalse(target.with_suffix('.bin.part.state.json').exists())
                copied = backup_bytes(backup_requests)
                reused = len(payload) - copied
                if mode == 'slow':
                    self.assertEqual(outcome['demoted'], ['127.0.0.1'])
                    self.assertLess(elapsed, 5)
                if mode in ('slow', 'drop'):
                    self.assertLess(0, reused)
                    self.assertLess(reused, len(payload))
                elif mode == 'corrupt':
                    self.assertEqual(reused, 0)
                else:
                    self.assertLess(len(payload), copied)
                    self.assertLess(copied, 2 * len(payload))
                    continue
                print('MIRROR_METRIC ' + json.dumps({
                    'engine': 'csharp', 'scenario': mode, 'size': len(payload), 'retained_bytes': reused,
                    'backup_bytes': copied, 'seconds': round(elapsed, 3), 'sha256': pin,
                    'demoted': bool(outcome['demoted']),
                }), flush=True)

    def test_07_single_slow_route_completes_without_slow_abort(self):
        payload = bytes(range(256)) * 64
        pin = _sha256(payload)
        with serve(payload) as (port, requests), tempfile.TemporaryDirectory(dir=APP / 'work', ignore_cleanup_errors=True) as temp:
            target = Path(temp) / 'single_slow.bin'
            result = self.run_harness('download', target, len(payload), pin, f'http://127.0.0.1:{port}/slow')
            self.assertEqual(result.returncode, 0, (result.stderr, requests))
            outcome = json.loads(result.stdout)
            self.assertEqual(outcome['routes'], ['/slow'])
            self.assertEqual(outcome['demoted'], [])
            self.assertEqual(target.read_bytes(), payload)

    def test_08_zero_copy_in_place_upgrade_and_rollback(self):
        if os.name != 'nt' or not self.exe_path:
            self.skipTest('Windows .NET 4.8 csc.exe required')
        with tempfile.TemporaryDirectory(dir=APP / 'work', ignore_cleanup_errors=True) as tmp:
            base = Path(tmp)
            target_dir = base / 'VWA-Live'
            # Seed existing 3.0.0 installation with user jobs, presets, optional models, Qwen weight & obsolete file
            (target_dir / 'jobs/song_keep').mkdir(parents=True)
            (target_dir / 'jobs/song_keep/vocal.wav').write_bytes(b'RIFF-user-audio')
            (target_dir / 'user-presets').mkdir(parents=True)
            (target_dir / 'user-presets/custom.json').write_text('{"id":"p1"}', encoding='utf-8')
            (target_dir / 'dependencies/optional/bs-roformer').mkdir(parents=True)
            (target_dir / 'dependencies/optional/bs-roformer/model.bin').write_bytes(b'roformer-weights')
            qwen_rel = 'dependencies/vocal2midi/experiments/Qwen3-ASR-1.7B-dml/qwen3_asr_llm.f16.gguf'
            (target_dir / qwen_rel).parent.mkdir(parents=True)
            (target_dir / qwen_rel).write_bytes(b'old-user-qwen')
            (target_dir / 'obsolete_v3_file.dll').write_bytes(b'stale-v3-binary')
            (target_dir / 'version.json').write_text(json.dumps({'version': '3.0.0'}), encoding='utf-8')
            (target_dir / 'config.json').write_text(json.dumps({
                'python': str(target_dir / 'old-python.exe'),
                'theme': 'light',
                'user_pref': 'keep_me',
            }), encoding='utf-8')

            # Build split v4.0.0 JPN upgrade package (no Qwen bundled -> must move user's existing Qwen weight!)
            jpn_zip = base / 'VWA-Windows-x64-JPN.zip'
            jpn_bytes = _make_portable_zip(jpn_zip, version='4.0.0', include_qwen=False, pad_bytes=32000)
            mid = len(jpn_bytes) // 2
            p1, p2 = jpn_bytes[:mid], jpn_bytes[mid:]
            meta = {
                'version': '4.0.0',
                'portable_variants': {
                    'jpn': {
                        'variant': 'jpn',
                        'version': '4.0.0',
                        'archive': {'name': 'VWA-Windows-x64-JPN.zip', 'bytes': len(jpn_bytes), 'sha256': _sha256(jpn_bytes)},
                        'parts': [
                            {'name': 'VWA-Windows-x64-JPN.zip.001', 'bytes': len(p1), 'sha256': _sha256(p1)},
                            {'name': 'VWA-Windows-x64-JPN.zip.002', 'bytes': len(p2), 'sha256': _sha256(p2)},
                        ],
                    }
                },
            }
            srv, url, _stats = _start_range_server({
                'release-assets.json': json.dumps(meta).encode('utf-8'),
                'VWA-Windows-x64-JPN.zip.001': p1,
                'VWA-Windows-x64-JPN.zip.002': p2,
            })
            try:
                res = subprocess.run(
                    [
                        str(self.exe_path), '--headless', '--version', '4.0.0', '--variant', 'jpn',
                        '--manifest-base', url, '--target-dir', str(target_dir),
                        '--no-shortcuts', '--no-launch',
                    ],
                    capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=90,
                )
            finally:
                srv.shutdown()
                srv.server_close()

            self.assertEqual(res.returncode, 0, f'In-place upgrade failed:\n{res.stdout}\n{res.stderr}')
            self.assertEqual(json.loads((target_dir / 'version.json').read_text(encoding='utf-8'))['version'], '4.0.0')
            self.assertFalse((target_dir / 'obsolete_v3_file.dll').exists())
            self.assertEqual((target_dir / 'jobs/song_keep/vocal.wav').read_bytes(), b'RIFF-user-audio')
            self.assertEqual((target_dir / 'user-presets/custom.json').read_text(encoding='utf-8'), '{"id":"p1"}')
            self.assertEqual((target_dir / 'dependencies/optional/bs-roformer/model.bin').read_bytes(), b'roformer-weights')
            self.assertEqual((target_dir / qwen_rel).read_bytes(), b'old-user-qwen')
            merged_cfg = json.loads((target_dir / 'config.json').read_text(encoding='utf-8'))
            self.assertEqual(merged_cfg['theme'], 'light')
            self.assertEqual(merged_cfg['user_pref'], 'keep_me')
            self.assertEqual(merged_cfg['python'], '@/dependencies/vocal2midi/python/python.exe')
            receipt = json.loads((target_dir / 'cache/updates/migration-receipt.json').read_text(encoding='utf-8'))
            self.assertEqual(receipt['mode'], 'in_place_move')
            self.assertTrue(receipt['backup_retained'])
            self.assertTrue(receipt['summary']['config_migrated'])
            backups = list(base.glob('VWA-Live.old-*'))
            self.assertEqual(len(backups), 1, 'Residual old-root files must be retained as a safety backup')
            backup = backups[0]
            self.assertEqual(Path(receipt['backup_root']), backup)
            self.assertEqual(Path(receipt['source_root']), backup)
            self.assertEqual(receipt['source_version'], '3.0.0')
            self.assertTrue((backup / 'obsolete_v3_file.dll').is_file(),
                            'Unknown files outside the migration whitelist must survive in the retained backup')
            self.assertEqual((backup / 'obsolete_v3_file.dll').read_bytes(), b'stale-v3-binary')
            self.assertEqual(json.loads((backup / 'config.json').read_text(encoding='utf-8'))['user_pref'], 'keep_me')
            self.assertIn(backup.name, res.stdout, 'The successful completion message must tell the user where the backup is')
            # Only disposable installer cache is removed automatically. The rollback backup is kept.
            self.assertFalse((base / '.vwa-installer-cache').exists())

    def test_09_unrecognized_nonempty_container_is_rejected_without_touching_it(self):
        """A folder containing an older install in a child directory is not itself an upgrade root."""
        if os.name != 'nt' or not self.exe_path:
            self.skipTest('Windows .NET 4.8 csc.exe required')
        with tempfile.TemporaryDirectory(dir=APP / 'work', ignore_cleanup_errors=True) as tmp:
            base = Path(tmp)
            container = base / 'VWA'
            old_root = container / 'VWA4.0.0beta5' / 'VWA'
            old_job = old_root / 'jobs' / 'Local_20261208-213301-513176'
            (old_job / 'input').mkdir(parents=True)
            (old_job / 'audio').mkdir()
            (old_root / 'VWA.exe').write_bytes(b'old-vwa-beta5-launcher')
            (old_root / 'version.json').write_text(json.dumps({'version': '4.0.0-beta.5'}), encoding='utf-8')
            fixtures = {
                old_job / 'input' / 'source.flac': b'original-lossless-input',
                old_job / 'audio' / 'vocals.wav': b'RIFF-user-vocals',
                old_job / 'audio' / 'instrumental.wav': b'RIFF-user-instrumental',
                old_root / 'user-presets' / 'my-voice.json': b'{"id":"keep-me"}',
                old_root / 'config.json': b'{"theme":"light","custom":777}',
                container / 'unrelated-notes.txt': b'do not delete this either',
            }
            (old_root / 'user-presets').mkdir()
            for path, data in fixtures.items():
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(data)

            archive_name = 'VWA-Windows-x64-Core.zip'
            package = _make_portable_zip(base / archive_name, version='4.0.2', include_qwen=False, pad_bytes=32000)
            files = {
                'release-assets.json': json.dumps({'version': '4.0.2'}).encode('utf-8'),
                'portable-metadata-core.json': json.dumps({
                    'version': '4.0.2', 'variant': 'core',
                    'archive': {'name': archive_name, 'bytes': len(package), 'sha256': _sha256(package)},
                }).encode('utf-8'),
                archive_name: package,
            }
            srv, url, _stats = _start_range_server(files)
            try:
                result = subprocess.run(
                    [
                        str(self.exe_path), '--headless', '--manifest-base', url, '--version', '4.0.2',
                        '--variant', 'core', '--target-dir', str(container), '--lang', 'en',
                        '--route', 'direct', '--proxy-mode', 'direct', '--no-launch', '--no-shortcuts',
                    ],
                    capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=60,
                )
            finally:
                srv.shutdown()
                srv.server_close()

            self.assertNotEqual(result.returncode, 0, 'Installer must reject an unrecognized non-empty parent folder')
            self.assertIn('not a recognized VWA installation', result.stderr)
            self.assertIn(str(old_root), result.stderr, 'Error message should hint the detected nested VWA root')
            for path, data in fixtures.items():
                self.assertEqual(path.read_bytes(), data, f'Original file changed or lost: {path}')
            self.assertEqual(json.loads((old_root / 'version.json').read_text(encoding='utf-8'))['version'], '4.0.0-beta.5')
            self.assertFalse((container / 'VWA.exe').exists(), 'The parent must not be replaced by the new program')
            self.assertFalse((container / 'cache/updates/migration-receipt.json').exists())
            self.assertEqual(list(base.glob('VWA.old-*')), [])
            self.assertEqual(list(base.glob('.*.staging-*')), [])
            self.assertFalse((base / '.vwa-installer-cache').exists(), 'Reject before downloading or staging program files')


if __name__ == '__main__':
    unittest.main()
