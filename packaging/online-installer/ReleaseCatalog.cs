using VwaMigration;
using System;
using System.Collections;
using System.Collections.Generic;
using System.Globalization;
using System.IO;
using System.Net;
using System.Net.Http;
using System.Text.RegularExpressions;
using System.Threading;
using System.Threading.Tasks;
using System.Web.Script.Serialization;

namespace VwaOnlineInstaller
{
    internal sealed class AssetPart
    {
        public string Name;
        public long Bytes;
        public string Sha256;
        public string Url;
        public List<string> MirrorUrls = new List<string>();
        public Dictionary<string, string> MirrorIds = new Dictionary<string, string>(StringComparer.Ordinal);
    }

    internal sealed class PortableVariantPlan
    {
        public string Version;
        public string BaseVersion;
        public string Variant;
        public string ArchiveName;
        public long TotalBytes;
        public string ArchiveSha256;
        public List<AssetPart> Parts = new List<AssetPart>();
        public AssetPart OverlayUpdate;
        public AssetPart AppManifest;
    }

    internal sealed class ReleaseInfo
    {
        public string Version;
        public string ReleaseUrl;
        public string Notes;
        public PortableVariantPlan FullPlan;
        public PortableVariantPlan JpnPlan;
        public PortableVariantPlan CorePlan;

        public PortableVariantPlan Plan(string variant)
        {
            if (variant == "core") return CorePlan;
            if (variant == "jpn") return JpnPlan;
            return variant == "full" ? FullPlan : null;
        }
    }

    internal static class ReleaseCatalog
    {
        public const string Repo = "Transilent/Better-Vocaloid-Workflow-Assistant";
        public const string ReleasesBase = "https://github.com/" + Repo + "/releases";
        public const string ApiLatest = "https://api.github.com/repos/" + Repo + "/releases/latest";
        private const string ChannelsUrl = ReleasesBase + "/download/channels/channels.json";
        private const string ModelScopeChannelsUrl =
            "https://www.modelscope.cn/datasets/Transilent/vwa-release-mirror/resolve/master/channels/channels.json";
        internal static bool RequiresV2(string version)
        {
            Version parsed;
            return !Version.TryParse(version.Split('-')[0], out parsed) || parsed >= new Version(4, 3, 0);
        }

        internal static bool UsesSplitLayout(PortableVariantPlan plan)
        {
            return plan.AppManifest != null || RequiresV2(plan.Version);
        }

        private static readonly Regex VersionRegex = new Regex(@"^\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?$");
        public static readonly string UserAgent = "VWA-OnlineInstaller/" + MigrationRules.TargetVersion;

        private static readonly Regex Sha256Regex = new Regex("^[a-f0-9]{64}$", RegexOptions.Compiled);

        public static readonly Dictionary<string, string[]> MirrorPrefixes = new Dictionary<string, string[]>
        {
            { "auto", new[] { "", "https://api.gitproxy.dev/", "https://gh-proxy.com/" } },
            { "mirror", new[] { "https://api.gitproxy.dev/", "https://gh-proxy.com/", "" } },
            { "direct", new[] { "" } },
            { "gitproxy", new[] { "https://api.gitproxy.dev/", "https://gh-proxy.com/", "" } },
            { "gh-proxy", new[] { "https://gh-proxy.com/", "https://api.gitproxy.dev/", "" } },
            { "modelscope", new[] { "", "https://api.gitproxy.dev/", "https://gh-proxy.com/" } }
        };

        internal static string NormalizeSource(string source)
        {
            string value = (source ?? "auto").Trim().ToLowerInvariant();
            if (value == "ghfast" || value == "gh_fast" || value.StartsWith("ghfast.", StringComparison.Ordinal))
                return "mirror";
            if (value == "modelscope.cn" || value == "www.modelscope.cn") return "modelscope";
            return MirrorPrefixes.ContainsKey(value) ? value : "auto";
        }

        public static string AssetUrl(string version, string filename, string manifestBaseOverride)
        {
            if (!string.IsNullOrEmpty(manifestBaseOverride))
                return manifestBaseOverride.TrimEnd('/') + "/" + Uri.EscapeDataString(filename);
            string tag = version.StartsWith("v", StringComparison.OrdinalIgnoreCase) ? version : ("v" + version);
            return ReleasesBase + "/download/" + tag + "/" + Uri.EscapeDataString(filename);
        }

        public static List<string> CandidateUrls(string url, string source, bool isLocalOverride)
        {
            var list = new List<string>();
            if (isLocalOverride || !url.StartsWith("https://github.com/", StringComparison.OrdinalIgnoreCase))
            {
                list.Add(url);
                return list;
            }
            string[] prefixes = MirrorPrefixes[NormalizeSource(source)];
            foreach (string prefix in prefixes)
            {
                string original = prefix == "https://api.gitproxy.dev/" ? url.Substring("https://".Length) : url;
                string full = prefix + original;
                if (!list.Contains(full)) list.Add(full);
            }
            return list;
        }

