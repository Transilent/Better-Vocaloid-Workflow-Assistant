using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Globalization;
using System.IO;
using System.IO.Compression;
using System.Reflection;
using System.Security.Cryptography;
using System.Text;
using System.Threading;
using System.Web.Script.Serialization;

namespace VwaOnlineInstaller
{
    internal static class UpdateEngine
    {
        private static readonly JavaScriptSerializer Json = new JavaScriptSerializer { MaxJsonLength = 16 * 1024 * 1024 };

        public static int RunApplyUpdate(
            string targetDir,
            string txId,
            int waitPid,
            int waitParentPid,
            bool isWorker,
            bool noLaunch)
        {
            string selfExe = Assembly.GetExecutingAssembly().Location;
            if (string.IsNullOrWhiteSpace(targetDir))
            {
                string selfDir = Path.GetDirectoryName(selfExe) ?? "";
                if (File.Exists(Path.Combine(selfDir, "layout.json")) || File.Exists(Path.Combine(selfDir, "VWA.exe")))
                    targetDir = selfDir;
                else
                    targetDir = WindowsIntegration.DefaultInstallDir();
            }
            if (string.IsNullOrWhiteSpace(txId) || txId == "." || txId == ".." || txId != Path.GetFileName(txId))
                throw new ArgumentException("Missing --transaction <uuid>.");

            string cleanTarget = Path.GetFullPath(DiskPlanner.StripExtendedPrefix(targetDir)).TrimEnd('\\');
            string targetPrefix = cleanTarget + "\\";
            bool runningInsideTarget = !string.IsNullOrEmpty(selfExe) &&
                Path.GetFullPath(selfExe).StartsWith(targetPrefix, StringComparison.OrdinalIgnoreCase);

            // When invoked from <InstallDir>\VWA-Setup.exe (not yet the detached worker),
            // copy and SHA-256 verify self (or verified newer Setup payload) to %LOCALAPPDATA%\VWA\maintenance\<txId>\engine.exe.
            if (!isWorker && runningInsideTarget)
            {
                return SpawnDetachedUpdateWorker(selfExe, cleanTarget, txId, waitPid, noLaunch);
            }

            if (waitPid > 0) WaitForPid(waitPid, 20000);
            if (waitParentPid > 0) WaitForPid(waitParentPid, 20000);

            using (new TransactionJournal.InstallationLock(cleanTarget))
            {
                TransactionJournal.RecoverPendingTransactions(cleanTarget);
                return ExecuteUpdateWorker(cleanTarget, txId, noLaunch, isWorker ? selfExe : "");
            }
        }

        private static int SpawnDetachedUpdateWorker(
            string selfExe,
            string cleanTarget,
            string txId,
            int waitPid,
            bool noLaunch)
        {
            string txDir = Path.Combine(cleanTarget, InstallLayout.MaintenanceSubdir, "transactions", txId);
            string planPath = Path.Combine(txDir, "tx-plan.json");
            if (!File.Exists(MigrationEngine.LongPath(planPath)))
                throw new FileNotFoundException("Prepared update transaction plan not found: " + planPath, planPath);

            var plan = ReadJsonObject(planPath);
            VerifyTransactionSignature(plan, txDir);
            string sourceEngine = selfExe;
            string stagedSetup = ReleaseCatalog.GetString(plan, "staged_setup_exe");
            string stagedSetupSha = ReleaseCatalog.GetString(plan, "staged_setup_sha256").Trim().ToLowerInvariant();
            if (!string.IsNullOrWhiteSpace(stagedSetup) && File.Exists(MigrationEngine.LongPath(stagedSetup)))
            {
                if (string.IsNullOrEmpty(stagedSetupSha))
                    throw new InvalidDataException("staged_setup_exe requires staged_setup_sha256.");
                string actualSha = DownloadEngine.ComputeSha256(MigrationEngine.LongPath(stagedSetup), CancellationToken.None);
                if (!string.Equals(actualSha, stagedSetupSha, StringComparison.OrdinalIgnoreCase))
                    throw new InvalidDataException("Staged VWA-Setup.exe SHA-256 mismatch.");
                sourceEngine = stagedSetup;
            }

            string localApp = Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData);
            string maintDir = Path.Combine(localApp, "VWA", "maintenance", txId);
            Directory.CreateDirectory(maintDir);
            string engineCopy = Path.Combine(maintDir, "engine.exe");

