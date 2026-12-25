using System;
using System.Collections;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using System.Reflection;
using System.Text;
using System.Web.Script.Serialization;

[assembly: AssemblyVersion("4.2.0.0")]
[assembly: AssemblyFileVersion("4.2.0.0")]
[assembly: AssemblyInformationalVersion("4.2.0-beta.2")]

namespace VwaMigration
{
    internal static class MigrationRules
    {
        private const string Resource = "VwaMigration.Rules.json";
        private static readonly JavaScriptSerializer Json = new JavaScriptSerializer { MaxJsonLength = 4 * 1024 * 1024 };
        private static readonly Dictionary<string, object> Policy = Load();
        private static readonly Dictionary<string, object> Probe = Section(Policy, "version_probe");
        private static readonly Dictionary<string, object> Config = Section(Policy, "config");
        private static readonly Dictionary<string, object> Directories = Section(Policy, "directories");
        private static readonly Dictionary<string, object> Upgrade = Section(Policy, "v3_to_v4");
        private static readonly Dictionary<string, object> Variants = Section(Policy, "portable_variants");

        internal static readonly string VersionFile = Text(Probe, "file");
        internal static readonly string VersionKey = Text(Probe, "key");
        internal static readonly string ConfigFile = Text(Config, "file");
        internal static readonly string ConfigExampleFile = Text(Config, "example_file");
        internal static readonly string InternalPathPrefix = Text(Config, "relative_prefix");
        internal static readonly string RewriteMode = Text(Config, "rewrite_mode");
        internal static readonly string TargetVersion = Text(Upgrade, "target_version");

        internal static readonly string Jobs = Text(Directories, "jobs");
        internal static readonly string Presets = Text(Directories, "presets");
        internal static readonly string Publish = Text(Directories, "publish");
        internal static readonly string Accounts = Text(Directories, "accounts");
        internal static readonly string TuningSessions = Text(Directories, "tuning_sessions");
        internal static readonly string Optional = Text(Directories, "optional");
        internal static readonly string Runtimes = Text(Directories, "runtimes");
        internal static readonly string[] UserDataDirectories = { Jobs, Presets, Publish, Accounts, TuningSessions, Optional, Runtimes };
        internal static readonly string[] UserStateJsonFiles = Paths(Policy, "state_json");
        internal static readonly string[] QwenWeightFiles = Paths(Policy, "qwen_weight_files");
        internal static readonly string[] QwenRuntimeFiles = Paths(Policy, "qwen_runtime_files");
        internal static readonly string[] BaseModelDirectories = Paths(Policy, "base_model_directories");
        internal static readonly string[] V4DeltaModelDirectories = Paths(Policy, "v4_delta_model_directories");
        internal static readonly HashSet<string> ProtectedConfigKeys =
            new HashSet<string>(Paths(Config, "protected_keys"), StringComparer.OrdinalIgnoreCase);

        private static Dictionary<string, object> Load()
        {
            var stream = Assembly.GetExecutingAssembly().GetManifestResourceStream(Resource);
            if (stream == null) throw new InvalidDataException("Missing embedded migration rules.");
            using (var reader = new StreamReader(stream, Encoding.UTF8))
            {
                var policy = Json.DeserializeObject(reader.ReadToEnd()) as Dictionary<string, object>;
                if (policy == null || !policy.ContainsKey("schema") || !Equals(policy["schema"], 1))
                    throw new InvalidDataException("Unsupported migration rules.");
                return policy;
            }
        }

        private static Dictionary<string, object> Section(Dictionary<string, object> value, string key)
        {
            return (Dictionary<string, object>)value[key];
        }

        private static string Text(Dictionary<string, object> value, string key)
        {
            return (string)value[key];
        }

        private static string[] Paths(Dictionary<string, object> value, string key)
        {
            return ((IEnumerable)value[key]).Cast<string>().ToArray();
        }

        internal static bool KnownVariant(string name)
        {
            return Variants.ContainsKey(name ?? "");
        }

        internal static string VariantMetadata(string name)
        {
            return Text(Section(Variants, name), "metadata");
        }