        public static List<string> CandidateUrls(AssetPart part, string source, bool isLocalOverride)
        {
            source = NormalizeSource(source);
            var legacy = CandidateUrls(part.Url, source, isLocalOverride);
            if (isLocalOverride || part.MirrorUrls.Count == 0 || source == "direct") return legacy;
            var result = new List<string>();
            if (source == "auto" || source == "mirror" || source == "modelscope")
            {
                foreach (string url in part.MirrorUrls)
                    if (MirrorTier(part.MirrorIds[url]) < 3) result.Add(url);
                if (!result.Contains(part.Url)) result.Add(part.Url);
                foreach (string url in part.MirrorUrls)
                    if (!result.Contains(url)) result.Add(url);
                legacy = CandidateUrls(part.Url, "auto", isLocalOverride);
            }
            else
            {
                foreach (string url in part.MirrorUrls)
                    if (part.MirrorIds[url] == source) result.Add(url);
            }
            foreach (string url in legacy)
                if (!result.Contains(url)) result.Add(url);
            return result;
        }

        private static int MirrorTier(string id)
        {
            return id == "modelscope" ? 0 : id == "r2" ? 1 : id == "github-release" ? 2 : 3;
        }

        private static string PublicMirror(string url, bool isBase)
        {
            Uri uri;
            if (string.IsNullOrEmpty(url) || Regex.IsMatch(url, @"[\\#?\x00-\x20\x7f]")
                || !Uri.TryCreate(url, UriKind.Absolute, out uri)
                || uri.Scheme != Uri.UriSchemeHttps || uri.Port != 443
                || uri.HostNameType != UriHostNameType.Dns || !string.IsNullOrEmpty(uri.UserInfo))
                throw new InvalidDataException("Invalid public HTTPS mirror URL.");
            string host = uri.Host;
            var hostPattern = @"^(?=.{1,253}$)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z][a-z0-9-]{1,62}$";
            if (!Regex.IsMatch(host, hostPattern) || host.StartsWith("localhost.", StringComparison.Ordinal)
                || Regex.IsMatch(host, @"\.(localhost|local|internal|lan|home|corp|onion|test|invalid|example)$"))
                throw new InvalidDataException("Invalid public HTTPS mirror host.");
            // Check the raw path before Uri normalizes dot segments.
            int authority = url.IndexOf("://", StringComparison.Ordinal) + 3;
            int slash = url.IndexOf('/', authority);
            if (url.Substring(authority, (slash < 0 ? url.Length : slash) - authority).Contains("@"))
                throw new InvalidDataException("Invalid public HTTPS mirror authority.");
            if ((slash < 0 || slash + 1 == url.Length) && !isBase)
                throw new InvalidDataException("Mirror URL must point to a file.");
            string path = slash < 0 ? "" : url.Substring(slash + 1);
            if (isBase && path.EndsWith("/", StringComparison.Ordinal)) path = path.Substring(0, path.Length - 1);
            if (path.Length > 0)
            {
                foreach (string piece in path.Split('/'))
                {
                    string decoded = Uri.UnescapeDataString(piece);
                    if (decoded.Length == 0 || decoded == "." || decoded == ".."
                        || Regex.IsMatch(decoded, @"[/\\%\x00-\x1f\x7f]"))
                        throw new InvalidDataException("Invalid mirror URL path.");
                }
            }
            return isBase ? url.TrimEnd('/') : url;
        }

        private static void CheckRedirectPath(string path)
        {
            if (path.Contains("//")) throw new InvalidDataException("Invalid redirect path.");
            if (path.StartsWith("/", StringComparison.Ordinal)) path = path.Substring(1);
            if (path.EndsWith("/", StringComparison.Ordinal)) path = path.Substring(0, path.Length - 1);
            if (path.Length == 0) return;
            foreach (string piece in path.Split('/'))
            {
                string decoded = piece;
                while (true)
                {
                    if (decoded.Length == 0 || decoded == "." || decoded == ".."
                        || Regex.IsMatch(decoded, @"[/\\\x00-\x1f\x7f]"))
                        throw new InvalidDataException("Invalid redirect path.");
                    string expanded = Uri.UnescapeDataString(decoded);
                    if (expanded == decoded) break;
                    decoded = expanded;
                }
            }
        }