            string srcSha = DownloadEngine.ComputeSha256(MigrationEngine.LongPath(sourceEngine), CancellationToken.None);
            MigrationEngine.RetryIo(delegate { File.Copy(MigrationEngine.LongPath(sourceEngine), engineCopy, true); });
            string copySha = DownloadEngine.ComputeSha256(engineCopy, CancellationToken.None);
            if (!string.Equals(srcSha, copySha, StringComparison.OrdinalIgnoreCase) || (sourceEngine != selfExe && copySha != stagedSetupSha))
                throw new InvalidDataException("Detached maintenance engine copy SHA-256 verification failed.");

            int selfPid = Process.GetCurrentProcess().Id;
            var args = new StringBuilder();
            args.Append("--apply-update --update-worker");
            args.Append(" --transaction ").Append(QuoteArg(txId));
            args.Append(" --target-dir ").Append(QuoteArg(cleanTarget));
            if (waitPid > 0) args.Append(" --wait-pid ").Append(waitPid.ToString(CultureInfo.InvariantCulture));
            args.Append(" --wait-parent-pid ").Append(selfPid.ToString(CultureInfo.InvariantCulture));
            if (noLaunch) args.Append(" --no-launch");

            SetupLog.Info("UPDATE", "Spawning detached update worker: " + engineCopy);
            var psi = new ProcessStartInfo(engineCopy, args.ToString())
            {
                WorkingDirectory = maintDir,
                UseShellExecute = false,
                CreateNoWindow = true
            };
            using (Process child = Process.Start(psi))
            {
                if (child == null)
                    throw new IOException("Failed to launch detached update worker.");
            }
            return 0;
        }

