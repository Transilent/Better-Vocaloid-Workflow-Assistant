using System.Net;
using System.Security.Cryptography;
using Velopack;
using Velopack.Logging;
using Velopack.Sources;

namespace VwaLauncher;

/// <summary>
/// Multi-mirror Velopack IUpdateSource: ModelScope-first with ordered mirror failover,
/// cross-host 302 redirect support (ModelScope CDN), system/direct/custom proxy support,
/// and streaming SHA-256 verification before atomic file promotion.
/// </summary>
public sealed class ModelScopeMirrorUpdateSource : IUpdateSource, IDisposable
{
    private readonly IReadOnlyList<string> _baseUrls;
    private readonly HttpClient _http;
    private readonly List<string> _trace = new();

    public IReadOnlyList<string> RouteTrace => _trace;
    public long LastDownloadedBytes { get; private set; }
    public string LastDownloadedFile { get; private set; } = string.Empty;
    public string LastSuccessfulBase { get; private set; } = string.Empty;

    public ModelScopeMirrorUpdateSource(
        IEnumerable<string> baseUrls,
        string? proxyMode = "system",
        string? proxyUrl = null,
        int timeoutSeconds = 30)
    {
        _baseUrls = baseUrls
            .Select(u => (u ?? string.Empty).Trim().TrimEnd('/'))
            .Where(u => u.Length > 0)
            .Distinct(StringComparer.OrdinalIgnoreCase)
            .ToList();
        if (_baseUrls.Count == 0)
            throw new ArgumentException("At least one mirror base URL is required.", nameof(baseUrls));

        var handler = new HttpClientHandler
        {
            AllowAutoRedirect = true,
            MaxAutomaticRedirections = 8,
            AutomaticDecompression = DecompressionMethods.None,
        };

        var mode = (proxyMode ?? "system").Trim().ToLowerInvariant();
        if (mode == "direct")
        {
            handler.UseProxy = false;
        }
        else if (mode == "custom" && !string.IsNullOrWhiteSpace(proxyUrl))
        {
            handler.UseProxy = true;
            handler.Proxy = new WebProxy(proxyUrl.Trim());
        }
        else
        {
            handler.UseProxy = true;
            handler.Proxy = WebRequest.DefaultWebProxy;
        }

        _http = new HttpClient(handler)
        {
            Timeout = TimeSpan.FromSeconds(Math.Clamp(timeoutSeconds, 5, 300)),
        };
        _http.DefaultRequestHeaders.UserAgent.ParseAdd("VWA-Updater/4.0");
    }

    public static IReadOnlyList<string> DefaultFeedBases(string channel, string source)
    {
        var ch = string.Equals(channel, "beta", StringComparison.OrdinalIgnoreCase) ? "beta" : "stable";
        var modelscope = $"https://www.modelscope.cn/datasets/Transilent/vwa-release-mirror/resolve/master/velopack/{ch}";
        var github = $"https://github.com/Transilent/Better-Vocaloid-Workflow-Assistant/releases/download/velopack-{ch}";

        return (source ?? "auto").Trim().ToLowerInvariant() switch
        {
            "direct" => new[] { github },
            "modelscope" => new[] { modelscope },
            _ => new[] { modelscope, github },
        };
    }

    public async Task<VelopackAssetFeed> GetReleaseFeed(
        IVelopackLogger logger,
        string? appId,
        string channel,
        Guid? stagingId = null,
        VelopackAsset? latestLocalRelease = null)
    {
        var feedName = $"releases.{channel}.json";
        Exception? lastError = null;
        foreach (var baseUrl in _baseUrls)
        {
            var url = $"{baseUrl}/{feedName}";
            try
            {
                _trace.Add($"FEED TRY {url}");
                using var resp = await _http.GetAsync(url, HttpCompletionOption.ResponseHeadersRead).ConfigureAwait(false);
                if (!resp.IsSuccessStatusCode)
                    throw new HttpRequestException($"HTTP {(int)resp.StatusCode} from {url}");
                var json = await resp.Content.ReadAsStringAsync().ConfigureAwait(false);
                var feed = VelopackAssetFeed.FromJson(json);
                LastSuccessfulBase = baseUrl;
                _trace.Add($"FEED OK {url} -> assets={feed.Assets.Length}");
                return feed;
            }
            catch (Exception ex)
            {
                lastError = ex;
                _trace.Add($"FEED FAIL {url} -> {ex.GetType().Name}: {ex.Message}");
                logger.Warn($"Mirror feed failed ({url}): {ex.Message}");
            }
        }
        throw new InvalidOperationException($"All mirror feeds failed for {feedName}.", lastError);
    }