        private static void CheckRedirect(Uri location, Uri target, Uri origin)
        {
            string raw = location.OriginalString;
            if (Regex.IsMatch(raw, @"[\\#\x00-\x20\x7f]"))
                throw new InvalidDataException("Unsafe download redirect.");
            string path = raw.Split('?')[0];
            int authority = path.IndexOf("://", StringComparison.Ordinal);
            if (authority >= 0 || path.StartsWith("//", StringComparison.Ordinal))
            {
                authority = authority < 0 ? 2 : authority + 3;
                int slash = path.IndexOf('/', authority);
                string host = path.Substring(authority, (slash < 0 ? path.Length : slash) - authority);
                if (host.Contains("@")) throw new InvalidDataException("Unsafe download redirect authority.");
                path = slash < 0 ? "" : path.Substring(slash);
            }
            CheckRedirectPath(path);
            if (origin.IsLoopback && target.IsLoopback && target.Scheme == origin.Scheme &&
                target.Authority == origin.Authority) return;

            const string hostPattern = @"^(?=.{1,253}$)(?:[a-z0-9](?:[a-z0-9_-]{0,61}[a-z0-9])?\.)+[a-z][a-z0-9-]{1,62}$";
            string targetHost = target.Host;
            if (target.Scheme != Uri.UriSchemeHttps || target.Port != 443 || target.IsLoopback ||
                !string.IsNullOrEmpty(target.UserInfo) || !string.IsNullOrEmpty(target.Fragment) ||
                !Regex.IsMatch(targetHost, hostPattern) || targetHost.StartsWith("localhost.", StringComparison.Ordinal) ||
                Regex.IsMatch(targetHost, @"\.(localhost|local|internal|lan|home|corp|onion|test|invalid|example)$"))
                throw new InvalidDataException("Unsafe download redirect.");
            CheckRedirectPath(target.AbsolutePath);
        }

        internal static async Task<HttpResponseMessage> SendPublicAsync(HttpClient client,
            HttpRequestMessage request, HttpCompletionOption completion, CancellationToken ct)
        {
            Uri origin = request.RequestUri;
            Uri target = origin;
            for (int hop = 0; hop <= 8; hop++)
            {
                using (var current = new HttpRequestMessage(request.Method, target))
                {
                    foreach (var header in request.Headers)
                        current.Headers.TryAddWithoutValidation(header.Key, header.Value);
                    var response = await client.SendAsync(current, completion, ct).ConfigureAwait(false);
                    int status = (int)response.StatusCode;
                    if (status != 301 && status != 302 && status != 303 && status != 307 && status != 308)
                        return response;
                    using (response)
                    {
                        Uri location = response.Headers.Location;
                        if (location == null) throw new InvalidDataException("Missing download redirect location.");
                        target = new Uri(target, location);
                        CheckRedirect(location, target, origin);
                    }
                }
            }
            throw new IOException("Too many download redirects.");
        }

        private static void ReadMirrors(AssetPart part, Dictionary<string, object> data, string key,
            List<Tuple<int, int, string, string>> routes)
        {
            object raw;
            if (data == null || !data.TryGetValue(key, out raw)) return;
            var rows = raw as IList;
            if (rows == null || rows.Count > 16) throw new InvalidDataException("Invalid mirror list.");
            bool basis = key == "mirror_bases" || key == "base_mirror_bases";
            string field = basis ? "base_url" : "url";
            foreach (object row in rows)
            {
                var entry = row as Dictionary<string, object>;
                if (entry == null) throw new InvalidDataException("Invalid mirror record.");
                foreach (string name in entry.Keys)
                    if (name != "id" && name != field && name != "region" && name != "priority")
                        throw new InvalidDataException("Invalid mirror record field.");
                string id = GetString(entry, "id");
                string region = entry.ContainsKey("region") ? GetString(entry, "region") : "global";
                object priority;
                if (!entry.TryGetValue("priority", out priority)) priority = 100;
                if (!Regex.IsMatch(id, "^[a-z][a-z0-9-]{0,31}$") || !Regex.IsMatch(region, "^[a-zA-Z0-9-]{1,16}$")
                    || !(priority is int) || (int)priority < 0 || (int)priority > 1000)
                    throw new InvalidDataException("Invalid mirror metadata.");
                string url = PublicMirror(GetString(entry, field), basis);
                var parsedUrl = new Uri(url);
                string host = parsedUrl.Host;
                if (id == "ghfast" || id == "gh_fast") continue;
                bool isModelScope = host == "modelscope.cn" || host.EndsWith(".modelscope.cn", StringComparison.Ordinal);
                if ((id == "modelscope" && !isModelScope)
                    || (id == "github-release" && host != "github.com"))
                    throw new InvalidDataException("Mirror provider does not match its public host.");
                if (isModelScope && !Regex.IsMatch(parsedUrl.AbsolutePath, @"/resolve/[0-9a-fA-F]{40}(/|$)"))
                    continue;
                if (basis) url = PublicMirror(url + "/" + Uri.EscapeDataString(part.Name), false);
                routes.Add(Tuple.Create(MirrorTier(id), (int)priority, url, id));
            }
        }

        private static AssetPart MakePart(string name, long bytes, string sha, string version,
            string manifestBaseOverride, Dictionary<string, object> asset, Dictionary<string, object> meta,
            Dictionary<string, object> catalog, string metaMirrorKey = "mirror_bases")
        {
            var part = new AssetPart { Name = name, Bytes = bytes, Sha256 = sha,
                                       Url = AssetUrl(version, name, manifestBaseOverride) };
            var routes = new List<Tuple<int, int, string, string>>();
            ReadMirrors(part, asset, "mirrors", routes);
            ReadMirrors(part, asset, "mirror_bases", routes);
            ReadMirrors(part, meta, metaMirrorKey, routes);
            if (!Object.ReferenceEquals(catalog, meta) && metaMirrorKey == "mirror_bases")
                ReadMirrors(part, catalog, "mirror_bases", routes);
            // Stable ordering preserves explicit asset entries on equal priority.
            foreach (var route in System.Linq.Enumerable.ThenBy(
                System.Linq.Enumerable.OrderBy(routes, x => x.Item1), x => x.Item2))
            {
                if (part.MirrorIds.ContainsKey(route.Item3)) continue;
                part.MirrorUrls.Add(route.Item3);
                part.MirrorIds.Add(route.Item3, route.Item4);
            }
            return part;
        }