        private static int ExecuteUpdateWorker(string cleanTarget, string txId, bool noLaunch, string selfTempExe)
        {
            string txDir = Path.Combine(cleanTarget, InstallLayout.MaintenanceSubdir, "transactions", txId);
            string planPath = Path.Combine(txDir, "tx-plan.json");
            if (!File.Exists(MigrationEngine.LongPath(planPath)))
                throw new FileNotFoundException("Prepared update transaction plan not found: " + planPath, planPath);

            var plan = ReadJsonObject(planPath);
            string targetVersion = ReleaseCatalog.GetString(plan, "target_version").Trim();
            string updateKind = ReleaseCatalog.GetString(plan, "update_kind").Trim().ToLowerInvariant();
            string appDir = Path.Combine(cleanTarget, InstallLayout.AppSubdir);
            TransactionJournal tx = null;
            bool rolledBack = false;

            try
            {
                // Authenticate the catalog and bind all payloads before staging.
                VerifyTransactionSignature(plan, txDir);

                // 2. Prepare verified staged-app directory according to update_kind
                string stagedApp = PrepareStagedApp(plan, txDir, appDir, targetVersion, updateKind);

                // 3. Verify no live blocking processes hold handles inside <InstallDir>
                List<BlockingProcessInfo> blockers = RestartManager.InspectTargetDirectory(cleanTarget);
                if (blockers.Count > 0)
                {
                    RestartManager.RequestGracefulVwaExit(blockers, 6000);
                    blockers = RestartManager.InspectTargetDirectory(cleanTarget);
                    if (blockers.Count > 0)
                        throw new IOException("installation_busy: Target installation is busy: " + RestartManager.FormatSummary(blockers));
                }

                // 4. Atomic WAL swap of app/, VWA.exe, and optional self-updated VWA-Setup.exe
                tx = TransactionJournal.AttachExistingPlan(cleanTarget, txId, "apply_update");
                tx.SetPhase("applying", "Applying Protocol v2 update (" + (string.IsNullOrEmpty(updateKind) ? "staged" : updateKind) + ") to v" + targetVersion);

                tx.ExecuteAtomicReplace(stagedApp, appDir, true);

                string stagedLauncher = Path.Combine(txDir, InstallLayout.LauncherFile);
                if (updateKind == "staged" && File.Exists(MigrationEngine.LongPath(stagedLauncher)))
                {
                    tx.ExecuteAtomicReplace(stagedLauncher, Path.Combine(cleanTarget, InstallLayout.LauncherFile), false);
                }
                else
                {
                    string appLauncher = Path.Combine(appDir, InstallLayout.LauncherFile);
                    if (File.Exists(MigrationEngine.LongPath(appLauncher)))
                    {
                        string launcherCopy = Path.Combine(txDir, "VWA.exe.staged");
                        MigrationEngine.RetryIo(delegate { File.Copy(MigrationEngine.LongPath(appLauncher), MigrationEngine.LongPath(launcherCopy), true); });
                        tx.ExecuteAtomicReplace(launcherCopy, Path.Combine(cleanTarget, InstallLayout.LauncherFile), false);
                    }
                }

                string stagedSetup = ReleaseCatalog.GetString(plan, "staged_setup_exe");
                string stagedSetupSha = ReleaseCatalog.GetString(plan, "staged_setup_sha256").Trim().ToLowerInvariant();
                if (!string.IsNullOrWhiteSpace(stagedSetup) && File.Exists(MigrationEngine.LongPath(stagedSetup)))
                {
                    if (string.IsNullOrEmpty(stagedSetupSha))
                        throw new InvalidDataException("staged_setup_exe missing staged_setup_sha256.");
                    string actualSetupSha = DownloadEngine.ComputeSha256(MigrationEngine.LongPath(stagedSetup), CancellationToken.None);
                    if (!string.Equals(actualSetupSha, stagedSetupSha, StringComparison.OrdinalIgnoreCase))
                        throw new InvalidDataException("staged_setup_exe checksum mismatch.");
                    string setupCopy = Path.Combine(txDir, "VWA-Setup.exe.staged");
                    MigrationEngine.RetryIo(delegate { File.Copy(MigrationEngine.LongPath(stagedSetup), MigrationEngine.LongPath(setupCopy), true); });
                    if (!string.Equals(DownloadEngine.ComputeSha256(MigrationEngine.LongPath(setupCopy), CancellationToken.None), stagedSetupSha, StringComparison.OrdinalIgnoreCase))
                        throw new InvalidDataException("Setup copy checksum mismatch.");
                    tx.ExecuteAtomicReplace(setupCopy, Path.Combine(cleanTarget, InstallLayout.SetupFile), false);
                }

                // 5. Clear stale bytecode & QML caches under data/cache/
                ClearRuntimeCaches(cleanTarget);

                // 6. Final manifest verification on live app/ directory
                string finalManifestPath = Path.Combine(appDir, "app-manifest.json");
                if (File.Exists(MigrationEngine.LongPath(finalManifestPath)))
                {
                    string manifestJson = File.ReadAllText(MigrationEngine.LongPath(finalManifestPath), Encoding.UTF8);
                    AppManifest finalManifest = ManifestVerifier.ParseAndValidateAppManifest(manifestJson);
                    ManifestVerifier.VerifyAppDirectoryAgainstManifest(appDir, finalManifest);
                }

                // 7. Update layout.json & .vwa/install.json and commit WAL
                LayoutInspection insp = InstallLayout.Inspect(cleanTarget);
                string mode = insp.Kind == "split" ? insp.Mode : "user";
                InstallLayout.WriteLayoutAndInstallMetadata(cleanTarget, mode, targetVersion, insp.InstalledPacks, insp.InstallId);
                tx.CommitAndCleanupBackups();

            }
            catch (Exception ex)
            {
                if (tx != null)
                {
                    try
                    {
                        tx.AppendEvent("apply_failed", ex.Message, null);
                        tx.Rollback();
                        rolledBack = true;
                    }
                    catch (Exception rbEx)
                    {
                        SetupLog.Error("UPDATE", "Rollback error: " + rbEx.Message);
                    }
                }
                string code = ClassifyErrorCode(ex);
                try
                {
                    WriteLastResult(cleanTarget, new Dictionary<string, object>
                    {
                        { "state", "failed" },
                        { "protocol", 2 },
                        { "transaction_id", txId },
                        { "error_code", code },
                        { "reason", code },
                        { "rolled_back", rolledBack },
                        { "version", targetVersion },
                        { "error", ex.Message }
                    });
                }
                catch (Exception) { }
                throw;
            }
            try
            {
                // 8. Write structured last-result.json and clear matching pending.json
                WriteLastResult(cleanTarget, new Dictionary<string, object>
                {
                    { "state", "passed" },
                    { "protocol", 2 },
                    { "transaction_id", txId },
                    { "update_kind", string.IsNullOrEmpty(updateKind) ? "staged" : updateKind },
                    { "version", targetVersion },
                    { "health_verified", true }
                });
            }
            catch (Exception ex) { SetupLog.Warn("UPDATE", "Post-commit receipt: " + ex.Message); }
            ClearPendingReceipt(cleanTarget, txId);
            try
            {

                if (TransactionJournal.IsMaintenanceCopy(selfTempExe) && File.Exists(selfTempExe))
                    ScheduleSelfCleanup(selfTempExe);

                bool isTesting = string.Equals(Environment.GetEnvironmentVariable("VWA_TESTING"), "1", StringComparison.Ordinal);
                if (!noLaunch && !isTesting)
                    WindowsIntegration.LaunchVwa(cleanTarget);

            }
            catch (Exception ex) { SetupLog.Warn("UPDATE", "Post-commit launch: " + ex.Message); }
            return 0;
        }

