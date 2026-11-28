using System;
using System.Collections;
using System.Collections.Generic;
using System.IO;
using System.Text;
using System.Web.Script.Serialization;

namespace VwaMigration
{
    // This mirror is checked against migration-rules.json by test_migration_rules.py.
    internal static class MigrationRules
    {
        internal const string VersionFile = "version.json";
        internal const string VersionKey = "version";
        internal const string ConfigFile = "config.json";
        internal const string ConfigExampleFile = "config.example.json";
        internal const string InternalPathPrefix = "@/";
        internal static readonly string RewriteMode = "source_rooted_absolute_paths";

        internal const string Jobs = "jobs";
        internal const string Presets = "user-presets";
        internal const string Publish = "publish-packages";
        internal const string Accounts = "cache\\accounts";
        internal const string Optional = "dependencies\\optional";

        internal static readonly string[] UserDataDirectories = { Jobs, Presets, Publish, Accounts, Optional };
        internal static readonly string[] UserStateJsonFiles =
        {
            "cache\\workspace.json", "cache\\appearance.json",
            "cache\\ui-state.json", "cache\\recent-items.json"
        };
        internal static readonly string[] QwenWeightFiles =
        {
            "dependencies\\vocal2midi\\experiments\\Qwen3-ASR-1.7B-dml\\qwen3_asr_encoder_backend.fp16.onnx",
            "dependencies\\vocal2midi\\experiments\\Qwen3-ASR-1.7B-dml\\qwen3_asr_encoder_frontend.fp16.onnx",
            "dependencies\\vocal2midi\\experiments\\Qwen3-ASR-1.7B-dml\\qwen3_asr_llm.f16.gguf"
        };
        internal static readonly HashSet<string> ProtectedConfigKeys =
            new HashSet<string>(StringComparer.OrdinalIgnoreCase)
        {
            "python",
            "vocal2midi",
            "ffmpeg",
            "mdx_model",
            "mdx_metadata",
            "chorus_model",
            "chorus_metadata",
            "publish_browser_executable"
        };

        internal const string LegacyVersion = "3.0.0";
        internal const string TargetVersion = "4.0.0";
        internal const string ProjectFile = "jobs/{song}/project.vwa.json";
        internal const string UiStateFile = "cache/ui-state.json";
        internal static readonly string[] LegacyProjectFiles = { "jobs/{song}/status.json", "jobs/{song}/task.json", "jobs/{song}/request.json" };
        internal static readonly string[] LegacyUiStateFiles =
        {
            "cache/workspace.json", "cache/appearance.json", "cache/recent-items.json"
        };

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

        internal static int MigrateStateFiles(string oldRoot, string newRoot)
        {
            int count = 0;
            var serializer = new JavaScriptSerializer { MaxJsonLength = 4 * 1024 * 1024 };
            foreach (string relative in UserStateJsonFiles)
            {
                var source = Path.Combine(oldRoot, relative);
                var target = Path.Combine(newRoot, relative);
                if (!File.Exists(source) || File.Exists(target)) continue;
                Directory.CreateDirectory(Path.GetDirectoryName(target));
                try
                {
                    string text = File.ReadAllText(source, Encoding.UTF8).TrimStart('\uFEFF');
                    string rewritten = serializer.Serialize(RewritePaths(serializer.DeserializeObject(text), oldRoot, newRoot));
                    using (var stream = new FileStream(target, FileMode.CreateNew))
                    using (var writer = new StreamWriter(stream, new UTF8Encoding(false)))
                        writer.WriteLine(rewritten);
                    count++;
                }
                catch (Exception)
                {
                    if (!File.Exists(target))
                    {
                        File.Copy(source, target, false);
                        count++;
                    }
                }
            }
            return count;
        }
    }
}
