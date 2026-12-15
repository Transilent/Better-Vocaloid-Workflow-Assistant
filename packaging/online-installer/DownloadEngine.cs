using System;
using VwaMigration;
using System.Collections;
using System.Collections.Generic;
using System.Diagnostics;
using System.Globalization;
using System.IO;
using System.IO.Compression;
using System.Net;
using System.Net.Http;
using System.Net.Http.Headers;
using System.Security.Cryptography;
using System.Text;
using System.Threading;
using System.Threading.Tasks;
using System.Web.Script.Serialization;

namespace VwaOnlineInstaller
{
    internal sealed class InstallProgress
    {
        public int Stage; // 0=idle, 1=download, 2=verify/merge, 3=extract, 4=finish
        public long DoneBytes;
        public long TotalBytes;
        public double Percent;
        public double SpeedBps;
        public string ActiveRoute;
        public int Workers;
        public string Message;
    }

    internal sealed class InstallOptions
    {
        public string Variant = "full";
        public string TargetDir;
        public string RouteSource = "auto";
        public string ProxyMode = "system";
        public string ProxyUrl = "";
        public int Workers = 4;
        public int ChunkBytes = 16 * 1024 * 1024;
        public long ParallelMinBytes = 8 * 1024 * 1024;
        public long MinRateBytesPerSecond = 300 * 1024;
        public double SlowGraceSeconds = 10.0;
        public double SlowWindowSeconds = 8.0;
        public bool CreateStartMenu = true;
        public bool CreateDesktop = true;
        public bool LaunchAfter = true;
        public string ManifestBaseOverride = "";
    }

    internal static class DownloadEngine
    {
        private static readonly TimeSpan StallTimeout = TimeSpan.FromSeconds(25);
        private const double FirstByteTimeoutSeconds = 8;

        static DownloadEngine()
        {
            // Enable TLS 1.2 (3072) and TLS 1.3 (12288) on .NET Framework 4.8.
            try { ServicePointManager.SecurityProtocol = (SecurityProtocolType)3072 | (SecurityProtocolType)12288; }
            catch (Exception) { ServicePointManager.SecurityProtocol = (SecurityProtocolType)3072; }
            ServicePointManager.DefaultConnectionLimit = 16;
            ServicePointManager.Expect100Continue = false;
        }

        public static HttpClient CreateHttpClient(string proxyMode, string proxyUrl)
        {
            var handler = new HttpClientHandler
            {
                AllowAutoRedirect = false,
                AutomaticDecompression = DecompressionMethods.None
            };
            string mode = (proxyMode ?? "system").Trim().ToLowerInvariant();
            if (mode == "direct")
            {
                handler.UseProxy = false;
                handler.Proxy = null;
            }
            else if (mode == "custom")
            {
                Uri parsed;
                if (!Uri.TryCreate((proxyUrl ?? "").Trim(), UriKind.Absolute, out parsed)
                    || (parsed.Scheme != Uri.UriSchemeHttp && parsed.Scheme != Uri.UriSchemeHttps))
                {
                    handler.Dispose();
                    throw new ArgumentException(I18n.T("err_invalid_proxy"));
                }
                handler.UseProxy = true;
                handler.Proxy = new WebProxy(parsed);
            }
            else
            {
                handler.UseProxy = true;
                handler.Proxy = WebRequest.DefaultWebProxy;
            }
            var client = new HttpClient(handler);
            client.Timeout = StallTimeout;
            client.DefaultRequestHeaders.TryAddWithoutValidation("User-Agent", ReleaseCatalog.UserAgent);
            return client;
        }

        public static string ComputeSha256(string filePath, CancellationToken ct)
        {
            using (var sha = SHA256.Create())
            using (var fs = new FileStream(filePath, FileMode.Open, FileAccess.Read, FileShare.Read, 1024 * 1024))
            {
                byte[] buffer = new byte[2 * 1024 * 1024];
                int read;
                while ((read = fs.Read(buffer, 0, buffer.Length)) > 0)
                {
                    ct.ThrowIfCancellationRequested();
                    sha.TransformBlock(buffer, 0, read, null, 0);
                }
                sha.TransformFinalBlock(new byte[0], 0, 0);
                return BytesToHex(sha.Hash);
            }
        }

        private static string BytesToHex(byte[] hash)
        {
            var sb = new StringBuilder(hash.Length * 2);
            for (int i = 0; i < hash.Length; i++) sb.Append(hash[i].ToString("x2", CultureInfo.InvariantCulture));
            return sb.ToString();
        }