        private static void VerifyTransactionSignature(Dictionary<string, object> plan, string txDir)
        {
            string assetsPath = ReleaseCatalog.GetString(plan, "release_assets_path");
            string sigPath = ReleaseCatalog.GetString(plan, "release_assets_sig_path");
            string kind = ReleaseCatalog.GetString(plan, "update_kind").Trim().ToLowerInvariant();
            bool legacyStage = kind == "staged" && ReleaseCatalog.GetLong(plan, "protocol") != 2
                && string.IsNullOrEmpty(ReleaseCatalog.GetString(plan, "staged_setup_exe"))
                && string.IsNullOrEmpty(ReleaseCatalog.GetString(plan, "target_app_manifest_path"));
            object reqObj;
            bool requireSig = plan.TryGetValue("require_signature", out reqObj) && reqObj is bool && (bool)reqObj;

            if (string.IsNullOrWhiteSpace(assetsPath))
            {
                string defaultAssets = Path.Combine(txDir, "release-assets.json");
                if (File.Exists(MigrationEngine.LongPath(defaultAssets))) assetsPath = defaultAssets;
            }
            if (string.IsNullOrWhiteSpace(sigPath))
            {
                string defaultSig = Path.Combine(txDir, "release-assets.json.sig");
                if (File.Exists(MigrationEngine.LongPath(defaultSig))) sigPath = defaultSig;
            }

            if (legacyStage && !requireSig && string.IsNullOrWhiteSpace(assetsPath) && string.IsNullOrWhiteSpace(sigPath))
                return;

            if (string.IsNullOrWhiteSpace(assetsPath) || !File.Exists(MigrationEngine.LongPath(assetsPath)))
                throw new InvalidDataException("signature_invalid: Missing release-assets.json for transaction verification.");
            if (string.IsNullOrWhiteSpace(sigPath) || !File.Exists(MigrationEngine.LongPath(sigPath)))
                throw new InvalidDataException("signature_invalid: Missing release-assets.json.sig for transaction verification.");

            byte[] payloadBytes = File.ReadAllBytes(MigrationEngine.LongPath(assetsPath));
            string sigJson = File.ReadAllText(MigrationEngine.LongPath(sigPath), Encoding.UTF8);

            Dictionary<string, SigningPublicKey> keys = null;
            bool isTesting = string.Equals(Environment.GetEnvironmentVariable("VWA_TESTING"), "1", StringComparison.Ordinal);
            string testKeysPath = isTesting ? Environment.GetEnvironmentVariable("VWA_TEST_SIGNING_KEYS") : null;
            if (!string.IsNullOrWhiteSpace(testKeysPath) && File.Exists(testKeysPath))
            {
                keys = ManifestVerifier.LoadPublicKeysFromJson(File.ReadAllText(testKeysPath, Encoding.UTF8));
            }
            ManifestVerifier.VerifyReleaseAssetsSignature(payloadBytes, sigJson, keys);
            var catalog = Json.Deserialize<Dictionary<string, object>>(Encoding.UTF8.GetString(payloadBytes).TrimStart('\uFEFF'));
            var v2 = Asset(catalog, "v2");
            if (ReleaseCatalog.GetLong(v2, "schema") != 2 || ReleaseCatalog.GetLong(v2, "layout_schema") != 2 ||
                ReleaseCatalog.GetString(catalog, "version") != ReleaseCatalog.GetString(plan, "target_version"))
                throw new InvalidDataException("signature_invalid: Catalog version mismatch.");

            string digest = ReleaseCatalog.GetString(plan, "archive_sha256");
            bool matches = false;
            if (kind == "delta")
            {
                object rows;
                if (v2.TryGetValue("deltas", out rows) && rows is System.Collections.IList)
                    foreach (object row in (System.Collections.IList)rows)
                        if (MatchesDigest(row as Dictionary<string, object>, digest)) matches = true;
            }
            else if (kind == "program" || kind == "core")
                matches = MatchesDigest(Asset(v2, kind == "program" ? "program_update" : "core_archive"), digest);
            if (!matches)
                throw new InvalidDataException("signature_invalid: Archive not in signed catalog.");

            if (!string.IsNullOrEmpty(ReleaseCatalog.GetString(plan, "staged_setup_exe")))
                VerifyBoundFile(plan, v2, "setup", "staged_setup_exe", "staged_setup_sha256");
            if (kind == "program" || !string.IsNullOrEmpty(ReleaseCatalog.GetString(plan, "target_app_manifest_path")))
                VerifyBoundFile(plan, v2, "app_manifest", "target_app_manifest_path", "target_app_manifest_sha256");
        }

