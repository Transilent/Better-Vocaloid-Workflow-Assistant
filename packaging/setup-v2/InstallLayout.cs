using System;
using System.Collections;
using System.Collections.Generic;
using System.Globalization;
using System.IO;
using System.Reflection;
using System.Text;
using System.Web.Script.Serialization;

namespace VwaOnlineInstaller
{
    internal sealed class PackDescriptor
    {
        public string Id = "";
        public bool Mandatory;
        public bool SelectedByDefault;
        public bool IndividualOnly;
        public List<string> Components = new List<string>();
        public long EstimatedDownloadBytes;
        public long EstimatedDiskBytes;
    }

    internal sealed class LayoutInspection
    {
        public string Kind = "none"; // none, split, flat, corrupt_layout, unrecognized_nonempty
        public string InstallId = "";
        public string Mode = "user";
        public string Version = "";
        public string NestedHint = "";
        public List<string> InstalledPacks = new List<string>();
    }

    internal static class InstallLayout
    {
        public const int SchemaVersion = 2;
        public const string ProductId = "Transilent.VWA";
        public const string AppSubdir = "app";
        public const string DataSubdir = "data";
        public const string ComponentsSubdir = "components-data";
        public const string JobsSubdir = "jobs";
        public const string MaintenanceSubdir = ".vwa";
        public const string LauncherFile = "VWA.exe";
        public const string SetupFile = "VWA-Setup.exe";

        private static readonly JavaScriptSerializer Json = new JavaScriptSerializer { MaxJsonLength = 4 * 1024 * 1024 };

        public static List<PackDescriptor> LoadPackPolicy()
        {
            var list = new List<PackDescriptor>();
            var defaults = new Dictionary<string, long[]>(StringComparer.OrdinalIgnoreCase)
            {
                { "core", new[] { 295L * 1024L * 1024L, 650L * 1024L * 1024L } },
                { "pack_ai_base", new[] { 934268798L, 980L * 1024L * 1024L } },
                { "pack_ja_lyrics", new[] { 307682776L, 330L * 1024L * 1024L } },
                { "pack_zh_lyrics", new[] { 4733583702L, 4800L * 1024L * 1024L } },
                { "pack_optional", new[] { 310L * 1024L * 1024L, 350L * 1024L * 1024L } }
            };

            try
            {
                using (Stream s = Assembly.GetExecutingAssembly().GetManifestResourceStream("VwaSetup.PackPolicy.json"))
                {
                    if (s != null)
                    {
                        using (var reader = new StreamReader(s, Encoding.UTF8))
                        {
                            var doc = Json.DeserializeObject(reader.ReadToEnd()) as Dictionary<string, object>;
                            object rawPacks;
                            if (doc != null && doc.TryGetValue("packs", out rawPacks) && rawPacks is Dictionary<string, object>)
                            {
                                string[] order = { "core", "pack_ai_base", "pack_ja_lyrics", "pack_zh_lyrics", "pack_optional" };
                                var packsMap = (Dictionary<string, object>)rawPacks;
                                foreach (string id in order)
                                {
                                    object entryObj;
                                    if (!packsMap.TryGetValue(id, out entryObj) || !(entryObj is Dictionary<string, object>))
                                        continue;
                                    var entry = (Dictionary<string, object>)entryObj;
                                    var desc = new PackDescriptor
                                    {
                                        Id = id,
                                        Mandatory = GetBool(entry, "mandatory"),
                                        SelectedByDefault = GetBool(entry, "selected_by_default"),
                                        IndividualOnly = GetBool(entry, "individual_only")
                                    };
                                    object compObj;
                                    if (entry.TryGetValue("components", out compObj) && compObj is IEnumerable && !(compObj is string))
                                    {
                                        foreach (object c in (IEnumerable)compObj)
                                            if (c != null) desc.Components.Add(Convert.ToString(c, CultureInfo.InvariantCulture));
                                    }
                                    long[] est;
                                    if (defaults.TryGetValue(id, out est))
                                    {
                                        desc.EstimatedDownloadBytes = est[0];
                                        desc.EstimatedDiskBytes = est[1];
                                    }
                                    list.Add(desc);
                                }
                            }
                        }
                    }
                }
            }
            catch (Exception ex)
            {
                SetupLog.Warn("LAYOUT", "Failed to load embedded pack-policy.json: " + ex.Message);
            }

            if (list.Count == 0)
            {
                list.Add(new PackDescriptor { Id = "core", Mandatory = true, SelectedByDefault = true, EstimatedDownloadBytes = 295L * 1024L * 1024L, EstimatedDiskBytes = 650L * 1024L * 1024L });
                list.Add(new PackDescriptor { Id = "pack_ai_base", SelectedByDefault = true, EstimatedDownloadBytes = 934268798L, EstimatedDiskBytes = 980L * 1024L * 1024L });
                list.Add(new PackDescriptor { Id = "pack_ja_lyrics", SelectedByDefault = true, EstimatedDownloadBytes = 307682776L, EstimatedDiskBytes = 330L * 1024L * 1024L });
                list.Add(new PackDescriptor { Id = "pack_zh_lyrics", SelectedByDefault = false, EstimatedDownloadBytes = 4733583702L, EstimatedDiskBytes = 4800L * 1024L * 1024L });
            }
            return list;
        }