        public static async Task ExecuteInstallAsync(
            HttpClient client,
            PortableVariantPlan plan,
            InstallOptions opts,
            Action<InstallProgress> report,
            CancellationToken ct)
        {
            string targetDir = Path.GetFullPath((opts.TargetDir ?? "").Trim());
            if (string.IsNullOrEmpty(targetDir))
                throw new ArgumentException(I18n.T("err_invalid_dir"));

            string parentDir = Path.GetDirectoryName(targetDir);
            if (string.IsNullOrEmpty(parentDir))
                throw new ArgumentException(I18n.T("err_invalid_dir"));
            Directory.CreateDirectory(parentDir);
            if (Directory.Exists(targetDir))
            {
                MigrationEngine.CheckUpgradeTarget(targetDir);
                if (Directory.GetFileSystemEntries(MigrationEngine.LongPath(targetDir)).Length > 0)
                {
                    // Fail before downloading or creating any staging/cache files. In particular,
                    // a parent folder containing an older installation is not an upgrade root.
                    MigrationEngine.RequireRecognizedUpgradeRoot(targetDir);
                }
            }

            // Preflight disk space check:
            // With immediate part deletion after merge + immediate zip deletion after extract + zero-copy in-place move
            // of user data/models, peak extra space is ~2.05x archive (multi-part merge) or ~1.85x archive (single zip) + 256 MiB.
            // User jobs & models on same drive require 0 bytes of duplicate space!
            long freeBytes = WindowsIntegration.GetAvailableFreeSpace(parentDir);
            double multiplier = plan.Parts.Count > 1 ? 2.05 : 1.85;
            long needBytes = (long)(plan.TotalBytes * multiplier) + (256L * 1024L * 1024L);
            if (freeBytes > 0 && freeBytes < needBytes)
            {
                throw new IOException(I18n.F("err_disk_space",
                    ReleaseCatalog.FormatBytes(freeBytes), ReleaseCatalog.FormatBytes(needBytes)));
            }

            string cacheBase = Path.Combine(parentDir, ".vwa-installer-cache");
            string cacheRoot = Path.Combine(cacheBase, plan.Version + "-" + plan.Variant);
            Directory.CreateDirectory(cacheRoot);

            bool isLocal = !string.IsNullOrEmpty(opts.ManifestBaseOverride);
            var sw = Stopwatch.StartNew();
            long speedSampleBytes = 0;
            double speedSampleSec = 0;
            double currentSpeed = 0;
            string activeRoute = "";

            Action<int, long, long, string> emit = delegate (int stage, long done, long total, string msg)
            {
                double nowSec = sw.Elapsed.TotalSeconds;
                if (stage == 1 && nowSec - speedSampleSec >= 0.45)
                {
                    long delta = done - speedSampleBytes;
                    if (delta >= 0) currentSpeed = delta / (nowSec - speedSampleSec);
                    speedSampleBytes = done;
                    speedSampleSec = nowSec;
                }
                else if (stage != 1)
                {
                    currentSpeed = 0;
                }
                double pct = total > 0 ? Math.Min(100.0, (done * 100.0) / total) : 0.0;
                report(new InstallProgress
                {
                    Stage = stage,
                    DoneBytes = done,
                    TotalBytes = total,
                    Percent = pct,
                    SpeedBps = currentSpeed,
                    ActiveRoute = activeRoute,
                    Workers = Math.Max(1, opts.Workers),
                    Message = msg
                });
            };

            // Stage 1 & 2: Reuse already-verified merged archive on retry if present; otherwise download & merge parts.
            string preMergedArchive = Path.Combine(cacheRoot, plan.ArchiveName);
            string archivePath = null;
            if (plan.Parts.Count > 1 && File.Exists(MigrationEngine.LongPath(preMergedArchive)))
            {
                try
                {
                    var fi = new FileInfo(MigrationEngine.LongPath(preMergedArchive));
                    if (fi.Length == plan.TotalBytes)
                    {
                        emit(2, 0, plan.TotalBytes, I18n.T("status_verifying"));
                        string sha = await Task.Run(() => ComputeSha256(MigrationEngine.LongPath(preMergedArchive), ct), ct).ConfigureAwait(false);
                        if (string.Equals(sha, plan.ArchiveSha256, StringComparison.OrdinalIgnoreCase))
                        {
                            archivePath = preMergedArchive;
                            emit(2, plan.TotalBytes, plan.TotalBytes, I18n.T("status_verifying"));
                        }
                    }
                }
                catch (OperationCanceledException) { throw; }
                catch (Exception) { }
            }

            if (archivePath == null)
            {
                // Stage 1: Download all parts (parallel Range chunks + persistent resume)
                var partPaths = new List<string>();
                var demoted = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
                long completedBefore = 0;
                for (int i = 0; i < plan.Parts.Count; i++)
                {
                    ct.ThrowIfCancellationRequested();
                    AssetPart part = plan.Parts[i];
                    string destPath = Path.Combine(cacheRoot, part.Name);
                    int partIdx = i + 1;
                    int partCount = plan.Parts.Count;

                    var candidates = ReleaseCatalog.CandidateUrls(part, opts.RouteSource, isLocal);
                    long baseOffset = completedBefore;
                    Action<long> onPartBytes = delegate (long partDone)
                    {
                        emit(1, Math.Min(plan.TotalBytes, baseOffset + partDone), plan.TotalBytes,
                            I18n.F("status_downloading", partIdx, partCount, part.Name));
                    };

                    await DownloadOnePartAsync(
                        client, part, destPath, candidates, opts, onPartBytes, ct,
                        url => activeRoute = ReleaseCatalog.RouteLabel(url, part), demoted).ConfigureAwait(false);

                    partPaths.Add(destPath);
                    completedBefore += part.Bytes;
                }

                // Stage 2: Merge split parts (if > 1) and verify full archive SHA-256
                if (partPaths.Count == 1 && string.Equals(Path.GetFileName(partPaths[0]), plan.ArchiveName, StringComparison.OrdinalIgnoreCase))
                {
                    archivePath = partPaths[0];
                    emit(2, plan.TotalBytes, plan.TotalBytes, I18n.T("status_verifying"));
                }
                else
                {
                    archivePath = Path.Combine(cacheRoot, plan.ArchiveName);
                    await MergePartsVerifiedAsync(partPaths, archivePath, plan,
                        delegate (long done) { emit(2, done, plan.TotalBytes, I18n.F("status_merging", partPaths.Count)); },
                        ct).ConfigureAwait(false);
                    // Free split parts immediately after full-archive SHA-256 passes (reclaims ~1x archive size before extract)
                    foreach (string partFile in partPaths)
                    {
                        if (!string.Equals(partFile, archivePath, StringComparison.OrdinalIgnoreCase))
                        {
                            try { if (File.Exists(partFile)) File.Delete(partFile); } catch (Exception) { }
                        }
                    }
                }
            }

            // Stage 1b: If this release uses a base archive + small overlay hotfix, download & verify overlay_update.
            string overlayPath = null;
            if (plan.OverlayUpdate != null)
            {
                ct.ThrowIfCancellationRequested();
                overlayPath = Path.Combine(cacheRoot, plan.OverlayUpdate.Name);
                var overlayCandidates = ReleaseCatalog.CandidateUrls(plan.OverlayUpdate, opts.RouteSource, isLocal);
                var overlayDemoted = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
                Action<long> onOverlayBytes = delegate (long ovDone)
                {
                    emit(1, Math.Min(plan.OverlayUpdate.Bytes, ovDone), plan.OverlayUpdate.Bytes,
                        I18n.F("status_downloading", plan.Parts.Count + 1, plan.Parts.Count + 1, plan.OverlayUpdate.Name));
                };
                await DownloadOnePartAsync(
                    client, plan.OverlayUpdate, overlayPath, overlayCandidates, opts, onOverlayBytes, ct,
                    url => activeRoute = ReleaseCatalog.RouteLabel(url, plan.OverlayUpdate), overlayDemoted).ConfigureAwait(false);
            }

            // Stage 3: Safe Zip64 extraction into staging dir + optional overlay hotfix + zero-copy transactional in-place upgrade
            string stagingDir = Path.Combine(parentDir, "." + Path.GetFileName(targetDir) + ".staging-" + Process.GetCurrentProcess().Id);
            if (Directory.Exists(MigrationEngine.LongPath(stagingDir))) MigrationEngine.SafeDeleteTree(stagingDir);
            Directory.CreateDirectory(MigrationEngine.LongPath(stagingDir));

            bool preserveStagingOnRollback = false;
            string retainedBackup = "";
            try
            {
                string expectedArchiveVersion = !string.IsNullOrEmpty(plan.BaseVersion) ? plan.BaseVersion : plan.Version;
                ExtractZipVerified(archivePath, stagingDir, expectedArchiveVersion,
                    delegate (int done, int total) { emit(3, done, total, I18n.F("status_extracting", done, total)); },
                    ct);
                if (overlayPath != null)
                {
                    emit(3, 95, 100, I18n.T("status_verifying"));
                    ApplyOverlayUpdateVerified(overlayPath, stagingDir, plan.Version, ct);
                }

                // Keep the verified archive in cacheRoot until Stage 4 succeeds so clicking "Retry"
                // after a folder-lock error never forces re-downloading 545 MB / 5 GB from scratch.
                // Only free it early on multi-part Full when remaining disk headroom is genuinely tight.
                long postExtractFree = WindowsIntegration.GetAvailableFreeSpace(parentDir);
                bool lowDiskAfterExtract = plan.Parts.Count > 1 && postExtractFree > 0 && postExtractFree < (1024L * 1024L * 1024L);
                if (lowDiskAfterExtract)
                {
                    try { if (File.Exists(MigrationEngine.LongPath(archivePath))) File.Delete(MigrationEngine.LongPath(archivePath)); } catch (Exception) { }
                }

                // Stage 4: Zero-copy in-place upgrade if targetDir already exists, write initial config & shortcuts
                emit(4, 25, 100, I18n.T("status_migrating"));
                bool hadExistingConfig = File.Exists(MigrationEngine.LongPath(Path.Combine(targetDir, MigrationRules.ConfigFile)));
                retainedBackup = ApplyStagingToTarget(stagingDir, targetDir, opts, ct);

                emit(4, 70, 100, I18n.T("status_shortcuts"));
                // Only seed installer language/mirror/proxy on fresh installs; upgrades preserve user config.json.
                if (!hadExistingConfig)
                {
                    WindowsIntegration.WriteInitialConfigIfNeeded(targetDir, I18n.CurrentLanguage, opts.RouteSource, opts.ProxyMode, opts.ProxyUrl);
                }
                if (opts.CreateStartMenu || opts.CreateDesktop)
                {
                    WindowsIntegration.CreateShortcutsAndUninstall(
                        targetDir, plan.Version, opts.CreateStartMenu, opts.CreateDesktop);
                }

                // Best-effort silent bytecode prewarm into cache\pycache (keeps src\ free of .pyc
                // and trims cold-start latency without bloating Core ZIP archives).
                emit(4, 88, 100, I18n.T("status_shortcuts"));
                PrewarmBytecodeBestEffort(targetDir, ct);

                // Clean up temporary cache on target drive after successful install
                MigrationEngine.SafeDeleteTree(cacheRoot);
                try
                {
                    if (Directory.Exists(MigrationEngine.LongPath(cacheBase)) && Directory.GetFileSystemEntries(MigrationEngine.LongPath(cacheBase)).Length == 0)
                        Directory.Delete(MigrationEngine.LongPath(cacheBase), false);
                }
                catch (Exception) { }

                emit(4, 100, 100, string.IsNullOrEmpty(retainedBackup)
                    ? I18n.F("status_done", plan.Version)
                    : I18n.F("status_done_backup", plan.Version, retainedBackup));
            }
            catch (MigrationEngine.IncompleteRollbackException)
            {
                preserveStagingOnRollback = true;
                throw;
            }
            catch (Exception)
            {
                if (!preserveStagingOnRollback)
                    MigrationEngine.SafeDeleteTree(stagingDir);
                throw;
            }
        }

