using System;
using System.Collections;
using System.Collections.Generic;
using System.Globalization;
using System.IO;
using System.Reflection;
using System.Security.Cryptography;
using System.Text;
using System.Text.RegularExpressions;
using System.Web.Script.Serialization;

namespace VwaOnlineInstaller
{
    internal sealed class SigningPublicKey
    {
        public string KeyId = "";
        public string Algorithm = "rsa-sha256";
        public string ModulusB64 = "";
        public string ExponentB64 = "";
        public string Status = "active";
    }

    internal sealed class ManifestFileRecord
    {
        public string Path = "";
        public long Bytes;
        public string Sha256 = "";
        public string FileClass = "program";
    }

    internal sealed class AppManifest
    {
        public int Schema;
        public string Product = "";
        public string Version = "";
        public string Platform = "";
        public int LayoutSchema;
        public string DesktopFrontend = "";
        public string PythonAbi = "";
        public string QtVersion = "";
        public string RuntimeId = "";
        public List<ManifestFileRecord> Files = new List<ManifestFileRecord>();
    }

    internal sealed class DeltaManifest
    {
        public int Schema;
        public string Product = "";
        public string FromVersion = "";
        public string ToVersion = "";
        public string BaseManifestSha256 = "";
        public string TargetManifestSha256 = "";
        public string BaseRuntimeId = "";
        public string TargetRuntimeId = "";
        public List<ManifestFileRecord> Added = new List<ManifestFileRecord>();
        public List<ManifestFileRecord> Changed = new List<ManifestFileRecord>();
        public List<ManifestFileRecord> Removed = new List<ManifestFileRecord>();
    }

    internal static class ManifestVerifier
    {
        private static readonly JavaScriptSerializer Json = new JavaScriptSerializer { MaxJsonLength = 16 * 1024 * 1024 };
        private static readonly Regex Hex64Regex = new Regex("^[a-f0-9]{64}$", RegexOptions.Compiled);
        private static readonly HashSet<string> ValidClasses = new HashSet<string>(StringComparer.Ordinal)
        {
            "program", "runtime", "native", "resource", "license"
        };
        private static readonly HashSet<string> ReservedNames = new HashSet<string>(StringComparer.OrdinalIgnoreCase)
        {
            "CON", "PRN", "AUX", "NUL",
            "COM1", "COM2", "COM3", "COM4", "COM5", "COM6", "COM7", "COM8", "COM9",
            "LPT1", "LPT2", "LPT3", "LPT4", "LPT5", "LPT6", "LPT7", "LPT8", "LPT9"
        };

        public static Dictionary<string, SigningPublicKey> LoadEmbeddedPublicKeys()
        {
            using (Stream s = Assembly.GetExecutingAssembly().GetManifestResourceStream("VwaSetup.ReleaseSigningKeys.json"))
            {
                if (s == null)
                    throw new InvalidDataException("signature_invalid: Embedded VwaSetup.ReleaseSigningKeys.json resource is missing.");
                using (var reader = new StreamReader(s, Encoding.UTF8))
                {
                    return LoadPublicKeysFromJson(reader.ReadToEnd());
                }
            }
        }

        public static Dictionary<string, SigningPublicKey> LoadPublicKeysFromJson(string jsonText)
        {
            if (string.IsNullOrWhiteSpace(jsonText))
                throw new InvalidDataException("signature_invalid: Empty signing keys JSON.");
            var doc = Json.DeserializeObject(jsonText.TrimStart('\uFEFF')) as Dictionary<string, object>;
            if (doc == null || ReleaseCatalog.GetLong(doc, "schema") != 1)
                throw new InvalidDataException("signature_invalid: Invalid signing keys schema.");
            object rawKeys;
            if (!doc.TryGetValue("keys", out rawKeys) || !(rawKeys is IEnumerable) || rawKeys is string)
                throw new InvalidDataException("signature_invalid: Missing keys list.");
            var result = new Dictionary<string, SigningPublicKey>(StringComparer.Ordinal);
            foreach (object item in (IEnumerable)rawKeys)
            {
                var row = item as Dictionary<string, object>;
                if (row == null) continue;
                string keyId = ReleaseCatalog.GetString(row, "key_id").Trim();
                string algo = ReleaseCatalog.GetString(row, "algorithm").Trim().ToLowerInvariant();
                string mod = ReleaseCatalog.GetString(row, "modulus_b64").Trim();
                string exp = ReleaseCatalog.GetString(row, "exponent_b64").Trim();
                string status = ReleaseCatalog.GetString(row, "status").Trim().ToLowerInvariant();
                if (string.IsNullOrEmpty(status)) status = "active";
                if (string.IsNullOrEmpty(keyId) || algo != "rsa-sha256" || string.IsNullOrEmpty(mod) || string.IsNullOrEmpty(exp))
                    continue;
                result[keyId] = new SigningPublicKey
                {
                    KeyId = keyId,
                    Algorithm = algo,
                    ModulusB64 = mod,
                    ExponentB64 = exp,
                    Status = status
                };
            }
            if (result.Count == 0)
                throw new InvalidDataException("signature_invalid: No valid RSA public keys found.");
            return result;
        }