        internal static string InstalledVariant(string root)
        {
            try
            {
                var path = Path.Combine(root, "release-inventory.json");
                var inventory = Json.DeserializeObject(File.ReadAllText(path, Encoding.UTF8)) as Dictionary<string, object>;
                object value;
                if (inventory != null && inventory.TryGetValue("variant", out value) && KnownVariant(value as string))
                    return (string)value;
            }
            catch (IOException) { }
            catch (ArgumentException) { }
            catch (InvalidOperationException) { }
            return "";
        }

        internal static object RewritePaths(object value, string oldRoot, string newRoot)
        {
            var dict = value as Dictionary<string, object>;
            if (dict != null)
            {
                var copy = new Dictionary<string, object>(dict.Count);
                foreach (var pair in dict) copy[pair.Key] = RewritePaths(pair.Value, oldRoot, newRoot);
                return copy;
            }
            var list = value as IList;
            if (list != null)
            {
                var copy = new object[list.Count];
                for (int i = 0; i < list.Count; i++) copy[i] = RewritePaths(list[i], oldRoot, newRoot);
                return copy;
            }
            var text = value as string;
            if (text == null || text.Length <= 2 || text.StartsWith(InternalPathPrefix, StringComparison.Ordinal))
                return value;

            switch (RewriteMode)
            {
                case "source_rooted_absolute_paths":
                    string source = Path.GetFullPath(oldRoot).TrimEnd('\\');
                    string target = Path.GetFullPath(newRoot).TrimEnd('\\');
                    string candidate = text.Replace('/', '\\');
                    if (!candidate.StartsWith("\\\\", StringComparison.Ordinal) &&
                        !(candidate.Length >= 3 && candidate[1] == ':' && candidate[2] == '\\'))
                        return value;
                    try { candidate = Path.GetFullPath(candidate); }
                    catch (ArgumentException) { return value; }
                    catch (NotSupportedException) { return value; }
                    if (candidate.Equals(source, StringComparison.OrdinalIgnoreCase))
                        return target;
                    if (candidate.StartsWith(source + "\\", StringComparison.OrdinalIgnoreCase))
                        return target + candidate.Substring(source.Length);
                    break;
            }
            return value;
        }

        private static string LongPath(string path)
        {
            if (string.IsNullOrEmpty(path)) return path;
            if (path.StartsWith("\\\\?\\", StringComparison.Ordinal)) return path;
            string full = Path.GetFullPath(path);
            if (full.StartsWith("\\\\?\\", StringComparison.Ordinal) || full.Length < 240) return full;
            if (full.StartsWith("\\\\", StringComparison.Ordinal)) return "\\\\?\\UNC\\" + full.Substring(2);
            return "\\\\?\\" + full;
        }

        internal static int MigrateStateFiles(string oldRoot, string newRoot)
        {
            int count = 0;
            var serializer = new JavaScriptSerializer { MaxJsonLength = 4 * 1024 * 1024 };
            foreach (string relative in UserStateJsonFiles)
            {
                var source = Path.Combine(oldRoot, relative);
                var target = Path.Combine(newRoot, relative);
                var srcLong = LongPath(source);
                var dstLong = LongPath(target);
                if (!File.Exists(srcLong) || File.Exists(dstLong)) continue;
                var parent = Path.GetDirectoryName(target);
                if (!string.IsNullOrEmpty(parent)) Directory.CreateDirectory(LongPath(parent));
                try
                {
                    string text = File.ReadAllText(srcLong, Encoding.UTF8).TrimStart('\uFEFF');
                    string rewritten = serializer.Serialize(RewritePaths(serializer.DeserializeObject(text), oldRoot, newRoot));
                    using (var stream = new FileStream(dstLong, FileMode.CreateNew))
                    using (var writer = new StreamWriter(stream, new UTF8Encoding(false)))
                        writer.WriteLine(rewritten);
                    count++;
                }
                catch (Exception)
                {
                    if (!File.Exists(dstLong))
                    {
                        File.Copy(srcLong, dstLong, false);
                        count++;
                    }
                }
            }
            return count;
        }
    }
}