        public static string RouteLabel(string url, AssetPart part = null)
        {
            string id;
            if (part != null && url != null && part.MirrorIds.TryGetValue(url, out id))
            {
                if (id == "modelscope") return "ModelScope";
                if (id == "r2") return "Cloudflare R2";
            }
            Uri uri;
            if (Uri.TryCreate(url, UriKind.Absolute, out uri))
            {
                if (uri.Host == "modelscope.cn" || uri.Host.EndsWith(".modelscope.cn")) return "ModelScope";
                if (uri.Host.EndsWith(".r2.dev") || uri.Host.EndsWith(".r2.cloudflarestorage.com")) return "Cloudflare R2";
            }
            string lower = (url ?? "").ToLowerInvariant();
            if (lower.Contains("gitproxy")) return "GitProxy";
            if (lower.Contains("gh-proxy")) return "GH-Proxy";
            if (lower.Contains("127.0.0.1") || lower.Contains("localhost")) return "Local";
            return "GitHub";
        }

        public static string FormatBytes(long bytes)
        {
            if (bytes <= 0) return "0 B";
            string[] units = { "B", "KB", "MB", "GB", "TB" };
            double val = bytes;
            int idx = 0;
            while (val >= 1024.0 && idx < units.Length - 1) { val /= 1024.0; idx++; }
            return string.Format(CultureInfo.InvariantCulture, idx >= 2 ? "{0:0.00} {1}" : "{0:0} {1}", val, units[idx]);
        }