        private static Dictionary<string, object> Asset(Dictionary<string, object> doc, string key)
        {
            object value;
            if (doc != null && doc.TryGetValue(key, out value) && value is Dictionary<string, object>)
                return (Dictionary<string, object>)value;
            throw new InvalidDataException("signature_invalid: Missing catalog asset " + key);
        }

        private static bool MatchesDigest(Dictionary<string, object> asset, string digest)
        {
            return asset != null && digest.Length == 64 &&
                string.Equals(ReleaseCatalog.GetString(asset, "sha256"), digest, StringComparison.OrdinalIgnoreCase);
        }

        private static void VerifyBoundFile(Dictionary<string, object> plan, Dictionary<string, object> v2,
            string key, string pathKey, string digestKey)
        {
            string path = MigrationEngine.LongPath(ReleaseCatalog.GetString(plan, pathKey));
            string digest = ReleaseCatalog.GetString(plan, digestKey);
            if (!MatchesDigest(Asset(v2, key), digest) || !File.Exists(path) ||
                !string.Equals(DownloadEngine.ComputeSha256(path, CancellationToken.None), digest, StringComparison.OrdinalIgnoreCase))
                throw new InvalidDataException("signature_invalid: File not in signed catalog: " + key);
        }

        private static string PrepareStagedApp(
            Dictionary<string, object> plan,
            string txDir,
            string currentAppDir,
            string targetVersion,
            string updateKind)
        {
            string archivePath = ReleaseCatalog.GetString(plan, "archive_path");
            string archiveSha = ReleaseCatalog.GetString(plan, "archive_sha256").Trim().ToLowerInvariant();
            string stagedApp = ReleaseCatalog.GetString(plan, "staged_app_dir");
            if (updateKind != "staged" || string.IsNullOrWhiteSpace(stagedApp))
                stagedApp = Path.Combine(txDir, "staged-app");

            if (string.IsNullOrEmpty(updateKind) || updateKind == "staged")
            {
                if (!Directory.Exists(MigrationEngine.LongPath(stagedApp)))
                    throw new DirectoryNotFoundException("Staged update payload missing: " + stagedApp);
                return stagedApp;
            }

            if (string.IsNullOrWhiteSpace(archivePath) || !File.Exists(MigrationEngine.LongPath(archivePath)))
                throw new FileNotFoundException("Update archive not found: " + archivePath, archivePath);
            if (string.IsNullOrEmpty(archiveSha))
                throw new InvalidDataException("package_integrity_failed: Missing archive_sha256 in tx-plan.json.");
            string actualArchiveSha = DownloadEngine.ComputeSha256(MigrationEngine.LongPath(archivePath), CancellationToken.None);
            if (!string.Equals(actualArchiveSha, archiveSha, StringComparison.OrdinalIgnoreCase))
                throw new InvalidDataException("package_integrity_failed: Update archive SHA-256 mismatch.");

            if (Directory.Exists(MigrationEngine.LongPath(stagedApp)))
                MigrationEngine.SafeDeleteTree(stagedApp);
            Directory.CreateDirectory(MigrationEngine.LongPath(stagedApp));

            if (updateKind == "delta")
            {
                ApplyDeltaArchiveToStaged(archivePath, currentAppDir, stagedApp, targetVersion);
                return stagedApp;
            }
            if (updateKind == "program")
            {
                CopyDirectoryRecursive(currentAppDir, stagedApp);
                DownloadEngine.ApplyOverlayUpdateVerified(archivePath, stagedApp, targetVersion, CancellationToken.None);
                string manifestPath = MigrationEngine.LongPath(Path.Combine(stagedApp, "app-manifest.json"));
                File.Copy(MigrationEngine.LongPath(ReleaseCatalog.GetString(plan, "target_app_manifest_path")), manifestPath, true);
                if (!string.Equals(DownloadEngine.ComputeSha256(manifestPath, CancellationToken.None),
                    ReleaseCatalog.GetString(plan, "target_app_manifest_sha256"), StringComparison.OrdinalIgnoreCase))
                    throw new InvalidDataException("Program manifest checksum mismatch.");
                var manifest = ManifestVerifier.ParseAndValidateAppManifest(File.ReadAllText(manifestPath, Encoding.UTF8));
                if (manifest.Version != targetVersion) throw new InvalidDataException("Program manifest version mismatch.");
                ManifestVerifier.VerifyAppDirectoryAgainstManifest(stagedApp, manifest);
                return stagedApp;
            }
            if (updateKind == "core")
            {
                DownloadEngine.ExtractZipVerified(archivePath, stagedApp, targetVersion, delegate { }, CancellationToken.None);
                return stagedApp;
            }

            throw new InvalidDataException("Unsupported update_kind: " + updateKind);
        }