        public static string VerifyReleaseAssetsSignature(
            byte[] payloadBytes,
            string sigJson,
            Dictionary<string, SigningPublicKey> keysOverride = null)
        {
            if (payloadBytes == null || payloadBytes.Length == 0)
                throw new InvalidDataException("signature_invalid: Empty release-assets.json payload.");
            if (string.IsNullOrWhiteSpace(sigJson))
                throw new InvalidDataException("signature_invalid: Missing release-assets.json.sig content.");

            Dictionary<string, object> sigDoc;
            try
            {
                sigDoc = Json.DeserializeObject(sigJson.TrimStart('\uFEFF')) as Dictionary<string, object>;
            }
            catch (Exception ex)
            {
                throw new InvalidDataException("signature_invalid: Malformed signature JSON: " + ex.Message, ex);
            }
            if (sigDoc == null)
                throw new InvalidDataException("signature_invalid: Signature document is not a JSON object.");
            if (ReleaseCatalog.GetLong(sigDoc, "schema") != 1)
                throw new InvalidDataException("signature_invalid: Unsupported signature schema.");
            if (!string.Equals(ReleaseCatalog.GetString(sigDoc, "algorithm").Trim(), "rsa-sha256", StringComparison.OrdinalIgnoreCase))
                throw new InvalidDataException("signature_invalid: Unsupported signature algorithm.");

            string keyId = ReleaseCatalog.GetString(sigDoc, "key_id").Trim();
            string declaredSha = ReleaseCatalog.GetString(sigDoc, "payload_sha256").Trim().ToLowerInvariant();
            string sigB64 = ReleaseCatalog.GetString(sigDoc, "signature").Trim();
            if (string.IsNullOrEmpty(keyId) || !Hex64Regex.IsMatch(declaredSha) || string.IsNullOrEmpty(sigB64))
                throw new InvalidDataException("signature_invalid: Incomplete signature fields.");

            string actualSha = Sha256Hex(payloadBytes);
            if (!ConstantTimeEquals(actualSha, declaredSha))
                throw new InvalidDataException("signature_invalid: payload_sha256 mismatch.");

            Dictionary<string, SigningPublicKey> keys = keysOverride != null ? keysOverride : LoadEmbeddedPublicKeys();
            SigningPublicKey pubKey;
            if (!keys.TryGetValue(keyId, out pubKey) || pubKey == null)
                throw new InvalidDataException("signature_invalid: Unknown signing key_id: " + keyId);
            if (string.Equals(pubKey.Status, "revoked", StringComparison.OrdinalIgnoreCase))
                throw new InvalidDataException("signature_invalid: Signing key is revoked: " + keyId);

            byte[] modBytes;
            byte[] expBytes;
            byte[] sigBytes;
            try
            {
                modBytes = Convert.FromBase64String(pubKey.ModulusB64);
                expBytes = Convert.FromBase64String(pubKey.ExponentB64);
                sigBytes = Convert.FromBase64String(sigB64);
            }
            catch (FormatException ex)
            {
                throw new InvalidDataException("signature_invalid: Invalid Base64 in signature or public key.", ex);
            }

            if (modBytes.Length < 256)
                throw new InvalidDataException("signature_invalid: RSA modulus shorter than 2048 bits.");

            var rsaParams = new RSAParameters { Modulus = modBytes, Exponent = expBytes };
            using (var rsa = new RSACryptoServiceProvider())
            {
                rsa.PersistKeyInCsp = false;
                rsa.ImportParameters(rsaParams);
                string oid = CryptoConfig.MapNameToOID("SHA256");
                bool ok = rsa.VerifyData(payloadBytes, oid, sigBytes);
                if (!ok)
                    throw new CryptographicException("signature_invalid: RSA-SHA256 verification failed.");
            }
            return keyId;
        }