        private static void PrewarmBytecodeBestEffort(string targetDir, CancellationToken ct)
        {
            try
            {
                if (ct.IsCancellationRequested) return;
                string pythonExe = Path.Combine(targetDir, "dependencies", "vocal2midi", "python", "python.exe");
                string srcDir = Path.Combine(targetDir, "src");
                if (!File.Exists(pythonExe) || !Directory.Exists(srcDir)) return;

                string pycacheDir = Path.Combine(targetDir, "cache", "pycache");
                Directory.CreateDirectory(pycacheDir);

                var psi = new ProcessStartInfo
                {
                    FileName = pythonExe,
                    Arguments = "-c \"import compileall, sys; sys.pycache_prefix = sys.argv[1]; compileall.compile_dir(sys.argv[2], quiet=2, workers=0)\" \"" + pycacheDir + "\" \"" + srcDir + "\"",
                    WorkingDirectory = targetDir,
                    UseShellExecute = false,
                    CreateNoWindow = true,
                    WindowStyle = ProcessWindowStyle.Hidden
                };
                psi.EnvironmentVariables["PYTHONUTF8"] = "1";
                psi.EnvironmentVariables["PYTHONNOUSERSITE"] = "1";
                psi.EnvironmentVariables["PYTHONPYCACHEPREFIX"] = pycacheDir;

                using (var proc = Process.Start(psi))
                {
                    if (proc == null) return;
                    const int budgetMs = 25000;
                    int elapsed = 0;
                    while (!proc.HasExited && elapsed < budgetMs)
                    {
                        if (ct.IsCancellationRequested)
                        {
                            try { proc.Kill(); } catch (Exception) { }
                            return;
                        }
                        if (proc.WaitForExit(200)) break;
                        elapsed += 200;
                    }
                    if (!proc.HasExited)
                    {
                        try { proc.Kill(); } catch (Exception) { }
                    }
                }
            }
            catch (Exception)
            {
                // Prewarm is strictly best-effort and must never fail installation.
            }
        }

        internal sealed class SlowRouteException : IOException
        {
            public readonly double BytesPerSecond;
            public SlowRouteException(double rate) : base("Download route below the minimum sustained speed")
            {
                BytesPerSecond = rate;
            }
        }

        private sealed class RangeUnavailableException : IOException { }

        private sealed class RouteWatchdog : IDisposable
        {
            private readonly object gate = new object();
            private readonly Stopwatch clock = Stopwatch.StartNew();
            private readonly CancellationTokenSource stop;
            private readonly Timer timer;
            private readonly long minimum;
            private readonly bool hasAlternate;
            private readonly double window;
            private double edge;
            private long newlyRead;
            private bool receivedBytes;
            private double failure = -1;

            public RouteWatchdog(InstallOptions opts, CancellationToken ct, bool allowSlowAbort = true)
            {
                long configuredMinimum = opts.MinRateBytesPerSecond;
                edge = opts.SlowGraceSeconds;
                window = opts.SlowWindowSeconds;
                if (configuredMinimum < 0 || edge < 0 || window <= 0 || double.IsNaN(edge + window) ||
                    double.IsInfinity(edge + window))
                    throw new ArgumentException("Invalid download speed policy.");
                hasAlternate = allowSlowAbort;
                minimum = allowSlowAbort ? configuredMinimum : 0;
                stop = CancellationTokenSource.CreateLinkedTokenSource(ct);
                int tick = (int)Math.Max(15, Math.Min(250, window * 250));
                if (hasAlternate) timer = new Timer(Check, null, tick, tick);
            }

