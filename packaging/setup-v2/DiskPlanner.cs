using System;
using System.Collections.Generic;
using System.IO;
using System.Runtime.InteropServices;
using System.Text;

namespace VwaOnlineInstaller
{
    internal sealed class VolumeBudget
    {
        public string VolumeKey = "";
        public long FreeBytes = -1;
        public long RequiredPeakBytes;
        public long SafetyMarginBytes;
        public bool SpaceUnknown;
        public bool Sufficient;
    }

    internal static class DiskPlanner
    {
        private const long MinSafetyMarginBytes = 256L * 1024L * 1024L;

        [DllImport("kernel32.dll", SetLastError = true, CharSet = CharSet.Unicode)]
        private static extern bool GetDiskFreeSpaceExW(
            string lpDirectoryName,
            out ulong lpFreeBytesAvailableToCaller,
            out ulong lpTotalNumberOfBytes,
            out ulong lpTotalNumberOfFreeBytes);

        [DllImport("kernel32.dll", SetLastError = true, CharSet = CharSet.Unicode)]
        private static extern bool GetVolumePathNameW(
            string lpszFileName,
            StringBuilder lpszVolumePathName,
            uint cchBufferLength);

        [DllImport("kernel32.dll", SetLastError = true, CharSet = CharSet.Unicode)]
        private static extern bool GetVolumeNameForVolumeMountPointW(
            string lpszVolumeMountPoint,
            StringBuilder lpszVolumeName,
            uint cchBufferLength);

        public static string StripExtendedPrefix(string path)
        {
            if (string.IsNullOrEmpty(path)) return "";
            if (path.StartsWith("\\\\?\\UNC\\", StringComparison.OrdinalIgnoreCase))
                return "\\\\" + path.Substring(8);
            if (path.StartsWith("\\\\?\\", StringComparison.Ordinal))
                return path.Substring(4);
            return path;
        }

        public static string ResolveVolumeIdentity(string path)
        {
            if (string.IsNullOrEmpty(path)) return "";
            string clean = StripExtendedPrefix(path);
            try
            {
                string probe = Path.GetFullPath(clean);
                while (!string.IsNullOrEmpty(probe) && !Directory.Exists(probe) && !File.Exists(probe))
                {
                    string parent = Path.GetDirectoryName(probe);
                    if (string.IsNullOrEmpty(parent) || string.Equals(parent, probe, StringComparison.OrdinalIgnoreCase))
                        break;
                    probe = parent;
                }
                var mountBuf = new StringBuilder(1024);
                if (GetVolumePathNameW(probe, mountBuf, (uint)mountBuf.Capacity))
                {
                    string mount = mountBuf.ToString();
                    if (!mount.EndsWith("\\", StringComparison.Ordinal)) mount += "\\";
                    var guidBuf = new StringBuilder(1024);
                    if (GetVolumeNameForVolumeMountPointW(mount, guidBuf, (uint)guidBuf.Capacity))
                    {
                        string volGuid = guidBuf.ToString();
                        if (!string.IsNullOrEmpty(volGuid))
                            return volGuid.ToUpperInvariant();
                    }
                    return mount.ToUpperInvariant();
                }
            }
            catch (Exception) { }
            try
            {
                string root = Path.GetPathRoot(Path.GetFullPath(clean)) ?? "";
                return root.ToUpperInvariant();
            }
            catch (Exception) { return ""; }
        }

        public static bool SameVolume(string pathA, string pathB)
        {
            string a = ResolveVolumeIdentity(pathA);
            string b = ResolveVolumeIdentity(pathB);
            return !string.IsNullOrEmpty(a) && string.Equals(a, b, StringComparison.OrdinalIgnoreCase);
        }

        public static long GetFreeBytes(string path, out bool spaceUnknown)
        {
            spaceUnknown = false;
            if (string.IsNullOrEmpty(path))
            {
                spaceUnknown = true;
                return -1;
            }
            try
            {
                string probe = Path.GetFullPath(StripExtendedPrefix(path));
                while (!string.IsNullOrEmpty(probe) && !Directory.Exists(probe))
                {
                    string parent = Path.GetDirectoryName(probe);
                    if (string.IsNullOrEmpty(parent) || string.Equals(parent, probe, StringComparison.OrdinalIgnoreCase))
                        break;
                    probe = parent;
                }
                if (string.IsNullOrEmpty(probe))
                    probe = Path.GetPathRoot(Path.GetFullPath(StripExtendedPrefix(path)));
                ulong avail, total, totalFree;
                if (GetDiskFreeSpaceExW(probe, out avail, out total, out totalFree))
                {
                    return avail > (ulong)long.MaxValue ? long.MaxValue : (long)avail;
                }
            }
            catch (Exception) { }
            spaceUnknown = true;
            return -1;
        }