        public static string VerifyReleaseAssetsSignatureFromJsonKeys(
            byte[] payloadBytes,
            string sigJson,
            string keysJson)
        {
            Dictionary<string, SigningPublicKey> keys = string.IsNullOrWhiteSpace(keysJson)
                ? LoadEmbeddedPublicKeys()
                : LoadPublicKeysFromJson(keysJson);
            return VerifyReleaseAssetsSignature(payloadBytes, sigJson, keys);
        }

        public static string ValidateSafeRelativePath(string path)
        {
            if (string.IsNullOrEmpty(path) || path.StartsWith("/", StringComparison.Ordinal)
                || path.EndsWith("/", StringComparison.Ordinal) || path.Contains("\\") || path.Contains(":"))
                throw new InvalidDataException("Illegal manifest path: " + path);
            foreach (char ch in path)
            {
                if (ch < 32 || ch == 127)
                    throw new InvalidDataException("Control character in manifest path: " + path);
            }
            string[] parts = path.Split('/');
            foreach (string part in parts)
            {
                if (part.Length == 0 || part == "." || part == "..")
                    throw new InvalidDataException("Path traversal in manifest path: " + path);
                if (part.EndsWith(".", StringComparison.Ordinal) || part.EndsWith(" ", StringComparison.Ordinal))
                    throw new InvalidDataException("Trailing dot or space in manifest path: " + path);
                string baseName = part.Split('.')[0];
                if (ReservedNames.Contains(baseName))
                    throw new InvalidDataException("Reserved Windows device name in manifest path: " + path);
            }
            return path;
        }

        public static AppManifest ParseAndValidateAppManifest(string jsonText)
        {
            if (string.IsNullOrWhiteSpace(jsonText))
                throw new InvalidDataException("Empty app-manifest.json.");
            var doc = Json.DeserializeObject(jsonText.TrimStart('\uFEFF')) as Dictionary<string, object>;
            if (doc == null)
                throw new InvalidDataException("Invalid app-manifest.json object.");
            long schema = ReleaseCatalog.GetLong(doc, "schema");
            long layoutSchema = ReleaseCatalog.GetLong(doc, "layout_schema");
            string product = ReleaseCatalog.GetString(doc, "product");
            string version = ReleaseCatalog.GetString(doc, "version").Trim();
            string platform = ReleaseCatalog.GetString(doc, "platform").Trim();
            string runtimeId = ReleaseCatalog.GetString(doc, "runtime_id").Trim().ToLowerInvariant();
            if (schema != 2 || layoutSchema != 2 || product != InstallLayout.ProductId)
                throw new InvalidDataException("Unsupported app-manifest.json schema, layout_schema, or product.");
            if (string.IsNullOrEmpty(version) || platform != "windows-x64" || !Hex64Regex.IsMatch(runtimeId))
                throw new InvalidDataException("Invalid app-manifest.json header metadata.");

            var manifest = new AppManifest
            {
                Schema = (int)schema,
                Product = product,
                Version = version,
                Platform = platform,
                LayoutSchema = (int)layoutSchema,
                DesktopFrontend = ReleaseCatalog.GetString(doc, "desktop_frontend"),
                PythonAbi = ReleaseCatalog.GetString(doc, "python_abi"),
                QtVersion = ReleaseCatalog.GetString(doc, "qt_version"),
                RuntimeId = runtimeId,
                Files = ParseFileRecords(doc, "files", true)
            };

            string computed = ComputeRuntimeId(manifest.Files);
            if (!string.Equals(computed, manifest.RuntimeId, StringComparison.OrdinalIgnoreCase))
                throw new InvalidDataException("app-manifest.json runtime_id mismatch: expected " + manifest.RuntimeId + ", computed " + computed);

            return manifest;
        }