            public CancellationToken Token { get { return stop.Token; } }

            public void Add(int bytes)
            {
                lock (gate)
                {
                    receivedBytes = true;
                    if (clock.Elapsed.TotalSeconds >= edge) newlyRead += bytes;
                }
            }

            private void Check(object ignored)
            {
                lock (gate)
                {
                    if (failure >= 0) return;
                    double now = clock.Elapsed.TotalSeconds;
                    if (!receivedBytes && now >= FirstByteTimeoutSeconds) failure = 0;
                    else
                    {
                        if (minimum == 0 || now - edge < window) return;
                        double rate = newlyRead / (now - edge);
                        if (rate < minimum) failure = rate;
                        else { edge = now; newlyRead = 0; return; }
                    }
                }
                try { stop.Cancel(); }
                catch (ObjectDisposedException) { }
                catch (AggregateException) { }
            }

            public void TransferComplete()
            {
                if (timer != null) timer.Change(Timeout.Infinite, Timeout.Infinite);
            }

            public void ThrowIfSlow()
            {
                lock (gate)
                    if (failure >= 0) throw new SlowRouteException(failure);
            }

            public void Dispose()
            {
                // A continuation may run on the timer's cancellation thread.
                // Do not wait on that same callback during disposal.
                if (timer != null) timer.Dispose();
                stop.Dispose();
            }
        }

        private static async Task<HttpResponseMessage> ConnectAsync(HttpClient client, HttpRequestMessage request,
            CancellationToken ct)
        {
            using (var connect = CancellationTokenSource.CreateLinkedTokenSource(ct))
            {
                connect.CancelAfter(StallTimeout);
                return await ReleaseCatalog.SendPublicAsync(client, request, HttpCompletionOption.ResponseHeadersRead,
                    connect.Token).ConfigureAwait(false);
            }
        }

        private static async Task<int> ReadAsync(Stream stream, byte[] buffer, int count,
            HttpResponseMessage response, CancellationToken ct)
        {
            using (var stop = CancellationTokenSource.CreateLinkedTokenSource(ct))
            {
                // .NET Framework response streams may ignore cancellation during an active read.
                var read = stream.ReadAsync(buffer, 0, count, stop.Token);
                var timeout = Task.Delay(StallTimeout, stop.Token);
                if (await Task.WhenAny(read, timeout).ConfigureAwait(false) == read)
                {
                    stop.Cancel();
                    return await read.ConfigureAwait(false);
                }
                stop.Cancel();
                response.Dispose();
                ObserveReadFailure(read);
                ct.ThrowIfCancellationRequested();
                throw new TimeoutException("Download stalled while reading the response.");
            }
        }

        private static void ObserveReadFailure(Task read)
        {
            read.ContinueWith(task => { GC.KeepAlive(task.Exception); },
                CancellationToken.None, TaskContinuationOptions.OnlyOnFaulted | TaskContinuationOptions.ExecuteSynchronously,
                TaskScheduler.Default);
        }

        private static string RouteHost(string url)
        {
            string host = new Uri(url).Host;
            return host == "www.modelscope.cn" ? "modelscope.cn" : host;
        }

        private sealed class ChunkTransfer
        {
            private readonly int chunkBytes;
            private readonly long total;
            private readonly string sha256;
            private readonly string partial;
            private readonly string state;
            private readonly long[] lengths;
            private readonly object gate = new object();
            private readonly JavaScriptSerializer serializer = new JavaScriptSerializer();
            private long done;

            public ChunkTransfer(string partialPath, string statePath, AssetPart part, int size)
            {
                chunkBytes = Math.Max(4096, size);
                total = part.Bytes;
                sha256 = part.Sha256;
                partial = partialPath;
                state = statePath;
                lengths = new long[checked((int)((total - 1) / chunkBytes + 1))];
                long fileLength = File.Exists(partial) ? new FileInfo(partial).Length : 0;
                if (File.Exists(state))
                {
                    if (fileLength == total) Load();
                }
                else if (fileLength <= total)
                {
                    for (int i = 0; i < lengths.Length; i++) lengths[i] = Math.Max(0, Math.Min(Size(i), fileLength - Start(i)));
                }
                foreach (long length in lengths) done += length;
                // Persist cursors before preallocating so a sparse path cannot
                // be mistaken for a completed streaming transfer after a crash.
                Save();
                using (var file = new FileStream(partial, FileMode.OpenOrCreate, FileAccess.Write)) file.SetLength(total);
            }

            private long Start(int i) { return i * (long)chunkBytes; }
            private long Size(int i) { return Math.Min(chunkBytes, total - Start(i)); }

            private void Load()
            {
                try
                {
                    var saved = serializer.DeserializeObject(File.ReadAllText(state, Encoding.UTF8)) as Dictionary<string, object>;
                    if (saved == null || ReleaseCatalog.GetLong(saved, "bytes") != total ||
                        !string.Equals(ReleaseCatalog.GetString(saved, "sha256"), sha256, StringComparison.OrdinalIgnoreCase))
                        return;
                    object raw;
                    if (saved.TryGetValue("lengths", out raw) && raw is IList &&
                        ReleaseCatalog.GetLong(saved, "chunk_bytes") == chunkBytes)
                    {
                        var list = (IList)raw;
                        if (list.Count != lengths.Length) return;
                        for (int i = 0; i < lengths.Length; i++)
                        {
                            long length = Convert.ToInt64(list[i], CultureInfo.InvariantCulture);
                            if (length < 0 || length > Size(i)) throw new InvalidDataException("Invalid chunk cursor.");
                            lengths[i] = length;
                        }
                    }
                    else if (!saved.ContainsKey("lengths") && saved.TryGetValue("completed", out raw) && raw is IEnumerable)
                    {
                        foreach (object item in (IEnumerable)raw)
                        {
                            int i = Convert.ToInt32(item, CultureInfo.InvariantCulture);
                            if (i >= 0 && i < lengths.Length) lengths[i] = Size(i);
                        }
                    }
                }
                catch (Exception) { Array.Clear(lengths, 0, lengths.Length); }
            }

            private void Save()
            {
                string tmp = state + ".tmp";
                File.WriteAllText(tmp, serializer.Serialize(new Dictionary<string, object>
                {
                    { "bytes", total }, { "sha256", sha256 }, { "chunk_bytes", chunkBytes }, { "lengths", lengths }
                }), new UTF8Encoding(false));
                if (File.Exists(state)) File.Replace(tmp, state, null);
                else File.Move(tmp, state);
            }