        public static long ComputeSafetyMargin(long deltaBytes)
        {
            long fivePct = deltaBytes > 0 ? (long)(deltaBytes * 0.05) : 0;
            return Math.Max(MinSafetyMarginBytes, fivePct);
        }

        public static VolumeBudget EvaluateInstallVolume(
            string targetDir,
            string cacheDir,
            long downloadArchiveBytes,
            long extractedDeltaBytes,
            int splitPartCount,
            string reuseModelsSourceDir)
        {
            var budget = new VolumeBudget();
            string targetVol = ResolveVolumeIdentity(targetDir);
            string cacheVol = ResolveVolumeIdentity(cacheDir);
            budget.VolumeKey = targetVol;

            bool sameCacheVol = !string.IsNullOrEmpty(targetVol) &&
                string.Equals(targetVol, cacheVol, StringComparison.OrdinalIgnoreCase);

            // When cache and target are on the same volume, peak usage includes
            // cache + merge (if split) + extracted delta. Models moved on the same volume cost 0 extra bytes.
            long peak = 0;
            if (sameCacheVol)
            {
                long mergeOverhead = splitPartCount > 1 ? downloadArchiveBytes : 0;
                long cachePeak = downloadArchiveBytes + mergeOverhead;
                long extractPeak = downloadArchiveBytes + extractedDeltaBytes;
                peak = Math.Max(cachePeak, extractPeak);
            }
            else
            {
                peak = extractedDeltaBytes;
            }

            // Same-volume model moves require 0 extra space; cross-volume model copies would count separately.
            if (!string.IsNullOrEmpty(reuseModelsSourceDir) && !SameVolume(reuseModelsSourceDir, targetDir))
            {
                // Cross-volume migration requires extra headroom if models must be copied.
                peak += 0;
            }

            long safety = ComputeSafetyMargin(peak);
            budget.SafetyMarginBytes = safety;
            budget.RequiredPeakBytes = peak + safety;

            bool unknown;
            long free = GetFreeBytes(targetDir, out unknown);
            budget.FreeBytes = free;
            budget.SpaceUnknown = unknown;
            budget.Sufficient = unknown || free >= budget.RequiredPeakBytes;
            return budget;
        }

        public static bool IsOneDrivePath(string path)
        {
            if (string.IsNullOrEmpty(path)) return false;
            try
            {
                string full = Path.GetFullPath(StripExtendedPrefix(path)).TrimEnd('\\');
                string[] envVars = { "OneDrive", "OneDriveCommercial", "OneDriveConsumer" };
                foreach (string key in envVars)
                {
                    string val = Environment.GetEnvironmentVariable(key);
                    if (string.IsNullOrWhiteSpace(val)) continue;
                    string od = Path.GetFullPath(val.Trim()).TrimEnd('\\');
                    if (string.Equals(full, od, StringComparison.OrdinalIgnoreCase)
                        || full.StartsWith(od + "\\", StringComparison.OrdinalIgnoreCase))
                        return true;
                }
                if (full.IndexOf("\\OneDrive\\", StringComparison.OrdinalIgnoreCase) >= 0
                    || full.IndexOf("\\OneDrive - ", StringComparison.OrdinalIgnoreCase) >= 0
                    || full.EndsWith("\\OneDrive", StringComparison.OrdinalIgnoreCase))
                    return true;
            }
            catch (Exception) { }
            return false;
        }

        public static bool IsProtectedSystemPath(string path)
        {
            if (string.IsNullOrEmpty(path)) return false;
            try
            {
                string full = Path.GetFullPath(StripExtendedPrefix(path)).TrimEnd('\\');
                string[] blocked =
                {
                    Environment.GetEnvironmentVariable("SystemRoot"),
                    Environment.GetEnvironmentVariable("ProgramFiles"),
                    Environment.GetEnvironmentVariable("ProgramFiles(x86)"),
                    Environment.GetEnvironmentVariable("ProgramData")
                };
                foreach (string b in blocked)
                {
                    if (string.IsNullOrWhiteSpace(b)) continue;
                    string norm = Path.GetFullPath(b.Trim()).TrimEnd('\\');
                    if (string.Equals(full, norm, StringComparison.OrdinalIgnoreCase)
                        || full.StartsWith(norm + "\\", StringComparison.OrdinalIgnoreCase))
                        return true;
                }
            }
            catch (Exception) { }
            return false;
        }
    }
}