        private static void ApplyDeltaArchiveToStaged(
            string deltaZipPath,
            string currentAppDir,
            string stagedApp,
            string targetVersion)
        {
            string currentManifestPath = Path.Combine(currentAppDir, "app-manifest.json");
            if (!File.Exists(MigrationEngine.LongPath(currentManifestPath)))
                throw new InvalidDataException("base_manifest_mismatch: Current app/app-manifest.json is missing.");
            string currentManifestSha = DownloadEngine.ComputeSha256(MigrationEngine.LongPath(currentManifestPath), CancellationToken.None);

            using (ZipArchive archive = ZipFile.OpenRead(MigrationEngine.LongPath(deltaZipPath)))
            {
                ZipArchiveEntry deltaEntry = archive.GetEntry("delta-manifest.json");
                ZipArchiveEntry appEntry = archive.GetEntry("app-manifest.json");
                if (deltaEntry == null || appEntry == null)
                    throw new InvalidDataException("package_integrity_failed: Delta archive missing delta-manifest.json or app-manifest.json.");

                string deltaJson = ReadZipEntryText(deltaEntry);
                byte[] targetManifestBytes = ReadZipEntryBytes(appEntry);
                string targetManifestJson = Encoding.UTF8.GetString(targetManifestBytes);

                DeltaManifest delta = ManifestVerifier.ParseAndValidateDeltaManifest(deltaJson);
                AppManifest targetManifest = ManifestVerifier.ParseAndValidateAppManifest(targetManifestJson);

                if (!string.Equals(delta.BaseManifestSha256, currentManifestSha, StringComparison.OrdinalIgnoreCase))
                    throw new InvalidDataException("base_manifest_mismatch: Installed app-manifest.json does not match delta base_manifest_sha256.");
                string targetManifestSha = ManifestVerifier.Sha256Hex(targetManifestBytes);
                if (!string.Equals(delta.TargetManifestSha256, targetManifestSha, StringComparison.OrdinalIgnoreCase))
                    throw new InvalidDataException("package_integrity_failed: Delta target_manifest_sha256 does not match app-manifest.json.");
                if (!string.IsNullOrEmpty(targetVersion) && !string.Equals(targetManifest.Version, targetVersion, StringComparison.OrdinalIgnoreCase))
                    throw new InvalidDataException("package_integrity_failed: Target manifest version mismatch.");

                // Clone current app/ into staged-app/
                CopyDirectoryRecursive(currentAppDir, stagedApp);
                string stagedFull = Path.GetFullPath(stagedApp).TrimEnd(Path.DirectorySeparatorChar) + Path.DirectorySeparatorChar;

                // Remove ONLY declared files whose hash matches base manifest (never delete unknown user files)
                foreach (ManifestFileRecord rem in delta.Removed)
                {
                    string relWin = rem.Path.Replace('/', Path.DirectorySeparatorChar);
                    string target = Path.GetFullPath(Path.Combine(stagedApp, relWin));
                    if (!target.StartsWith(stagedFull, StringComparison.OrdinalIgnoreCase))
                        throw new InvalidDataException("package_integrity_failed: Delta removal escapes app dir: " + rem.Path);
                    string lp = MigrationEngine.LongPath(target);
                    if (File.Exists(lp))
                    {
                        string existingSha = DownloadEngine.ComputeSha256(lp, CancellationToken.None);
                        if (!string.Equals(existingSha, rem.Sha256, StringComparison.OrdinalIgnoreCase))
                            throw new InvalidDataException("base_manifest_mismatch: Refusing to delete modified file: " + rem.Path);
                        File.Delete(lp);
                        PruneEmptyParents(Path.GetDirectoryName(target), stagedApp);
                    }
                }

                // Extract & verify added + changed files from files/<rel>
                var toApply = new List<ManifestFileRecord>(delta.Added.Count + delta.Changed.Count);
                toApply.AddRange(delta.Added);
                toApply.AddRange(delta.Changed);

                foreach (ManifestFileRecord rec in toApply)
                {
                    string entryName = "files/" + rec.Path;
                    ZipArchiveEntry ze = archive.GetEntry(entryName);
                    if (ze == null)
                        throw new InvalidDataException("package_integrity_failed: Delta missing payload entry: " + entryName);
                    string relWin = rec.Path.Replace('/', Path.DirectorySeparatorChar);
                    string dest = Path.GetFullPath(Path.Combine(stagedApp, relWin));
                    if (!dest.StartsWith(stagedFull, StringComparison.OrdinalIgnoreCase))
                        throw new InvalidDataException("package_integrity_failed: Delta file escapes app dir: " + rec.Path);
                    string parent = Path.GetDirectoryName(dest);
                    if (!string.IsNullOrEmpty(parent))
                        Directory.CreateDirectory(MigrationEngine.LongPath(parent));

                    string destLong = MigrationEngine.LongPath(dest);
                    using (Stream src = ze.Open())
                    using (var dst = new FileStream(destLong, FileMode.Create, FileAccess.Write, FileShare.None, 256 * 1024))
                        src.CopyTo(dst, 256 * 1024);

                    var fi = new FileInfo(destLong);
                    if (fi.Length != rec.Bytes)
                        throw new InvalidDataException("package_integrity_failed: Delta file size mismatch: " + rec.Path);
                    string actualSha = DownloadEngine.ComputeSha256(destLong, CancellationToken.None);
                    if (!string.Equals(actualSha, rec.Sha256, StringComparison.OrdinalIgnoreCase))
                        throw new InvalidDataException("package_integrity_failed: Delta file SHA-256 mismatch: " + rec.Path);
                }

                // Write verified target app-manifest.json
                File.WriteAllBytes(MigrationEngine.LongPath(Path.Combine(stagedApp, "app-manifest.json")), targetManifestBytes);

                // Full manifest verification over stagedApp before touching live app/
                ManifestVerifier.VerifyAppDirectoryAgainstManifest(stagedApp, targetManifest);
            }
        }