            public void ToStreaming()
            {
                long prefix = 0;
                for (int i = 0; i < lengths.Length; i++)
                {
                    prefix += lengths[i];
                    if (lengths[i] < Size(i)) break;
                }
                using (var file = new FileStream(partial, FileMode.Open, FileAccess.Write)) file.SetLength(prefix);
                File.Delete(state);
            }

            public async Task DownloadAsync(HttpClient client, string url, int workers, RouteWatchdog watchdog,
                Action<long> onProgress)
            {
                var pending = new Queue<int>();
                for (int i = 0; i < lengths.Length; i++)
                    if (lengths[i] < Size(i)) pending.Enqueue(i);
                onProgress(done);
                int count = Math.Min(workers, pending.Count);
                using (var stopped = CancellationTokenSource.CreateLinkedTokenSource(watchdog.Token))
                {
                    Exception failure = null;
                    var tasks = new List<Task>();
                    for (int worker = 0; worker < count; worker++)
                    {
                        tasks.Add(Task.Run(async delegate
                        {
                            try
                            {
                                while (true)
                                {
                                    stopped.Token.ThrowIfCancellationRequested();
                                    int i;
                                    lock (gate)
                                    {
                                        if (pending.Count == 0) return;
                                        i = pending.Dequeue();
                                    }
                                    long start = Start(i) + lengths[i];
                                    long end = Start(i) + Size(i) - 1;
                                    using (var request = MakeRequest(url, start, end))
                                    using (var response = await ConnectAsync(client, request, stopped.Token).ConfigureAwait(false))
                                    using (stopped.Token.Register(response.Dispose))
                                    {
                                        if (response.StatusCode == HttpStatusCode.OK) throw new RangeUnavailableException();
                                        response.EnsureSuccessStatusCode();
                                        VerifyRange(response, start, end, total);
                                        using (var stream = await response.Content.ReadAsStreamAsync().ConfigureAwait(false))
                                        using (var output = new FileStream(partial, FileMode.Open, FileAccess.Write, FileShare.ReadWrite, 1))
                                        {
                                            output.Position = start;
                                            var buffer = new byte[256 * 1024];
                                            while (lengths[i] < Size(i))
                                            {
                                                int read = await ReadAsync(stream, buffer, (int)Math.Min(buffer.Length, Size(i) - lengths[i]), response, stopped.Token).ConfigureAwait(false);
                                                if (read == 0) throw new IOException("Truncated download chunk.");
                                                output.Write(buffer, 0, read);
                                                watchdog.Add(read);
                                                lock (gate)
                                                {
                                                    lengths[i] += read;
                                                    done += read;
                                                    onProgress(done);
                                                    if (lengths[i] == Size(i)) Save();
                                                }
                                            }
                                        }
                                    }
                                }
                            }
                            catch (Exception ex)
                            {
                                lock (gate) if (failure == null) failure = ex;
                                try { stopped.Cancel(); } catch (AggregateException) { }
                            }
                        }));
                    }
                    try
                    {
                        await Task.WhenAll(tasks).ConfigureAwait(false);
                        watchdog.ThrowIfSlow();
                        if (failure != null) throw failure;
                    }
                    finally { Save(); }
                }
            }
        }

        private static HttpRequestMessage MakeRequest(string url, long? start = null, long? end = null)
        {
            var request = new HttpRequestMessage(HttpMethod.Get, url);
            request.Headers.AcceptEncoding.ParseAdd("identity");
            if (start.HasValue) request.Headers.Range = new RangeHeaderValue(start, end);
            return request;
        }

        private static void VerifyRange(HttpResponseMessage response, long start, long end, long total)
        {
            var range = response.Content.Headers.ContentRange;
            if (response.StatusCode != HttpStatusCode.PartialContent || range == null ||
                !string.Equals(range.Unit, "bytes", StringComparison.OrdinalIgnoreCase) ||
                range.From != start || range.To != end || range.Length != total)
                throw new IOException("Invalid HTTP Content-Range.");
        }

        internal static async Task DownloadOnePartAsync(HttpClient client, AssetPart part, string destPath,
            List<string> orderedUrls, InstallOptions opts, Action<long> onProgress, CancellationToken ct,
            Action<string> onRoute = null, HashSet<string> demoted = null)
        {
            if (File.Exists(destPath) && new FileInfo(destPath).Length == part.Bytes)
            {
                if (string.Equals(ComputeSha256(destPath, ct), part.Sha256, StringComparison.OrdinalIgnoreCase))
                {
                    onProgress(part.Bytes);
                    return;
                }
                File.Delete(destPath);
            }
            string partial = destPath + ".part";
            string state = destPath + ".part.state.json";
            Exception failure = null;
            var routes = new List<string>();
            foreach (string url in orderedUrls)
                if (demoted == null || !demoted.Contains(RouteHost(url))) routes.Add(url);
            foreach (string url in orderedUrls)
                if (!routes.Contains(url)) routes.Add(url);
            var retriedWithoutCache = new HashSet<string>(StringComparer.Ordinal);
            for (int index = 0; index < routes.Count; index++)
            {
                string url = routes[index];
                ct.ThrowIfCancellationRequested();
                bool resumed = File.Exists(partial) && new FileInfo(partial).Length > 0;
                bool hasAlternate = index + 1 < routes.Count;
                if (onRoute != null) onRoute(url);
                using (var watchdog = new RouteWatchdog(opts, ct, allowSlowAbort: hasAlternate))
                {
                    try
                    {
                        if (opts.Workers > 1 && part.Bytes >= opts.ParallelMinBytes)
                        {
                            var chunks = new ChunkTransfer(partial, state, part, opts.ChunkBytes);
                            bool useStreaming = false;
                            try { await chunks.DownloadAsync(client, url, opts.Workers, watchdog, onProgress).ConfigureAwait(false); }
                            catch (RangeUnavailableException) { useStreaming = true; }
                            if (useStreaming)
                            {
                                chunks.ToStreaming();
                                await DownloadStreamingAsync(client, url, partial, part.Bytes, watchdog, onProgress).ConfigureAwait(false);
                            }
                        }
                        else
                        {
                            if (File.Exists(state)) new ChunkTransfer(partial, state, part, opts.ChunkBytes).ToStreaming();
                            await DownloadStreamingAsync(client, url, partial, part.Bytes, watchdog, onProgress).ConfigureAwait(false);
                        }

                        watchdog.TransferComplete();
                        if (!string.Equals(ComputeSha256(partial, ct), part.Sha256, StringComparison.OrdinalIgnoreCase))
                        {
                            File.Delete(partial);
                            File.Delete(state);
                            // A corrupt prefix is indistinguishable from a corrupt
                            // source until the current route is tried on its own.
                            if (resumed && index + 1 == routes.Count && retriedWithoutCache.Add(url))
                                routes.Add(url);
                            throw new InvalidDataException("SHA-256 verification failed for " + part.Name);
                        }
                        File.Delete(state);
                        if (File.Exists(destPath)) File.Delete(destPath);
                        File.Move(partial, destPath);
                        if (demoted != null) demoted.Remove(RouteHost(url));
                        return;
                    }
                    catch (Exception ex)
                    {
                        ct.ThrowIfCancellationRequested();
                        if (demoted != null) demoted.Add(RouteHost(url));
                        try { watchdog.ThrowIfSlow(); }
                        catch (SlowRouteException slow) { ex = slow; }
                        failure = ex;
                    }
                }
            }
            string detail = failure is InvalidDataException || failure is SlowRouteException
                ? failure.Message : (failure != null ? failure.GetType().Name : "no routes");
            throw new IOException("All download mirrors failed: " + detail);
        }