        public static async Task<ReleaseInfo> FetchReleaseAsync(
            HttpClient client, string pinnedVersion, string routeSource, string manifestBaseOverride, CancellationToken ct)
        {
            bool local = !string.IsNullOrEmpty(manifestBaseOverride);
            string version = (pinnedVersion ?? "").Trim().TrimStart('v', 'V');
            Dictionary<string, object> releaseAssets = null;
            Dictionary<string, object> channelEntry = null;
            string notes = "";
            routeSource = NormalizeSource(routeSource);
            if (!local)
            {
                if (string.IsNullOrEmpty(version) && Regex.IsMatch(MigrationRules.TargetVersion, @"-(alpha|beta|rc)(\.|$)"))
                    version = MigrationRules.TargetVersion.TrimStart('v', 'V');
                channelEntry = await DiscoverChannelAsync(client, version, routeSource, ct).ConfigureAwait(false);
                if (channelEntry != null)
                {
                    if (string.IsNullOrEmpty(version)) version = GetString(channelEntry, "version").TrimStart('v', 'V');
                    notes = GetString(channelEntry, "notes");
                }
            }
            if (!string.IsNullOrEmpty(version) && !VersionRegex.IsMatch(version))
                throw new InvalidDataException("Invalid release version.");

            string invUrl = local
                ? (manifestBaseOverride.TrimEnd('/') + "/release-assets.json")
                : (string.IsNullOrEmpty(version)
                    ? (ReleasesBase + "/latest/download/release-assets.json")
                    : AssetUrl(version, "release-assets.json", null));

            byte[] releaseAssetsRaw = null;
            try
            {
                var routes = MakePart("release-assets.json", 0, "", version, manifestBaseOverride, null, null, channelEntry);
                Tuple<byte[], Dictionary<string, object>> fetched = await FetchJsonWithBytesAsync(
                    client, invUrl, routeSource, local, ct, routes).ConfigureAwait(false);
                releaseAssetsRaw = fetched.Item1;
                releaseAssets = fetched.Item2;
                if (releaseAssets != null)
                {
                    if (string.IsNullOrEmpty(version)) version = GetString(releaseAssets, "version").TrimStart('v', 'V');
                    string releaseNotes = GetString(releaseAssets, "release_notes");
                    if (!string.IsNullOrEmpty(releaseNotes)) notes = releaseNotes;
                }
            }
            catch (Exception)
            {
                ct.ThrowIfCancellationRequested();
                if (local && string.IsNullOrEmpty(version)) throw;
            }

            if (string.IsNullOrEmpty(version) && !local)
            {
                var apiDoc = await FetchJsonAsync(client, ApiLatest, "direct", false, ct).ConfigureAwait(false);
                version = GetString(apiDoc, "tag_name").TrimStart('v', 'V');
                if (string.IsNullOrEmpty(notes)) notes = GetString(apiDoc, "body");
                if (releaseAssets == null && !string.IsNullOrEmpty(version))
                {
                    try
                    {
                        Tuple<byte[], Dictionary<string, object>> fetched = await FetchJsonWithBytesAsync(
                            client, AssetUrl(version, "release-assets.json", null), routeSource, false, ct).ConfigureAwait(false);
                        releaseAssetsRaw = fetched.Item1;
                        releaseAssets = fetched.Item2;
                    }
                    catch (Exception) { ct.ThrowIfCancellationRequested(); }
                }
            }

            if (!VersionRegex.IsMatch(version))
                throw new InvalidOperationException("Unable to determine latest VWA release version.");

            string declaredVersion = GetString(releaseAssets, "version").TrimStart('v', 'V');
            if (declaredVersion.Length != 0 && declaredVersion != version)
                throw new InvalidDataException("Release catalog version does not match the selected version.");

            if (RequiresV2(version) && (declaredVersion != version || releaseAssets == null || !releaseAssets.ContainsKey("v2")))
                throw new InvalidDataException("signature_invalid: Protocol v2 catalog required.");
            if (releaseAssets != null && releaseAssets.ContainsKey("v2"))
            {
                string sigUrl = local
                    ? (manifestBaseOverride.TrimEnd('/') + "/release-assets.json.sig")
                    : AssetUrl(version, "release-assets.json.sig", null);
                var sigRoutes = MakePart("release-assets.json.sig", 0, "", version, manifestBaseOverride, null, null, channelEntry ?? releaseAssets);
                string sigText;
                try
                {
                    sigText = await FetchTextAsync(client, sigUrl, routeSource, local, ct, sigRoutes).ConfigureAwait(false);
                }
                catch (Exception ex)
                {
                    ct.ThrowIfCancellationRequested();
                    throw new InvalidDataException("signature_invalid: Failed to download release-assets.json.sig: " + ex.Message, ex);
                }
                Dictionary<string, SigningPublicKey> keys = null;
                bool isTesting = string.Equals(Environment.GetEnvironmentVariable("VWA_TESTING"), "1", StringComparison.Ordinal);
                string testKeysPath = isTesting ? Environment.GetEnvironmentVariable("VWA_TEST_SIGNING_KEYS") : null;
                if (!string.IsNullOrWhiteSpace(testKeysPath) && File.Exists(testKeysPath))
                {
                    keys = ManifestVerifier.LoadPublicKeysFromJson(File.ReadAllText(testKeysPath, System.Text.Encoding.UTF8));
                }
                ManifestVerifier.VerifyReleaseAssetsSignature(releaseAssetsRaw, sigText, keys);
                var core = TryParseV2CorePlan(releaseAssets, version, manifestBaseOverride);
                if (core == null || core.AppManifest == null)
                    throw new InvalidDataException("signature_invalid: Invalid v2 Core or manifest.");
            }
            object channelBases;
            if (channelEntry != null && channelEntry.TryGetValue("mirror_bases", out channelBases))
            {
                if (releaseAssets == null) releaseAssets = new Dictionary<string, object>();
                object existingBases;
                if (!releaseAssets.TryGetValue("mirror_bases", out existingBases) ||
                    (existingBases is IList && ((IList)existingBases).Count == 0))
                    releaseAssets["mirror_bases"] = channelBases;
            }

            var info = new ReleaseInfo
            {
                Version = version,
                ReleaseUrl = ReleasesBase + "/tag/v" + version,
                Notes = notes
            };

            Task<PortableVariantPlan> fullTask = TryFetchVariantAsync(client, version, "full", routeSource, manifestBaseOverride, releaseAssets, ct);
            Task<PortableVariantPlan> jpnTask = TryFetchVariantAsync(client, version, "jpn", routeSource, manifestBaseOverride, releaseAssets, ct);
            Task<PortableVariantPlan> coreTask = TryFetchVariantAsync(client, version, "core", routeSource, manifestBaseOverride, releaseAssets, ct);
            await Task.WhenAll(fullTask, jpnTask, coreTask).ConfigureAwait(false);
            info.FullPlan = fullTask.Result;
            info.JpnPlan = jpnTask.Result;
            info.CorePlan = coreTask.Result;

            if (info.FullPlan == null && info.JpnPlan == null && info.CorePlan == null)
                throw new InvalidOperationException("No valid Core, JPN or Full portable metadata found for v" + version + ".");

            return info;
        }

        private static async Task<Dictionary<string, object>> DiscoverChannelAsync(
            HttpClient client, string version, string source, CancellationToken ct)
        {
            string[] urls = source == "direct" ? new[] { ChannelsUrl }
                : source == "modelscope" || source == "auto" || source == "mirror"
                    ? new[] { ModelScopeChannelsUrl, ChannelsUrl } : new[] { ChannelsUrl, ModelScopeChannelsUrl };
            foreach (string url in urls)
            {
                try
                {
                    var doc = await FetchJsonAsync(client, url, source, false, ct).ConfigureAwait(false);
                    object raw;
                    if (GetLong(doc, "schema") != 1 || !doc.TryGetValue("channels", out raw)) continue;
                    var channels = raw as Dictionary<string, object>;
                    if (channels == null) continue;
                    foreach (string key in new[] { "stable", "beta" })
                    {
                        if (!channels.TryGetValue(key, out raw)) continue;
                        var row = raw as Dictionary<string, object>;
                        string candidate = GetString(row, "version").TrimStart('v', 'V');
                        if (!VersionRegex.IsMatch(candidate) || (key == "stable" && candidate.Contains("-"))) continue;
                        if (version.Length == 0 ? key == "stable" : candidate == version)
                        {
                            MakePart("release-assets.json", 0, "", candidate, null, null, null, row);
                            return row;
                        }
                    }
                }
                catch (Exception) { ct.ThrowIfCancellationRequested(); }
            }
            return null;
        }