        private static void CopyDirectoryRecursive(string sourceDir, string destDir)
        {
            string srcLong = MigrationEngine.LongPath(sourceDir);
            string dstLong = MigrationEngine.LongPath(destDir);
            Directory.CreateDirectory(dstLong);
            foreach (string fileLong in Directory.GetFiles(srcLong))
            {
                string file = DiskPlanner.StripExtendedPrefix(fileLong);
                string dst = Path.Combine(destDir, Path.GetFileName(file));
                File.Copy(fileLong, MigrationEngine.LongPath(dst), true);
            }
            foreach (string subLong in Directory.GetDirectories(srcLong))
            {
                string sub = DiskPlanner.StripExtendedPrefix(subLong);
                if (MigrationEngine.IsReparsePoint(sub)) continue;
                CopyDirectoryRecursive(sub, Path.Combine(destDir, Path.GetFileName(sub)));
            }
        }

        private static void PruneEmptyParents(string dir, string stopAt)
        {
            string stopFull = Path.GetFullPath(stopAt).TrimEnd('\\');
            while (!string.IsNullOrEmpty(dir))
            {
                string cur = Path.GetFullPath(dir).TrimEnd('\\');
                if (string.Equals(cur, stopFull, StringComparison.OrdinalIgnoreCase)) break;
                string lp = MigrationEngine.LongPath(cur);
                if (!Directory.Exists(lp) || Directory.GetFileSystemEntries(lp).Length > 0) break;
                Directory.Delete(lp, false);
                dir = Path.GetDirectoryName(cur);
            }
        }