        private static async Task DownloadStreamingAsync(HttpClient client, string url, string partialPath,
            long expectedBytes, RouteWatchdog watchdog, Action<long> onProgress)
        {
            long existing = File.Exists(partialPath) ? new FileInfo(partialPath).Length : 0;
            if (existing == expectedBytes) return;
            if (existing > expectedBytes) { File.Delete(partialPath); existing = 0; }
            using (var req = MakeRequest(url, existing > 0 ? (long?)existing : null))
            using (var resp = await ConnectAsync(client, req, watchdog.Token).ConfigureAwait(false))
            using (watchdog.Token.Register(resp.Dispose))
            {
                resp.EnsureSuccessStatusCode();
                if (resp.StatusCode == HttpStatusCode.PartialContent) VerifyRange(resp, existing, expectedBytes - 1, expectedBytes);
                else if (resp.StatusCode == HttpStatusCode.OK) existing = 0;
                else throw new IOException("Unexpected download response.");
                using (var stream = await resp.Content.ReadAsStreamAsync().ConfigureAwait(false))
                using (var output = new FileStream(partialPath, existing > 0 ? FileMode.Append : FileMode.Create,
                    FileAccess.Write, FileShare.None, 256 * 1024))
                {
                    var buf = new byte[256 * 1024];
                    long written = existing;
                    onProgress(written);
                    int read;
                    while ((read = await ReadAsync(stream, buf, buf.Length, resp, watchdog.Token).ConfigureAwait(false)) > 0)
                    {
                        if (read > expectedBytes - written) throw new IOException("Download exceeds its pinned size.");
                        output.Write(buf, 0, read);
                        written += read;
                        watchdog.Add(read);
                        onProgress(written);
                    }
                    if (written != expectedBytes) throw new IOException("File size mismatch after download.");
                }
            }
        }

        private static async Task MergePartsVerifiedAsync(
            List<string> partPaths, string mergedPath, PortableVariantPlan plan, Action<long> onProgress, CancellationToken ct)
        {
            if (File.Exists(mergedPath) && new FileInfo(mergedPath).Length == plan.TotalBytes)
            {
                if (string.Equals(ComputeSha256(mergedPath, ct), plan.ArchiveSha256, StringComparison.OrdinalIgnoreCase))
                {
                    onProgress(plan.TotalBytes);
                    return;
                }
                File.Delete(mergedPath);
            }

            string tmp = mergedPath + ".merging";
            try
            {
                await Task.Run(delegate
                {
                    long written = 0;
                    using (var sha = SHA256.Create())
                    using (var outFs = new FileStream(tmp, FileMode.Create, FileAccess.Write, FileShare.None, 2 * 1024 * 1024))
                    {
                        byte[] buf = new byte[2 * 1024 * 1024];
                        foreach (string p in partPaths)
                        {
                            using (var inFs = new FileStream(p, FileMode.Open, FileAccess.Read, FileShare.Read, 2 * 1024 * 1024))
                            {
                                int n;
                                while ((n = inFs.Read(buf, 0, buf.Length)) > 0)
                                {
                                    ct.ThrowIfCancellationRequested();
                                    outFs.Write(buf, 0, n);
                                    sha.TransformBlock(buf, 0, n, null, 0);
                                    written += n;
                                    onProgress(written);
                                }
                            }
                        }
                        sha.TransformFinalBlock(new byte[0], 0, 0);
                        string actual = BytesToHex(sha.Hash);
                        if (written != plan.TotalBytes || !string.Equals(actual, plan.ArchiveSha256, StringComparison.OrdinalIgnoreCase))
                            throw new InvalidDataException("Merged archive SHA-256 verification failed.");
                    }
                    if (File.Exists(mergedPath)) File.Delete(mergedPath);
                    File.Move(tmp, mergedPath);
                }, ct).ConfigureAwait(false);
            }
            finally
            {
                try { if (File.Exists(tmp)) File.Delete(tmp); } catch (Exception) { }
            }
        }