        private static async Task<PortableVariantPlan> TryFetchVariantAsync(
            HttpClient client, string version, string variant, string routeSource,
            string manifestBaseOverride, Dictionary<string, object> releaseAssets, CancellationToken ct)
        {
            bool local = !string.IsNullOrEmpty(manifestBaseOverride);
            string metaName = MigrationRules.VariantMetadata(variant);
            var meta = ExtractVariantFromInventory(releaseAssets, variant);
            if (meta != null)
            {
                try { return ParseVariantPlan(meta, version, variant, manifestBaseOverride, releaseAssets); }
                catch (InvalidDataException) { }
            }
            if (variant == "core" && releaseAssets != null)
            {
                PortableVariantPlan v2Plan = TryParseV2CorePlan(releaseAssets, version, manifestBaseOverride);
                if (v2Plan != null) return v2Plan;
            }
            if (releaseAssets != null && (releaseAssets.ContainsKey("portable_variants") || releaseAssets.ContainsKey("variants") || releaseAssets.ContainsKey("v2")))
                return null;
            try
            {
                var routes = MakePart(metaName, 0, "", version, manifestBaseOverride, null, null, releaseAssets);
                meta = await FetchJsonAsync(client, AssetUrl(version, metaName, manifestBaseOverride),
                    routeSource, local, ct, routes).ConfigureAwait(false);
                return meta == null ? null : ParseVariantPlan(meta, version, variant, manifestBaseOverride, releaseAssets);
            }
            catch (OperationCanceledException) { ct.ThrowIfCancellationRequested(); return null; }
            catch (Exception) { return null; }
        }

        private static PortableVariantPlan TryParseV2CorePlan(
            Dictionary<string, object> releaseAssets, string version, string manifestBaseOverride)
        {
            object rawV2;
            if (releaseAssets == null || !releaseAssets.TryGetValue("v2", out rawV2) || !(rawV2 is Dictionary<string, object>))
                return null;
            var v2 = (Dictionary<string, object>)rawV2;
            if (GetLong(v2, "schema") != 2 || GetLong(v2, "layout_schema") != 2)
                return null;
            object rawCore;
            if (!v2.TryGetValue("core_archive", out rawCore) || !(rawCore is Dictionary<string, object>))
                return null;
            var core = (Dictionary<string, object>)rawCore;
            string name = GetString(core, "name");
            long bytes = GetLong(core, "bytes");
            string sha = GetString(core, "sha256").Trim().ToLowerInvariant();
            if (!SafeAssetName(name) || !name.EndsWith(".zip", StringComparison.OrdinalIgnoreCase) || bytes <= 0 || !Sha256Regex.IsMatch(sha))
                return null;

            var plan = new PortableVariantPlan
            {
                Version = version,
                BaseVersion = version,
                Variant = "core",
                ArchiveName = name,
                TotalBytes = bytes,
                ArchiveSha256 = sha
            };
            plan.Parts.Add(MakePart(name, bytes, sha, version, manifestBaseOverride, core, v2, releaseAssets, "mirror_bases"));

            object rawManifest;
            if (v2.TryGetValue("app_manifest", out rawManifest) && rawManifest is Dictionary<string, object>)
            {
                var mf = (Dictionary<string, object>)rawManifest;
                string mName = GetString(mf, "name");
                long mBytes = GetLong(mf, "bytes");
                string mSha = GetString(mf, "sha256").Trim().ToLowerInvariant();
                if (SafeAssetName(mName) && mBytes > 0 && Sha256Regex.IsMatch(mSha))
                {
                    plan.AppManifest = MakePart(mName, mBytes, mSha, version, manifestBaseOverride, mf, v2, releaseAssets, "mirror_bases");
                }
            }
            return plan;
        }

        private static Dictionary<string, object> ExtractVariantFromInventory(Dictionary<string, object> inv, string variant)
        {
            if (inv == null) return null;
            object rawVariants;
            if ((inv.TryGetValue("portable_variants", out rawVariants) || inv.TryGetValue("variants", out rawVariants))
                && rawVariants is Dictionary<string, object>)
            {
                object picked;
                if (((Dictionary<string, object>)rawVariants).TryGetValue(variant, out picked) && picked is Dictionary<string, object>)
                    return (Dictionary<string, object>)picked;
                return null;
            }
            if (variant == "full" && inv.ContainsKey("archive"))
                return inv;
            return null;
        }