        private static void ClearRuntimeCaches(string installRoot)
        {
            string[] dirs =
            {
                Path.Combine(installRoot, InstallLayout.DataSubdir, "cache", "pycache"),
                Path.Combine(installRoot, InstallLayout.DataSubdir, "cache", "qmlcache")
            };
            foreach (string d in dirs)
            {
                if (Directory.Exists(MigrationEngine.LongPath(d)))
                    MigrationEngine.SafeDeleteTree(d);
            }
        }

        private static void WriteLastResult(string installRoot, Dictionary<string, object> payload)
        {
            string path = Path.Combine(installRoot, InstallLayout.DataSubdir, "cache", "updates", "last-result.json");
            InstallLayout.WriteAtomicJson(path, payload);
        }

        private static void ClearPendingReceipt(string installRoot, string txId)
        {
            try
            {
                string path = Path.Combine(installRoot, InstallLayout.DataSubdir, "cache", "updates", "pending.json");
                string lp = MigrationEngine.LongPath(path);
                if (!File.Exists(lp)) return;
                var doc = ReadJsonObject(path);
                string recTx = ReleaseCatalog.GetString(doc, "transaction_id");
                if (string.Equals(recTx, txId, StringComparison.Ordinal))
                    File.Delete(lp);
            }
            catch (Exception ex) { SetupLog.Warn("UPDATE", "Pending receipt cleanup: " + ex.Message); }
        }

        private static string ClassifyErrorCode(Exception ex)
        {
            string msg = ex != null ? (ex.Message ?? "") : "";
            if (ex is CryptographicException || msg.IndexOf("signature_invalid", StringComparison.OrdinalIgnoreCase) >= 0)
                return "signature_invalid";
            if (msg.IndexOf("base_manifest_mismatch", StringComparison.OrdinalIgnoreCase) >= 0)
                return "base_manifest_mismatch";
            if (msg.IndexOf("installation_busy", StringComparison.OrdinalIgnoreCase) >= 0)
                return "installation_busy";
            if (msg.IndexOf("package_integrity_failed", StringComparison.OrdinalIgnoreCase) >= 0
                || msg.IndexOf("mismatch", StringComparison.OrdinalIgnoreCase) >= 0)
                return "package_integrity_failed";
            return "apply_failed";
        }

        private static Dictionary<string, object> ReadJsonObject(string path)
        {
            string text = File.ReadAllText(MigrationEngine.LongPath(path), Encoding.UTF8).TrimStart('\uFEFF');
            var doc = Json.DeserializeObject(text) as Dictionary<string, object>;
            if (doc == null) throw new InvalidDataException("Invalid JSON object in " + path);
            return doc;
        }

        private static string ReadZipEntryText(ZipArchiveEntry entry)
        {
            using (var reader = new StreamReader(entry.Open(), Encoding.UTF8, true))
                return reader.ReadToEnd();
        }

        private static byte[] ReadZipEntryBytes(ZipArchiveEntry entry)
        {
            using (Stream s = entry.Open())
            using (var ms = new MemoryStream())
            {
                s.CopyTo(ms);
                return ms.ToArray();
            }
        }

        private static void WaitForPid(int pid, int timeoutMs)
        {
            try
            {
                using (Process proc = Process.GetProcessById(pid))
                {
                    if (!proc.HasExited) proc.WaitForExit(timeoutMs);
                }
            }
            catch (Exception) { }
        }

        private static void ScheduleSelfCleanup(string tempExe)
        {
            try
            {
                string dir = Path.GetDirectoryName(tempExe);
                var psi = new ProcessStartInfo("cmd.exe",
                    "/c ping 127.0.0.1 -n 3 >nul & del /f /q " + QuoteArg(tempExe) + " & rmdir /q " + QuoteArg(dir ?? ""))
                {
                    UseShellExecute = false,
                    CreateNoWindow = true,
                    WindowStyle = ProcessWindowStyle.Hidden
                };
                Process.Start(psi);
            }
            catch (Exception) { }
        }

        private static string QuoteArg(string value)
        {
            return "\"" + (value ?? "").Replace("\"", "\\\"") + "\"";
        }
    }
}