        public static void ExtractZipVerified(
            string zipPath, string stagingDir, string expectedVersion, Action<int, int> onEntry, CancellationToken ct)
        {
            string stagingFull = Path.GetFullPath(stagingDir).TrimEnd(Path.DirectorySeparatorChar) + Path.DirectorySeparatorChar;
            using (ZipArchive archive = ZipFile.OpenRead(zipPath))
            {
                int total = Math.Max(1, archive.Entries.Count);
                var topRoots = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
                foreach (ZipArchiveEntry entry in archive.Entries)
                {
                    string norm = ValidateZipEntryName(entry.FullName);
                    string[] segs = norm.Split(new[] { '/' }, StringSplitOptions.RemoveEmptyEntries);
                    if (segs.Length > 0) topRoots.Add(segs[0]);
                }
                string stripRoot = null;
                if (topRoots.Count == 1)
                {
                    foreach (string r in topRoots)
                    {
                        if (string.Equals(r, "VWA", StringComparison.OrdinalIgnoreCase)
                            || string.Equals(r, "BVWA", StringComparison.OrdinalIgnoreCase))
                            stripRoot = r;
                    }
                }

                int idx = 0;
                foreach (ZipArchiveEntry entry in archive.Entries)
                {
                    ct.ThrowIfCancellationRequested();
                    idx++;
                    string norm = ValidateZipEntryName(entry.FullName);
                    string[] segs = norm.Split(new[] { '/' }, StringSplitOptions.RemoveEmptyEntries);
                    int startIdx = (stripRoot != null && segs.Length > 0 && string.Equals(segs[0], stripRoot, StringComparison.OrdinalIgnoreCase)) ? 1 : 0;
                    if (segs.Length <= startIdx) continue;

                    string relWin = string.Join(Path.DirectorySeparatorChar.ToString(), segs, startIdx, segs.Length - startIdx);
                    string dest = Path.GetFullPath(Path.Combine(stagingDir, relWin));
                    if (!dest.StartsWith(stagingFull, StringComparison.OrdinalIgnoreCase))
                        throw new InvalidDataException("Archive path escapes staging directory: " + entry.FullName);

                    if (entry.FullName.EndsWith("/", StringComparison.Ordinal))
                    {
                        Directory.CreateDirectory(MigrationEngine.LongPath(dest));
                    }
                    else
                    {
                        string dir = Path.GetDirectoryName(dest);
                        if (!string.IsNullOrEmpty(dir)) Directory.CreateDirectory(MigrationEngine.LongPath(dir));
                        using (Stream src = entry.Open())
                        using (var dst = new FileStream(MigrationEngine.LongPath(dest), FileMode.Create, FileAccess.Write, FileShare.None, 512 * 1024))
                            src.CopyTo(dst, 512 * 1024);
                    }
                    if (idx % 20 == 0 || idx == total) onEntry(idx, total);
                }
            }

            string verPath = Path.Combine(stagingDir, MigrationRules.VersionFile);
            if (!File.Exists(MigrationEngine.LongPath(verPath)))
                throw new InvalidDataException("Extracted archive is missing version.json.");
            if (!string.IsNullOrEmpty(expectedVersion))
            {
                var ser = new JavaScriptSerializer();
                string raw = File.ReadAllText(MigrationEngine.LongPath(verPath), Encoding.UTF8).TrimStart('\uFEFF');
                var doc = ser.DeserializeObject(raw) as Dictionary<string, object>;
                string got = ReleaseCatalog.GetString(doc, MigrationRules.VersionKey).TrimStart('v', 'V');
                string want = expectedVersion.TrimStart('v', 'V');
                if (!string.Equals(got, want, StringComparison.OrdinalIgnoreCase))
                    throw new InvalidDataException("Extracted version mismatch: expected " + want + ", got " + got);
                int majorVersion;
                if (int.TryParse(got.Split('.')[0], out majorVersion) && majorVersion >= 4 &&
                    (!File.Exists(MigrationEngine.LongPath(Path.Combine(stagingDir, "VWA.exe"))) ||
                     !File.Exists(MigrationEngine.LongPath(Path.Combine(stagingDir, "src", "launch.py"))) ||
                     !File.Exists(MigrationEngine.LongPath(Path.Combine(stagingDir, "src", "vwa", "__init__.py")))))
                    throw new InvalidDataException("Extracted archive is missing the VWA 4 application source tree.");
            }
        }

        private static bool IsSafeProgramOverlayPath(string rel)
        {
            if (string.IsNullOrEmpty(rel) || string.Equals(rel, MigrationRules.ConfigFile, StringComparison.OrdinalIgnoreCase))
                return false;
            string lower = rel.ToLowerInvariant();
            string[] blocked = { "cache/", "dependencies/", "jobs/", "models/", "publish-packages/", "runtime/", "user-presets/", "vendor/" };
            foreach (string prefix in blocked)
                if (lower.StartsWith(prefix, StringComparison.Ordinal)) return false;
            return true;
        }

