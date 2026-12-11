using System.Net;
using System.Net.Sockets;
using System.Security.Cryptography;
using System.Text.RegularExpressions;
using Velopack;
using Velopack.Logging;
using Velopack.Sources;

namespace VwaLauncher;

/// <summary>
/// Multi-mirror Velopack IUpdateSource: ModelScope-first with ordered mirror failover,
/// manual hop-by-hop SSRF-validated redirects, immutable ModelScope commit-SHA pinning,
/// system/direct/custom proxy support, and streaming SHA-256 verification before atomic promotion.
/// </summary>
public sealed class ModelScopeMirrorUpdateSource : IUpdateSource, IDisposable
{
    private const int MaxRedirects = 8;
    private static readonly Regex ImmutableModelScopePathRegex = new(
        @"/resolve/[0-9a-fA-F]{40}(/|$)",
        RegexOptions.Compiled | RegexOptions.CultureInvariant);

    private readonly IReadOnlyList<string> _baseUrls;
    private readonly HttpClient _http;
    private readonly List<string> _trace = new();
    private readonly bool _allowLoopbackFeeds;
    private readonly bool _requireImmutableModelScopeAssets;

    public IReadOnlyList<string> RouteTrace => _trace;
    public long LastDownloadedBytes { get; private set; }
    public string LastDownloadedFile { get; private set; } = string.Empty;
    public string LastSuccessfulBase { get; private set; } = string.Empty;