        public static DeltaManifest ParseAndValidateDeltaManifest(string jsonText)
        {
            if (string.IsNullOrWhiteSpace(jsonText))
                throw new InvalidDataException("Empty delta-manifest.json.");
            var doc = Json.DeserializeObject(jsonText.TrimStart('\uFEFF')) as Dictionary<string, object>;
            if (doc == null)
                throw new InvalidDataException("Invalid delta-manifest.json object.");
            long schema = ReleaseCatalog.GetLong(doc, "schema");
            string product = ReleaseCatalog.GetString(doc, "product");
            string baseSha = ReleaseCatalog.GetString(doc, "base_manifest_sha256").Trim().ToLowerInvariant();
            string targetSha = ReleaseCatalog.GetString(doc, "target_manifest_sha256").Trim().ToLowerInvariant();
            if (schema != 2 || product != InstallLayout.ProductId)
                throw new InvalidDataException("Unsupported delta-manifest.json schema or product.");
            if (!Hex64Regex.IsMatch(baseSha) || !Hex64Regex.IsMatch(targetSha))
                throw new InvalidDataException("Invalid base_manifest_sha256 or target_manifest_sha256.");

            var delta = new DeltaManifest
            {
                Schema = (int)schema,
                Product = product,
                FromVersion = ReleaseCatalog.GetString(doc, "from_version").Trim(),
                ToVersion = ReleaseCatalog.GetString(doc, "to_version").Trim(),
                BaseManifestSha256 = baseSha,
                TargetManifestSha256 = targetSha,
                BaseRuntimeId = ReleaseCatalog.GetString(doc, "base_runtime_id").Trim().ToLowerInvariant(),
                TargetRuntimeId = ReleaseCatalog.GetString(doc, "target_runtime_id").Trim().ToLowerInvariant(),
                Added = ParseFileRecords(doc, "added", false),
                Changed = ParseFileRecords(doc, "changed", false),
                Removed = ParseFileRecords(doc, "removed", false)
            };

            // Disjoint casefolded paths across added, changed, and removed
            var seen = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
            foreach (ManifestFileRecord r in delta.Added)
                if (!seen.Add(r.Path)) throw new InvalidDataException("Duplicate/colliding path in delta added: " + r.Path);
            foreach (ManifestFileRecord r in delta.Changed)
                if (!seen.Add(r.Path)) throw new InvalidDataException("Duplicate/colliding path in delta changed: " + r.Path);
            foreach (ManifestFileRecord r in delta.Removed)
                if (!seen.Add(r.Path)) throw new InvalidDataException("Duplicate/colliding path in delta removed: " + r.Path);

            return delta;
        }

        private static List<ManifestFileRecord> ParseFileRecords(Dictionary<string, object> doc, string key, bool required)
        {
            object raw;
            if (!doc.TryGetValue(key, out raw) || raw == null)
            {
                if (required) throw new InvalidDataException("Manifest missing required array: " + key);
                return new List<ManifestFileRecord>();
            }
            var seq = raw as IEnumerable;
            if (seq == null || raw is string)
                throw new InvalidDataException("Manifest field is not an array: " + key);

            var list = new List<ManifestFileRecord>();
            var seenCaseFolded = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
            foreach (object item in seq)
            {
                var d = item as Dictionary<string, object>;
                if (d == null) throw new InvalidDataException("Invalid manifest file record in " + key);
                string path = ValidateSafeRelativePath(ReleaseCatalog.GetString(d, "path"));
                long bytes = ReleaseCatalog.GetLong(d, "bytes");
                string sha = ReleaseCatalog.GetString(d, "sha256").Trim().ToLowerInvariant();
                string cls = ReleaseCatalog.GetString(d, "class").Trim();
                if (bytes < 0 || !Hex64Regex.IsMatch(sha) || !ValidClasses.Contains(cls))
                    throw new InvalidDataException("Invalid manifest record fields for: " + path);
                if (!seenCaseFolded.Add(path))
                    throw new InvalidDataException("Case-colliding path in manifest: " + path);
                list.Add(new ManifestFileRecord
                {
                    Path = path,
                    Bytes = bytes,
                    Sha256 = sha,
                    FileClass = cls
                });
            }
            return list;
        }