        public static void ApplyOverlayUpdateVerified(
            string overlayZipPath, string stagingDir, string expectedVersion, CancellationToken ct)
        {
            string stagingFull = Path.GetFullPath(stagingDir).TrimEnd(Path.DirectorySeparatorChar) + Path.DirectorySeparatorChar;
            string manifestPath = Path.Combine(stagingDir, "dependencies", "manifest.json");
            if (!File.Exists(MigrationEngine.LongPath(manifestPath)))
                throw new InvalidDataException("Base staging archive is missing dependencies/manifest.json.");
            string stagedRuntimeSha = ComputeSha256(MigrationEngine.LongPath(manifestPath), ct);

            using (ZipArchive archive = ZipFile.OpenRead(overlayZipPath))
            {
                ZipArchiveEntry invEntry = archive.GetEntry("update-inventory.json");
                if (invEntry == null)
                    throw new InvalidDataException("Overlay update archive is missing update-inventory.json.");
                string invText;
                using (var reader = new StreamReader(invEntry.Open(), Encoding.UTF8, true))
                    invText = reader.ReadToEnd().TrimStart('\uFEFF');

                var ser = new JavaScriptSerializer { MaxJsonLength = 8 * 1024 * 1024 };
                var inv = ser.DeserializeObject(invText) as Dictionary<string, object>;
                if (inv == null)
                    throw new InvalidDataException("Invalid overlay update-inventory.json.");

                string invVer = ReleaseCatalog.GetString(inv, MigrationRules.VersionKey).TrimStart('v', 'V');
                string wantVer = (expectedVersion ?? "").TrimStart('v', 'V');
                if (!string.IsNullOrEmpty(wantVer) && !string.Equals(invVer, wantVer, StringComparison.OrdinalIgnoreCase))
                    throw new InvalidDataException("Overlay update version mismatch: expected " + wantVer + ", got " + invVer);

                string invRuntimeSha = ReleaseCatalog.GetString(inv, "runtime_sha256").ToLowerInvariant();
                if (!string.Equals(invRuntimeSha, stagedRuntimeSha, StringComparison.OrdinalIgnoreCase))
                    throw new InvalidDataException("Overlay update runtime_sha256 does not match base archive runtime.");

                object rawEntries;
                if (!inv.TryGetValue("entries", out rawEntries) || !(rawEntries is System.Collections.IList))
                    throw new InvalidDataException("Overlay update-inventory.json lacks entries.");
                var expectedEntries = new Dictionary<string, Tuple<long, string>>(StringComparer.Ordinal);
                foreach (object row in (System.Collections.IList)rawEntries)
                {
                    var d = row as Dictionary<string, object>;
                    if (d == null) throw new InvalidDataException("Invalid overlay entry record.");
                    string rel = ValidateZipEntryName(ReleaseCatalog.GetString(d, "file"));
                    long expectedBytes = ReleaseCatalog.GetLong(d, "bytes");
                    string expectedSha = ReleaseCatalog.GetString(d, "sha256").ToLowerInvariant();
                    if (!IsSafeProgramOverlayPath(rel) || expectedBytes < 0 || expectedSha.Length != 64)
                        throw new InvalidDataException("Illegal overlay entry path or checksum: " + rel);
                    expectedEntries[rel] = Tuple.Create(expectedBytes, expectedSha);
                }

                var archiveNames = new HashSet<string>(StringComparer.Ordinal);
                foreach (ZipArchiveEntry entry in archive.Entries)
                {
                    string norm = ValidateZipEntryName(entry.FullName);
                    if (norm.EndsWith("/", StringComparison.Ordinal))
                        throw new InvalidDataException("Unexpected directory entry in overlay update: " + norm);
                    if (!archiveNames.Add(norm))
                        throw new InvalidDataException("Duplicate entry in overlay update: " + norm);
                    if (norm != "update-inventory.json" && !expectedEntries.ContainsKey(norm))
                        throw new InvalidDataException("Undeclared entry in overlay update: " + norm);
                }
                if (archiveNames.Count != expectedEntries.Count + 1)
                    throw new InvalidDataException("Overlay archive members do not match update-inventory.json.");

                foreach (KeyValuePair<string, Tuple<long, string>> kv in expectedEntries)
                {
                    ct.ThrowIfCancellationRequested();
                    string rel = kv.Key;
                    ZipArchiveEntry entry = archive.GetEntry(rel);
                    if (entry == null)
                        throw new InvalidDataException("Missing overlay member: " + rel);
                    string relWin = rel.Replace('/', Path.DirectorySeparatorChar);
                    string dest = Path.GetFullPath(Path.Combine(stagingDir, relWin));
                    if (!dest.StartsWith(stagingFull, StringComparison.OrdinalIgnoreCase))
                        throw new InvalidDataException("Overlay entry escapes staging directory: " + rel);
                    string dir = Path.GetDirectoryName(dest);
                    if (!string.IsNullOrEmpty(dir)) Directory.CreateDirectory(MigrationEngine.LongPath(dir));
                    using (Stream src = entry.Open())
                    using (var dst = new FileStream(MigrationEngine.LongPath(dest), FileMode.Create, FileAccess.Write, FileShare.None, 256 * 1024))
                        src.CopyTo(dst, 256 * 1024);
                    var fi = new FileInfo(MigrationEngine.LongPath(dest));
                    if (fi.Length != kv.Value.Item1 || !string.Equals(ComputeSha256(MigrationEngine.LongPath(dest), ct), kv.Value.Item2, StringComparison.OrdinalIgnoreCase))
                        throw new InvalidDataException("Overlay member checksum mismatch: " + rel);
                }

                object rawRemoved;
                if (inv.TryGetValue("removed", out rawRemoved) && rawRemoved is System.Collections.IList)
                {
                    foreach (object row in (System.Collections.IList)rawRemoved)
                    {
                        ct.ThrowIfCancellationRequested();
                        var d = row as Dictionary<string, object>;
                        string rel = ValidateZipEntryName(ReleaseCatalog.GetString(d, "file"));
                        if (!IsSafeProgramOverlayPath(rel) || expectedEntries.ContainsKey(rel))
                            throw new InvalidDataException("Illegal overlay removal path: " + rel);
                        string dest = Path.GetFullPath(Path.Combine(stagingDir, rel.Replace('/', Path.DirectorySeparatorChar)));
                        if (!dest.StartsWith(stagingFull, StringComparison.OrdinalIgnoreCase))
                            throw new InvalidDataException("Overlay removal escapes staging directory: " + rel);
                        if (File.Exists(MigrationEngine.LongPath(dest)))
                            File.Delete(MigrationEngine.LongPath(dest));
                    }
                }
            }

            // Clear stale base portable pycache so Stage 4 prewarms fresh bytecode matching the overlay.
            string portablePycache = Path.Combine(stagingDir, "cache", "pycache", "portable");
            if (Directory.Exists(MigrationEngine.LongPath(portablePycache)))
                MigrationEngine.SafeDeleteTree(portablePycache);

            // Final verification of overlaid version.json & canonical VWA 4 layout.
            string verPath = Path.Combine(stagingDir, MigrationRules.VersionFile);
            if (!File.Exists(MigrationEngine.LongPath(verPath)))
                throw new InvalidDataException("Overlaid staging directory is missing version.json.");
            var verSer = new JavaScriptSerializer();
            var verDoc = verSer.DeserializeObject(File.ReadAllText(MigrationEngine.LongPath(verPath), Encoding.UTF8).TrimStart('\uFEFF')) as Dictionary<string, object>;
            string finalGot = ReleaseCatalog.GetString(verDoc, MigrationRules.VersionKey).TrimStart('v', 'V');
            string finalWant = (expectedVersion ?? "").TrimStart('v', 'V');
            if (!string.IsNullOrEmpty(finalWant) && !string.Equals(finalGot, finalWant, StringComparison.OrdinalIgnoreCase))
                throw new InvalidDataException("Overlaid version mismatch: expected " + finalWant + ", got " + finalGot);
            if (!File.Exists(MigrationEngine.LongPath(Path.Combine(stagingDir, "VWA.exe"))) ||
                !File.Exists(MigrationEngine.LongPath(Path.Combine(stagingDir, "src", "launch.py"))) ||
                !File.Exists(MigrationEngine.LongPath(Path.Combine(stagingDir, "src", "vwa", "__init__.py"))))
                throw new InvalidDataException("Overlaid staging directory is missing the VWA 4 application source tree.");
        }

        private static string ValidateZipEntryName(string name)
        {
            if (string.IsNullOrEmpty(name) || name.Contains("\\") || name.StartsWith("/") || name.Contains(":"))
                throw new InvalidDataException("Illegal archive entry path: " + name);
            string[] parts = name.Split('/');
            foreach (string part in parts)
                if (part == "..") throw new InvalidDataException("Path traversal entry rejected: " + name);
            return name;
        }

        private static string ApplyStagingToTarget(string stagingDir, string targetDir, InstallOptions opts, CancellationToken ct)
        {
            string targetLong = MigrationEngine.LongPath(targetDir);
            string stagingLong = MigrationEngine.LongPath(stagingDir);
            bool existing = Directory.Exists(targetLong) && Directory.GetFileSystemEntries(targetLong).Length > 0;
            if (!existing)
            {
                if (Directory.Exists(targetLong)) Directory.Delete(targetLong, false);
                Directory.Move(stagingLong, targetLong);
                return "";
            }

            // Unified zero-copy transactional in-place upgrade (O(1) same-drive move + full LIFO rollback).
            MigrationEngine.RequireRecognizedUpgradeRoot(targetDir);
            return MigrationEngine.MigrateForUpgrade(targetDir, stagingDir, targetDir, ct);
        }
    }
}