        private static bool GetBool(Dictionary<string, object> d, string key)
        {
            object v;
            if (d != null && d.TryGetValue(key, out v) && v is bool) return (bool)v;
            return false;
        }

        public static List<string> NormalizeSelectedPacks(IEnumerable<string> requested)
        {
            var set = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
            set.Add("core");
            if (requested != null)
            {
                foreach (string raw in requested)
                {
                    string p = (raw ?? "").Trim().ToLowerInvariant();
                    if (p == "core" || p == "pack_ai_base" || p == "pack_ja_lyrics" || p == "pack_zh_lyrics")
                        set.Add(p);
                }
            }
            var ordered = new List<string>();
            foreach (string id in new[] { "core", "pack_ai_base", "pack_ja_lyrics", "pack_zh_lyrics" })
                if (set.Contains(id)) ordered.Add(id);
            return ordered;
        }

        public static LayoutInspection Inspect(string targetDir)
        {
            var res = new LayoutInspection();
            if (string.IsNullOrWhiteSpace(targetDir)) return res;
            string clean;
            try { clean = MigrationEngine.NormalizeInstallPath(targetDir); }
            catch (Exception) { return res; }
            string longClean = MigrationEngine.LongPath(clean);
            if (!Directory.Exists(longClean)) return res;

            string layoutPath = Path.Combine(clean, "layout.json");
            string layoutLong = MigrationEngine.LongPath(layoutPath);
            if (File.Exists(layoutLong))
            {
                try
                {
                    if (MigrationEngine.IsReparsePoint(layoutPath))
                    {
                        res.Kind = "corrupt_layout";
                        return res;
                    }
                    string text = File.ReadAllText(layoutLong, Encoding.UTF8).TrimStart('\uFEFF');
                    var doc = Json.DeserializeObject(text) as Dictionary<string, object>;
                    if (!ValidateLayoutObject(doc, clean))
                    {
                        res.Kind = "corrupt_layout";
                        return res;
                    }
                    res.Kind = "split";
                    res.InstallId = ReleaseCatalog.GetString(doc, "install_id");
                    res.Mode = ReleaseCatalog.GetString(doc, "mode");
                    res.Version = ReadVersionJson(Path.Combine(clean, AppSubdir, "version.json"));
                    ReadInstallMeta(clean, res);
                    return res;
                }
                catch (Exception)
                {
                    res.Kind = "corrupt_layout";
                    return res;
                }
            }

            string[] entries;
            try { entries = Directory.GetFileSystemEntries(longClean); }
            catch (Exception) { entries = new string[0]; }
            if (entries.Length == 0)
            {
                res.Kind = "none";
                return res;
            }

            InstallProbe flat = MigrationEngine.InspectInstall(clean);
            if (flat.HasLauncher || !string.IsNullOrEmpty(flat.Version))
            {
                res.Kind = "flat";
                res.Version = flat.Version;
                return res;
            }

            res.Kind = "unrecognized_nonempty";
            res.NestedHint = MigrationEngine.FindNestedInstallHint(clean, 2);
            return res;
        }