    public async Task DownloadReleaseEntry(
        IVelopackLogger logger,
        VelopackAsset releaseEntry,
        string localFile,
        Action<int> progress,
        CancellationToken cancelToken = default)
    {
        var ordered = string.IsNullOrEmpty(LastSuccessfulBase)
            ? _baseUrls
            : _baseUrls.OrderBy(u => string.Equals(u, LastSuccessfulBase, StringComparison.OrdinalIgnoreCase) ? 0 : 1).ToList();

        Exception? lastError = null;
        foreach (var baseUrl in ordered)
        {
            var url = $"{baseUrl}/{Uri.EscapeDataString(releaseEntry.FileName)}";
            var tmpFile = localFile + ".part";
            try
            {
                _trace.Add($"ASSET TRY {url}");
                using var req = new HttpRequestMessage(HttpMethod.Get, url);
                using var resp = await _http.SendAsync(req, HttpCompletionOption.ResponseHeadersRead, cancelToken).ConfigureAwait(false);
                if (!resp.IsSuccessStatusCode)
                    throw new HttpRequestException($"HTTP {(int)resp.StatusCode} from {url}");

                var total = resp.Content.Headers.ContentLength ?? releaseEntry.Size;
                long received = 0;
                int lastPct = -1;

                var dir = Path.GetDirectoryName(localFile);
                if (!string.IsNullOrEmpty(dir))
                    Directory.CreateDirectory(dir);

                using (var src = await resp.Content.ReadAsStreamAsync(cancelToken).ConfigureAwait(false))
                using (var dst = new FileStream(tmpFile, FileMode.Create, FileAccess.Write, FileShare.None, 65536, useAsync: true))
                using (var sha = IncrementalHash.CreateHash(HashAlgorithmName.SHA256))
                {
                    var buf = new byte[65536];
                    int n;
                    while ((n = await src.ReadAsync(buf, 0, buf.Length, cancelToken).ConfigureAwait(false)) > 0)
                    {
                        await dst.WriteAsync(buf, 0, n, cancelToken).ConfigureAwait(false);
                        sha.AppendData(buf, 0, n);
                        received += n;
                        if (total > 0)
                        {
                            var pct = (int)Math.Clamp((received * 100L) / total, 0, 100);
                            if (pct != lastPct)
                            {
                                lastPct = pct;
                                progress?.Invoke(pct);
                            }
                        }
                    }
                    await dst.FlushAsync(cancelToken).ConfigureAwait(false);

                    if (!string.IsNullOrWhiteSpace(releaseEntry.SHA256))
                    {
                        var actualSha = Convert.ToHexString(sha.GetHashAndReset()).ToLowerInvariant();
                        var expectedSha = releaseEntry.SHA256.Trim().ToLowerInvariant();
                        if (!string.Equals(actualSha, expectedSha, StringComparison.Ordinal))
                            throw new InvalidDataException($"SHA-256 mismatch for {releaseEntry.FileName}: got {actualSha}, expected {expectedSha}");
                    }
                }

                File.Move(tmpFile, localFile, overwrite: true);
                LastDownloadedBytes = received;
                LastDownloadedFile = releaseEntry.FileName;
                LastSuccessfulBase = baseUrl;
                progress?.Invoke(100);
                _trace.Add($"ASSET OK {url} -> bytes={received}");
                return;
            }
            catch (OperationCanceledException)
            {
                if (File.Exists(tmpFile))
                    try { File.Delete(tmpFile); } catch { }
                throw;
            }
            catch (Exception ex)
            {
                if (File.Exists(tmpFile))
                    try { File.Delete(tmpFile); } catch { }
                lastError = ex;
                _trace.Add($"ASSET FAIL {url} -> {ex.GetType().Name}: {ex.Message}");
                logger.Warn($"Mirror asset failed ({url}): {ex.Message}");
            }
        }
        throw new InvalidOperationException($"All mirror routes failed for {releaseEntry.FileName}.", lastError);
    }

    public void Dispose() => _http.Dispose();
}