        public static PortableVariantPlan ParseVariantPlan(
            Dictionary<string, object> meta, string version, string variant, string manifestBaseOverride,
            Dictionary<string, object> catalog = null)
        {
            string declared = GetString(meta, "variant");
            string declaredVersion = GetString(meta, MigrationRules.VersionKey);
            if (!MigrationRules.KnownVariant(variant) || (!string.IsNullOrEmpty(declared) && declared != variant) ||
                (!string.IsNullOrEmpty(declaredVersion) && declaredVersion.TrimStart('v', 'V') != version))
                throw new InvalidDataException("Portable release metadata does not match the selected edition or version.");
            object rawArch;
            if (!meta.TryGetValue("archive", out rawArch) || !(rawArch is Dictionary<string, object>))
                throw new InvalidDataException("Missing archive metadata.");
            var arch = (Dictionary<string, object>)rawArch;
            string archName = GetString(arch, "name");
            long totalBytes = GetLong(arch, "bytes");
            string archSha = GetString(arch, "sha256").ToLowerInvariant();
            if (!SafeAssetName(archName) || !archName.EndsWith(".zip", StringComparison.OrdinalIgnoreCase) || totalBytes <= 0 || !Sha256Regex.IsMatch(archSha))
                throw new InvalidDataException("Invalid archive metadata.");

            string baseVersion = GetString(meta, "base_version").TrimStart('v', 'V');
            bool hasOverlayBase = !string.IsNullOrEmpty(baseVersion);
            if (hasOverlayBase && !VersionRegex.IsMatch(baseVersion))
                throw new InvalidDataException("Invalid base_version in portable metadata.");
            string partsVersion = hasOverlayBase ? baseVersion : version;
            string partsMirrorKey = meta.ContainsKey("base_mirror_bases") ? "base_mirror_bases" : "mirror_bases";

            var plan = new PortableVariantPlan
            {
                Version = version,
                BaseVersion = partsVersion,
                Variant = variant,
                ArchiveName = archName,
                TotalBytes = totalBytes,
                ArchiveSha256 = archSha
            };

            object rawParts;
            var partNames = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
            if (meta.TryGetValue("parts", out rawParts) && rawParts is IEnumerable && !(rawParts is string))
            {
                long sum = 0;
                foreach (object item in (IEnumerable)rawParts)
                {
                    var d = item as Dictionary<string, object>;
                    if (d == null) throw new InvalidDataException("Invalid part metadata.");
                    string pName = GetString(d, "name");
                    long pBytes = GetLong(d, "bytes");
                    string pSha = GetString(d, "sha256").ToLowerInvariant();
                    if (!SafeAssetName(pName) || pBytes <= 0 || !Sha256Regex.IsMatch(pSha)
                        || !partNames.Add(pName) || pBytes > totalBytes - sum)
                        throw new InvalidDataException("Invalid part metadata.");
                    sum += pBytes;
                    plan.Parts.Add(MakePart(pName, pBytes, pSha, partsVersion, manifestBaseOverride, d, meta, catalog, partsMirrorKey));
                }
                if (plan.Parts.Count > 0 && sum != totalBytes)
                    throw new InvalidDataException("Part byte sum does not match archive total bytes.");
            }

            if (plan.Parts.Count == 0)
            {
                plan.Parts.Add(MakePart(archName, totalBytes, archSha, partsVersion, manifestBaseOverride, arch, meta, catalog, partsMirrorKey));
            }

            object rawOverlay;
            if (meta.TryGetValue("overlay_update", out rawOverlay) && rawOverlay != null)
            {
                var ov = rawOverlay as Dictionary<string, object>;
                if (ov == null) throw new InvalidDataException("Invalid overlay_update metadata.");
                string oName = GetString(ov, "name");
                long oBytes = GetLong(ov, "bytes");
                string oSha = GetString(ov, "sha256").ToLowerInvariant();
                string oVer = GetString(ov, MigrationRules.VersionKey).TrimStart('v', 'V');
                if (!SafeAssetName(oName) || !oName.EndsWith(".zip", StringComparison.OrdinalIgnoreCase)
                    || oBytes <= 0 || !Sha256Regex.IsMatch(oSha)
                    || (!string.IsNullOrEmpty(oVer) && !string.Equals(oVer, version, StringComparison.OrdinalIgnoreCase)))
                    throw new InvalidDataException("Invalid overlay_update metadata.");
                plan.OverlayUpdate = MakePart(oName, oBytes, oSha, version, manifestBaseOverride, ov, meta, catalog, "mirror_bases");
            }
            else if (hasOverlayBase && !string.Equals(baseVersion, version, StringComparison.OrdinalIgnoreCase))
            {
                throw new InvalidDataException("Portable metadata with base_version requires overlay_update.");
            }
            return plan;
        }

        private static bool SafeAssetName(string name)
        {
            return !string.IsNullOrWhiteSpace(name) && name != "." && name != ".."
                && !name.EndsWith(".") && !name.EndsWith(" ")
                && !Regex.IsMatch(name, @"[<>:""/\\|?*\x00-\x1f\x7f]");
        }