        public static bool ValidateLayoutObject(Dictionary<string, object> doc, string installRoot)
        {
            if (doc == null) return false;
            if (ReleaseCatalog.GetLong(doc, "schema") != SchemaVersion) return false;
            if (!string.Equals(ReleaseCatalog.GetString(doc, "product"), ProductId, StringComparison.Ordinal)) return false;
            string mode = ReleaseCatalog.GetString(doc, "mode");
            if (mode != "user" && mode != "portable") return false;
            if (ReleaseCatalog.GetString(doc, "app") != AppSubdir) return false;
            if (ReleaseCatalog.GetString(doc, "data") != DataSubdir) return false;
            if (ReleaseCatalog.GetString(doc, "components") != ComponentsSubdir) return false;
            if (ReleaseCatalog.GetString(doc, "jobs") != JobsSubdir) return false;
            if (ReleaseCatalog.GetString(doc, "maintenance") != MaintenanceSubdir) return false;
            if (ReleaseCatalog.GetString(doc, "launcher") != LauncherFile) return false;
            if (ReleaseCatalog.GetString(doc, "setup") != SetupFile) return false;
            foreach (string rel in new[] { AppSubdir, DataSubdir, ComponentsSubdir, JobsSubdir, MaintenanceSubdir, LauncherFile, SetupFile })
            {
                string full = Path.Combine(installRoot, rel);
                if (MigrationEngine.IsReparsePoint(full)) return false;
            }
            return true;
        }

        private static string ReadVersionJson(string path)
        {
            try
            {
                string lp = MigrationEngine.LongPath(path);
                if (!File.Exists(lp)) return "";
                var doc = Json.DeserializeObject(File.ReadAllText(lp, Encoding.UTF8).TrimStart('\uFEFF')) as Dictionary<string, object>;
                return ReleaseCatalog.GetString(doc, "version");
            }
            catch (Exception) { return ""; }
        }

        private static void ReadInstallMeta(string installRoot, LayoutInspection target)
        {
            try
            {
                string metaPath = MigrationEngine.LongPath(Path.Combine(installRoot, MaintenanceSubdir, "install.json"));
                if (!File.Exists(metaPath)) return;
                var doc = Json.DeserializeObject(File.ReadAllText(metaPath, Encoding.UTF8).TrimStart('\uFEFF')) as Dictionary<string, object>;
                if (doc == null) return;
                if (string.IsNullOrEmpty(target.InstallId))
                    target.InstallId = ReleaseCatalog.GetString(doc, "install_id");
                object rawPacks;
                if (doc.TryGetValue("installed_packs", out rawPacks) && rawPacks is IEnumerable && !(rawPacks is string))
                {
                    foreach (object item in (IEnumerable)rawPacks)
                        if (item != null) target.InstalledPacks.Add(Convert.ToString(item, CultureInfo.InvariantCulture));
                }
            }
            catch (Exception) { }
        }

        public static void EnsureSplitDirectories(string installRoot)
        {
            foreach (string rel in new[] { AppSubdir, DataSubdir, ComponentsSubdir, JobsSubdir, MaintenanceSubdir, Path.Combine(MaintenanceSubdir, "transactions"), Path.Combine(MaintenanceSubdir, "logs") })
            {
                string p = MigrationEngine.LongPath(Path.Combine(installRoot, rel));
                MigrationEngine.RetryIo(delegate { Directory.CreateDirectory(p); });
            }
        }