        public static string ComputeRuntimeId(List<ManifestFileRecord> files)
        {
            var filtered = new List<ManifestFileRecord>();
            if (files != null)
            {
                foreach (ManifestFileRecord rec in files)
                {
                    if (rec != null && (rec.FileClass == "runtime" || rec.FileClass == "native"))
                        filtered.Add(rec);
                }
            }
            filtered.Sort(delegate (ManifestFileRecord a, ManifestFileRecord b)
            {
                return string.CompareOrdinal(a.Path, b.Path);
            });
            var sb = new StringBuilder(filtered.Count * 128 + 16);
            sb.Append('[');
            for (int i = 0; i < filtered.Count; i++)
            {
                if (i > 0) sb.Append(',');
                ManifestFileRecord r = filtered[i];
                sb.Append("{\"bytes\":");
                sb.Append(r.Bytes.ToString(CultureInfo.InvariantCulture));
                sb.Append(",\"class\":");
                AppendJsonString(sb, r.FileClass);
                sb.Append(",\"path\":");
                AppendJsonString(sb, r.Path);
                sb.Append(",\"sha256\":");
                AppendJsonString(sb, r.Sha256.ToLowerInvariant());
                sb.Append('}');
            }
            sb.Append(']');
            return Sha256Hex(new UTF8Encoding(false).GetBytes(sb.ToString()));
        }

        public static string ComputeRuntimeIdFromAppManifestJson(string jsonText)
        {
            AppManifest m = ParseAndValidateAppManifest(jsonText);
            return m.RuntimeId;
        }

        public static void VerifyAppDirectoryAgainstManifest(string appDir, AppManifest manifest)
        {
            string appFull = Path.GetFullPath(DiskPlanner.StripExtendedPrefix(appDir))
                .TrimEnd(Path.DirectorySeparatorChar) + Path.DirectorySeparatorChar;
            foreach (ManifestFileRecord rec in manifest.Files)
            {
                string relWin = rec.Path.Replace('/', Path.DirectorySeparatorChar);
                string full = Path.GetFullPath(Path.Combine(appDir, relWin));
                if (!full.StartsWith(appFull, StringComparison.OrdinalIgnoreCase))
                    throw new InvalidDataException("Manifest path escapes app directory: " + rec.Path);
                string lp = MigrationEngine.LongPath(full);
                if (!File.Exists(lp))
                    throw new FileNotFoundException("Manifest file missing after update: " + rec.Path, full);
                var fi = new FileInfo(lp);
                if (fi.Length != rec.Bytes)
                    throw new InvalidDataException("Manifest file size mismatch for " + rec.Path);
                string actualSha = DownloadEngine.ComputeSha256(lp, System.Threading.CancellationToken.None);
                if (!string.Equals(actualSha, rec.Sha256, StringComparison.OrdinalIgnoreCase))
                    throw new InvalidDataException("Manifest file SHA-256 mismatch for " + rec.Path);
            }
        }

        private static void AppendJsonString(StringBuilder sb, string value)
        {
            sb.Append('"');
            if (!string.IsNullOrEmpty(value))
            {
                for (int i = 0; i < value.Length; i++)
                {
                    char c = value[i];
                    if (c == '"') sb.Append("\\\"");
                    else if (c == '\\') sb.Append("\\\\");
                    else if (c == '\b') sb.Append("\\b");
                    else if (c == '\f') sb.Append("\\f");
                    else if (c == '\n') sb.Append("\\n");
                    else if (c == '\r') sb.Append("\\r");
                    else if (c == '\t') sb.Append("\\t");
                    else if (c < 0x20) sb.AppendFormat(CultureInfo.InvariantCulture, "\\u{0:x4}", (int)c);
                    else sb.Append(c);
                }
            }
            sb.Append('"');
        }

        public static string Sha256Hex(byte[] data)
        {
            using (var sha = SHA256.Create())
            {
                byte[] hash = sha.ComputeHash(data);
                return BitConverter.ToString(hash).Replace("-", "").ToLowerInvariant();
            }
        }

        private static bool ConstantTimeEquals(string a, string b)
        {
            if (a == null || b == null || a.Length != b.Length) return false;
            int diff = 0;
            for (int i = 0; i < a.Length; i++) diff |= a[i] ^ b[i];
            return diff == 0;
        }
    }
}