        private static async Task<Tuple<byte[], Dictionary<string, object>>> FetchJsonWithBytesAsync(
            HttpClient client, string url, string routeSource, bool isLocalOverride, CancellationToken ct, AssetPart asset = null)
        {
            Exception lastErr = null;
            var serializer = new JavaScriptSerializer { MaxJsonLength = 8 * 1024 * 1024 };
            var routes = asset == null ? CandidateUrls(url, routeSource, isLocalOverride)
                : CandidateUrls(asset, routeSource, isLocalOverride);
            foreach (string target in routes)
            {
                ct.ThrowIfCancellationRequested();
                try
                {
                    using (var req = new HttpRequestMessage(HttpMethod.Get, target))
                    {
                        req.Headers.TryAddWithoutValidation("User-Agent", UserAgent);
                        using (var cts = CancellationTokenSource.CreateLinkedTokenSource(ct))
                        {
                            cts.CancelAfter(TimeSpan.FromSeconds(18));
                            using (HttpResponseMessage resp = await SendPublicAsync(client, req, HttpCompletionOption.ResponseContentRead, cts.Token).ConfigureAwait(false))
                            {
                                if (!resp.IsSuccessStatusCode)
                                {
                                    int code = (int)resp.StatusCode;
                                    SetupLog.HttpRouteFailure(RouteLabel(target, asset), code, resp.ReasonPhrase ?? "");
                                    throw new IOException("HTTP " + code + " " + (resp.ReasonPhrase ?? "") + " from " + RouteLabel(target, asset));
                                }
                                byte[] rawBytes = await resp.Content.ReadAsByteArrayAsync().ConfigureAwait(false);
                                string text = System.Text.Encoding.UTF8.GetString(rawBytes);
                                if (text.Length > 0 && text[0] == '\uFEFF') text = text.Substring(1);
                                var parsed = serializer.DeserializeObject(text) as Dictionary<string, object>;
                                if (parsed != null) return Tuple.Create(rawBytes, parsed);
                            }
                        }
                    }
                }
                catch (Exception ex)
                {
                    if (ct.IsCancellationRequested) throw;
                    SetupLog.HttpRouteFailure(RouteLabel(target, asset), 0, ex.GetType().Name + ": " + ex.Message);
                    lastErr = ex;
                }
            }
            throw new IOException("Failed to fetch " + url + ": " + (lastErr != null ? lastErr.Message : "unknown error"), lastErr);
        }

        private static async Task<string> FetchTextAsync(
            HttpClient client, string url, string routeSource, bool isLocalOverride, CancellationToken ct, AssetPart asset = null)
        {
            Exception lastErr = null;
            var routes = asset == null ? CandidateUrls(url, routeSource, isLocalOverride)
                : CandidateUrls(asset, routeSource, isLocalOverride);
            foreach (string target in routes)
            {
                ct.ThrowIfCancellationRequested();
                try
                {
                    using (var req = new HttpRequestMessage(HttpMethod.Get, target))
                    {
                        req.Headers.TryAddWithoutValidation("User-Agent", UserAgent);
                        using (var cts = CancellationTokenSource.CreateLinkedTokenSource(ct))
                        {
                            cts.CancelAfter(TimeSpan.FromSeconds(18));
                            using (HttpResponseMessage resp = await SendPublicAsync(client, req, HttpCompletionOption.ResponseContentRead, cts.Token).ConfigureAwait(false))
                            {
                                if (!resp.IsSuccessStatusCode)
                                {
                                    int code = (int)resp.StatusCode;
                                    SetupLog.HttpRouteFailure(RouteLabel(target, asset), code, resp.ReasonPhrase ?? "");
                                    throw new IOException("HTTP " + code + " " + (resp.ReasonPhrase ?? "") + " from " + RouteLabel(target, asset));
                                }
                                return await resp.Content.ReadAsStringAsync().ConfigureAwait(false);
                            }
                        }
                    }
                }
                catch (Exception ex)
                {
                    if (ct.IsCancellationRequested) throw;
                    SetupLog.HttpRouteFailure(RouteLabel(target, asset), 0, ex.GetType().Name + ": " + ex.Message);
                    lastErr = ex;
                }
            }
            throw new IOException("Failed to fetch " + url + ": " + (lastErr != null ? lastErr.Message : "unknown error"), lastErr);
        }

        private static async Task<Dictionary<string, object>> FetchJsonAsync(
            HttpClient client, string url, string routeSource, bool isLocalOverride, CancellationToken ct, AssetPart asset = null)
        {
            Tuple<byte[], Dictionary<string, object>> fetched = await FetchJsonWithBytesAsync(
                client, url, routeSource, isLocalOverride, ct, asset).ConfigureAwait(false);
            return fetched.Item2;
        }

        public static string GetString(Dictionary<string, object> dict, string key)
        {
            object v;
            if (dict != null && dict.TryGetValue(key, out v) && v != null)
                return Convert.ToString(v, CultureInfo.InvariantCulture) ?? "";
            return "";
        }

        public static long GetLong(Dictionary<string, object> dict, string key)
        {
            object v;
            if (dict == null || !dict.TryGetValue(key, out v) || v == null) return 0;
            try { return Convert.ToInt64(v, CultureInfo.InvariantCulture); }
            catch (Exception) { return 0; }
        }
    }
}