        public static string WriteLayoutAndInstallMetadata(
            string installRoot,
            string mode,
            string version,
            List<string> installedPacks,
            string existingInstallId)
        {
            string normMode = string.Equals(mode, "portable", StringComparison.OrdinalIgnoreCase) ? "portable" : "user";
            string installId = string.IsNullOrWhiteSpace(existingInstallId) ? Guid.NewGuid().ToString("D") : existingInstallId;
            EnsureSplitDirectories(installRoot);

            var layoutDoc = new Dictionary<string, object>
            {
                { "schema", SchemaVersion },
                { "product", ProductId },
                { "install_id", installId },
                { "mode", normMode },
                { "app", AppSubdir },
                { "data", DataSubdir },
                { "components", ComponentsSubdir },
                { "jobs", JobsSubdir },
                { "maintenance", MaintenanceSubdir },
                { "launcher", LauncherFile },
                { "setup", SetupFile }
            };
            WriteAtomicJson(Path.Combine(installRoot, "layout.json"), layoutDoc);

            string jobsRoot = Path.Combine(installRoot, JobsSubdir);
            string nowIso = DateTime.UtcNow.ToString("yyyy-MM-ddTHH:mm:ssZ", CultureInfo.InvariantCulture);
            var installMeta = new Dictionary<string, object>
            {
                { "schema", SchemaVersion },
                { "product", ProductId },
                { "install_id", installId },
                { "mode", normMode },
                { "version", version ?? "" },
                { "installed_packs", NormalizeSelectedPacks(installedPacks).ToArray() },
                { "effective_jobs_root", DiskPlanner.StripExtendedPrefix(jobsRoot) },
                { "updated_at", nowIso }
            };
            WriteAtomicJson(Path.Combine(installRoot, MaintenanceSubdir, "install.json"), installMeta);
            return installId;
        }

        public static void WriteAtomicJson(string path, object payload)
        {
            string lp = MigrationEngine.LongPath(path);
            string parent = Path.GetDirectoryName(path);
            if (!string.IsNullOrEmpty(parent))
                MigrationEngine.RetryIo(delegate { Directory.CreateDirectory(MigrationEngine.LongPath(parent)); });
            string tmp = MigrationEngine.LongPath(path + "." + Guid.NewGuid().ToString("N") + ".tmp");
            string content = FormatPrettyJson(Json.Serialize(payload)) + "\n";
            try
            {
                MigrationEngine.RetryIo(delegate { File.WriteAllText(tmp, content, new UTF8Encoding(false)); });
                MigrationEngine.RetryIo(delegate
                {
                    if (File.Exists(lp)) File.Replace(tmp, lp, null);
                    else File.Move(tmp, lp);
                });
            }
            finally
            {
                try { if (File.Exists(tmp)) File.Delete(tmp); } catch (Exception) { }
            }
        }

        public static string FormatPrettyJson(string json)
        {
            if (string.IsNullOrEmpty(json)) return "{}";
            var sb = new StringBuilder(json.Length + 128);
            bool inString = false;
            bool escaped = false;
            int indent = 0;
            for (int i = 0; i < json.Length; i++)
            {
                char ch = json[i];
                if (inString)
                {
                    sb.Append(ch);
                    if (escaped) escaped = false;
                    else if (ch == '\\') escaped = true;
                    else if (ch == '"') inString = false;
                    continue;
                }
                if (ch == '"') { inString = true; sb.Append(ch); }
                else if (ch == '{' || ch == '[')
                {
                    sb.Append(ch);
                    if (i + 1 < json.Length && (json[i + 1] == '}' || json[i + 1] == ']')) continue;
                    sb.Append('\n');
                    indent++;
                    sb.Append(' ', indent * 2);
                }
                else if (ch == '}' || ch == ']')
                {
                    if (i > 0 && (json[i - 1] == '{' || json[i - 1] == '[')) { sb.Append(ch); continue; }
                    sb.Append('\n');
                    indent = Math.Max(0, indent - 1);
                    sb.Append(' ', indent * 2);
                    sb.Append(ch);
                }
                else if (ch == ',')
                {
                    sb.Append(",\n");
                    sb.Append(' ', indent * 2);
                }
                else if (ch == ':') sb.Append(": ");
                else if (!char.IsWhiteSpace(ch)) sb.Append(ch);
            }
            return sb.ToString();
        }
    }
}