    public ModelScopeMirrorUpdateSource(
        IEnumerable<string> baseUrls,
        string? proxyMode = "system",
        string? proxyUrl = null,
        int timeoutSeconds = 30,
        bool allowLoopbackFeeds = false,
        bool requireImmutableModelScopeAssets = false)
    {
        _allowLoopbackFeeds = allowLoopbackFeeds;
        _requireImmutableModelScopeAssets = requireImmutableModelScopeAssets;
        _baseUrls = baseUrls
            .Select(u => (u ?? string.Empty).Trim().TrimEnd('/'))
            .Where(u => u.Length > 0)
            .Distinct(StringComparer.OrdinalIgnoreCase)
            .ToList();
        if (_baseUrls.Count == 0)
            throw new ArgumentException("At least one mirror base URL is required.", nameof(baseUrls));

        foreach (var raw in _baseUrls)
        {
            if (!Uri.TryCreate(raw, UriKind.Absolute, out var parsed))
                throw new ArgumentException($"Invalid update feed base URL: {raw}", nameof(baseUrls));
            ValidateInitialUri(parsed, _allowLoopbackFeeds || IsLoopbackHost(parsed.Host));
        }

        var handler = new HttpClientHandler
        {
            // Enforce manual hop-by-hop redirect validation to prevent SSRF & scheme downgrades.
            AllowAutoRedirect = false,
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

    public static bool IsModelScopeHost(string host)
    {
        var clean = (host ?? string.Empty).Trim().TrimEnd('.').ToLowerInvariant();
        return clean == "modelscope.cn" || clean.EndsWith(".modelscope.cn", StringComparison.Ordinal);
    }

    public static bool IsImmutableModelScopeUrl(Uri uri)
    {
        if (uri is null || !IsModelScopeHost(uri.Host))
            return false;
        return ImmutableModelScopePathRegex.IsMatch(uri.AbsolutePath);
    }

    public static bool IsLoopbackHost(string host)
    {
        var clean = (host ?? string.Empty).Trim().Trim('[', ']').ToLowerInvariant();
        if (clean is "localhost" or "127.0.0.1" or "::1")
            return true;
        return IPAddress.TryParse(clean, out var ip) && IPAddress.IsLoopback(ip);
    }

    public static bool IsBlockedIpAddress(IPAddress ip)
    {
        if (ip.IsIPv4MappedToIPv6)
            ip = ip.MapToIPv4();
        if (IPAddress.IsLoopback(ip) || ip.Equals(IPAddress.Any) || ip.Equals(IPAddress.IPv6Any))
            return true;

        var bytes = ip.GetAddressBytes();
        if (ip.AddressFamily == AddressFamily.InterNetwork && bytes.Length == 4)
        {
            byte a = bytes[0], b = bytes[1];
            if (a == 0 || a == 10 || a == 127) return true;                     // 0/8, 10/8, 127/8
            if (a == 100 && b >= 64 && b <= 127) return true;                   // 100.64.0.0/10 CGNAT
            if (a == 169 && b == 254) return true;                              // 169.254.0.0/16 link-local / cloud metadata
            if (a == 172 && b >= 16 && b <= 31) return true;                    // 172.16.0.0/12
            if (a == 192 && b == 168) return true;                              // 192.168.0.0/16
            if (a >= 224) return true;                                          // multicast / reserved
            return false;
        }
        if (ip.AddressFamily == AddressFamily.InterNetworkV6 && bytes.Length == 16)
        {
            if (ip.IsIPv6LinkLocal || ip.IsIPv6SiteLocal || ip.IsIPv6Multicast) return true;
            if ((bytes[0] & 0xFE) == 0xFC) return true;                         // fc00::/7 ULA
            return false;
        }
        return true;
    }

    public static void ValidateInitialUri(Uri uri, bool allowLoopback = false)
    {
        if (uri is null || !uri.IsAbsoluteUri)
            throw new InvalidDataException("Update URL must be an absolute URI.");
        if (!string.IsNullOrEmpty(uri.UserInfo))
            throw new InvalidDataException("Update URL must not embed credentials.");

        bool loopback = IsLoopbackHost(uri.Host);
        if (loopback)
        {
            if (!allowLoopback)
                throw new InvalidDataException($"Loopback update URL is blocked: {uri.Host}");
            if (uri.Scheme != Uri.UriSchemeHttp && uri.Scheme != Uri.UriSchemeHttps)
                throw new InvalidDataException($"Unsupported loopback URL scheme: {uri.Scheme}");
            return;
        }

        if (uri.Scheme != Uri.UriSchemeHttps)
            throw new InvalidDataException($"Public update URL must use HTTPS: {uri.Scheme}");
        if (IPAddress.TryParse(uri.Host, out var literalIp) && IsBlockedIpAddress(literalIp))
            throw new InvalidDataException($"Private or reserved IP update host blocked: {uri.Host}");
    }

    public static void ValidateRedirectTarget(Uri origin, Uri target, bool allowLoopbackOrigin = false)
    {
        bool originIsLoopback = allowLoopbackOrigin && IsLoopbackHost(origin.Host);
        if (!originIsLoopback && IsLoopbackHost(target.Host))
            throw new InvalidDataException($"Public update origin must not redirect to loopback host: {target.Host}");
        ValidateInitialUri(target, allowLoopback: originIsLoopback);
    }

    private static async Task EnsureHostResolvesPublicAsync(Uri target, bool allowLoopback, CancellationToken ct)
    {
        if (allowLoopback && IsLoopbackHost(target.Host))
            return;
        if (IPAddress.TryParse(target.Host, out var literalIp))
        {
            if (IsBlockedIpAddress(literalIp))
                throw new InvalidDataException($"Blocked non-public IP address: {literalIp}");
            return;
        }
        IPAddress[] addresses;
        try
        {
            addresses = await Dns.GetHostAddressesAsync(target.Host, ct).ConfigureAwait(false);
        }
        catch (SocketException)
        {
            // When using an explicit HTTP proxy, local DNS may not resolve external hosts;
            // the proxy performs resolution, so literal IP checks above still hold.
            return;
        }
        foreach (var addr in addresses)
        {
            if (IsBlockedIpAddress(addr))
                throw new InvalidDataException($"Host '{target.Host}' resolved to non-public IP {addr}.");
        }
    }

    private async Task<HttpResponseMessage> SendValidatedAsync(
        Uri initialUri,
        HttpCompletionOption completion,
        CancellationToken ct)
    {
        bool allowLoopback = _allowLoopbackFeeds || IsLoopbackHost(initialUri.Host);
        ValidateInitialUri(initialUri, allowLoopback);
        Uri current = initialUri;

        for (int hop = 0; hop <= MaxRedirects; hop++)
        {
            await EnsureHostResolvesPublicAsync(current, allowLoopback, ct).ConfigureAwait(false);
            using var req = new HttpRequestMessage(HttpMethod.Get, current);
            var resp = await _http.SendAsync(req, completion, ct).ConfigureAwait(false);
            int code = (int)resp.StatusCode;
            if (code is not (301 or 302 or 303 or 307 or 308))
                return resp;

            using (resp)
            {
                var location = resp.Headers.Location
                    ?? throw new InvalidDataException($"Redirect ({code}) missing Location header from {current}");
                var next = location.IsAbsoluteUri ? location : new Uri(current, location);
                ValidateRedirectTarget(initialUri, next, allowLoopbackOrigin: allowLoopback);
                _trace.Add($"REDIRECT {code} -> {next.Host}");
                current = next;
            }
        }
        throw new IOException($"Exceeded maximum redirect hops ({MaxRedirects}) for {initialUri}.");
    }

    public static IReadOnlyList<string> DefaultFeedBases(string channel, string source, string? modelScopeCommitSha = null)
    {
        var ch = string.Equals(channel, "beta", StringComparison.OrdinalIgnoreCase) ? "beta" : "stable";
        var sha = (modelScopeCommitSha ?? Environment.GetEnvironmentVariable("VWA_MODELSCOPE_VELOPACK_COMMIT") ?? string.Empty).Trim();
        var modelScopeRef = Regex.IsMatch(sha, "^[0-9a-fA-F]{40}$") ? sha : "master";
        var modelscope = $"https://www.modelscope.cn/datasets/Transilent/vwa-release-mirror/resolve/{modelScopeRef}/velopack/{ch}";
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
                using var resp = await SendValidatedAsync(new Uri(url), HttpCompletionOption.ResponseHeadersRead, CancellationToken.None).ConfigureAwait(false);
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
            var parsedUri = new Uri(url);
            if (_requireImmutableModelScopeAssets && IsModelScopeHost(parsedUri.Host) && !IsImmutableModelScopeUrl(parsedUri))
            {
                _trace.Add($"ASSET SKIP MUTABLE MODELSCOPE {url}");
                lastError = new InvalidDataException($"Mutable ModelScope binary URL rejected (commit SHA required): {url}");
                continue;
            }
            var tmpFile = localFile + ".part";
            try
            {
                _trace.Add($"ASSET TRY {url}");
                using var resp = await SendValidatedAsync(parsedUri, HttpCompletionOption.ResponseHeadersRead, cancelToken).ConfigureAwait(false);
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
