using System;
using System.Collections;
using System.Collections.Generic;
using System.Globalization;
using System.IO;
using System.Text;
using System.Threading;
using System.Security.Cryptography;
using System.Web.Script.Serialization;

namespace VwaOnlineInstaller
{
    internal sealed class WalOperation
    {
        public string Id = "";
        public string Kind = "replace"; // replace, move, write
        public string SourcePath = "";
        public string TargetPath = "";
        public string BackupPath = "";
        public bool IsDirectory;
        public string State = "planned"; // planned, backed_up, published, completed, rolled_back
    }

    internal sealed class RecoverySummary
    {
        public int TransactionsScanned;
        public int TransactionsRecovered;
        public int OperationsRolledBack;
        public List<string> RecoveredIds = new List<string>();
        public List<string> Warnings = new List<string>();
    }

    internal sealed class TransactionJournal
    {
        private static readonly JavaScriptSerializer Json = new JavaScriptSerializer { MaxJsonLength = 8 * 1024 * 1024 };

        public readonly string TransactionId;
        public readonly string Kind;
        public readonly string InstallRoot;
        public readonly string TxDir;
        public readonly string PlanPath;
        public readonly string WalPath;
        public readonly string EventsPath;
        public readonly string BackupsDir;
        public string Phase = "planned";
        public readonly List<WalOperation> Operations = new List<WalOperation>();

        private TransactionJournal(string installRoot, string txId, string kind)
        {
            InstallRoot = Path.GetFullPath(DiskPlanner.StripExtendedPrefix(installRoot));
            TransactionId = string.IsNullOrWhiteSpace(txId) ? Guid.NewGuid().ToString("D") : txId;
            Kind = kind ?? "install";
            TxDir = Path.Combine(InstallRoot, InstallLayout.MaintenanceSubdir, "transactions", TransactionId);
            PlanPath = Path.Combine(TxDir, "tx-plan.json");
            WalPath = Path.Combine(TxDir, "tx-wal.json");
            EventsPath = Path.Combine(TxDir, "tx-events.jsonl");
            BackupsDir = Path.Combine(TxDir, "backups");
        }

        internal static bool IsMaintenanceCopy(string exe)
        {
            if (string.IsNullOrEmpty(exe) || Path.GetFileName(exe) != "engine.exe") return false;
            string root = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "VWA", "maintenance");
            return string.Equals(Path.GetDirectoryName(Path.GetDirectoryName(Path.GetFullPath(exe))), root, StringComparison.OrdinalIgnoreCase);
        }

        // Mutex ownership is thread-affine. Async installation uses a synchronous owner thread.
        internal sealed class InstallationLock : IDisposable
        {
            private readonly Mutex mutex;

            public InstallationLock(string root)
            {
                string path = Path.GetFullPath(DiskPlanner.StripExtendedPrefix(root)).TrimEnd('\\', '/').ToLowerInvariant();
                using (var hash = SHA256.Create())
                    mutex = new Mutex(false, @"Local\VWA-InstallLock-" + BitConverter.ToString(
                        hash.ComputeHash(Encoding.UTF8.GetBytes(path))).Replace("-", "").Substring(0, 32));
                try { if (mutex.WaitOne(0)) return; }
                catch (AbandonedMutexException) { return; }
                mutex.Dispose();
                throw new IOException("installation_busy: " + path);
            }

            public void Dispose()
            {
                mutex.ReleaseMutex();
                mutex.Dispose();
            }
        }

        public static TransactionJournal AttachExistingPlan(string installRoot, string txId, string kind)
        {
            var tx = new TransactionJournal(installRoot, txId, kind);
            if (File.Exists(MigrationEngine.LongPath(tx.WalPath)))
                throw new IOException("Transaction already journaled: " + txId);
            MigrationEngine.RetryIo(delegate
            {
                Directory.CreateDirectory(MigrationEngine.LongPath(tx.TxDir));
                Directory.CreateDirectory(MigrationEngine.LongPath(tx.BackupsDir));
            });
            tx.Phase = "planned";
            tx.FlushWal();
            tx.AppendEvent("attached", "Attached prepared transaction plan", null);
            return tx;
        }

        public static TransactionJournal Begin(
            string installRoot,
            string kind,
            string mode,
            string targetVersion,
            List<string> selectedPacks,
            string explicitTxId = "")
        {
            var tx = new TransactionJournal(installRoot, explicitTxId, kind);
            MigrationEngine.RetryIo(delegate
            {
                Directory.CreateDirectory(MigrationEngine.LongPath(tx.TxDir));
                Directory.CreateDirectory(MigrationEngine.LongPath(tx.BackupsDir));
            });
            string now = NowIso();
            var plan = new Dictionary<string, object>
            {
                { "schema", 2 },
                { "transaction_id", tx.TransactionId },
                { "kind", tx.Kind },
                { "install_root", tx.InstallRoot },
                { "mode", mode ?? "user" },
                { "target_version", targetVersion ?? "" },
                { "selected_packs", selectedPacks != null ? selectedPacks.ToArray() : new string[0] },
                { "pid", System.Diagnostics.Process.GetCurrentProcess().Id },
                { "created_at", now }
            };
            InstallLayout.WriteAtomicJson(tx.PlanPath, plan);
            tx.Phase = "planned";
            tx.FlushWal();
            tx.AppendEvent("planned", "Transaction initialized", null);
            SetupLog.Info("TX", "Started tx=" + tx.TransactionId + " kind=" + tx.Kind + " root=" + tx.InstallRoot);
            return tx;
        }

        public void SetPhase(string phase, string message)
        {
            Phase = phase;
            FlushWal();
            AppendEvent(phase, message, null);
        }

        public WalOperation RecordIntent(string kind, string sourcePath, string targetPath, string backupPath, bool isDirectory)
        {
            var op = new WalOperation
            {
                Id = "op-" + (Operations.Count + 1).ToString("D4", CultureInfo.InvariantCulture),
                Kind = kind ?? "replace",
                SourcePath = sourcePath ?? "",
                TargetPath = targetPath ?? "",
                BackupPath = backupPath ?? "",
                IsDirectory = isDirectory,
                State = "planned"
            };
            Operations.Add(op);
            FlushWal();
            AppendEvent("intent", op.Id + " " + op.Kind + " -> " + op.TargetPath, null);
            return op;
        }

        public void MarkOperationState(WalOperation op, string state)
        {
            if (op == null) return;
            op.State = state;
            FlushWal();
            AppendEvent("op_" + state, op.Id + " -> " + op.TargetPath, null);
        }

        public void ExecuteAtomicReplace(string stagedPath, string targetPath, bool isDirectory)
        {
            string relName = Path.GetFileName(targetPath.TrimEnd('\\')) + "-" + (Operations.Count + 1);
            string backupPath = Path.Combine(BackupsDir, relName);
            WalOperation op = RecordIntent("replace", stagedPath, targetPath, backupPath, isDirectory);

            string targetLong = MigrationEngine.LongPath(targetPath);
            string backupLong = MigrationEngine.LongPath(backupPath);
            string stagedLong = MigrationEngine.LongPath(stagedPath);

            bool targetExisted = isDirectory ? Directory.Exists(targetLong) : File.Exists(targetLong);
            if (targetExisted)
            {
                string bakParent = Path.GetDirectoryName(backupPath);
                if (!string.IsNullOrEmpty(bakParent))
                    MigrationEngine.RetryIo(delegate { Directory.CreateDirectory(MigrationEngine.LongPath(bakParent)); });
                MigrationEngine.RetryIo(delegate
                {
                    if (isDirectory) Directory.Move(targetLong, backupLong);
                    else File.Move(targetLong, backupLong);
                });
                MarkOperationState(op, "backed_up");
            }

            string targetParent = Path.GetDirectoryName(targetPath);
            if (!string.IsNullOrEmpty(targetParent))
                MigrationEngine.RetryIo(delegate { Directory.CreateDirectory(MigrationEngine.LongPath(targetParent)); });

            MigrationEngine.RetryIo(delegate
            {
                if (isDirectory) Directory.Move(stagedLong, targetLong);
                else File.Move(stagedLong, targetLong);
            });
            MarkOperationState(op, "published");
            MarkOperationState(op, "completed");
        }

        public void CommitAndCleanupBackups()
        {
            string previousPhase = Phase;
            Phase = "committed";
            try { FlushWal(); }
            catch { Phase = previousPhase; throw; }
            try { CleanupCommitted(); }
            catch (Exception ex) { SetupLog.Warn("TX", "Post-commit cleanup: " + ex.Message); }
        }

        private void CleanupCommitted()
        {
            AppendEvent("committed", "Transaction committed cleanly", null);
            SetupLog.Info("TX", "Committed tx=" + TransactionId);

            // Clean up transaction backups after commit so we never strand GBs of old program files.
            if (Directory.Exists(MigrationEngine.LongPath(BackupsDir)))
            {
                MigrationEngine.SafeDeleteTree(BackupsDir);
            }
            PruneOldCommittedTransactions(InstallRoot, TransactionId);
        }

        public int Rollback()
        {
            if (Phase == "committed")
            {
                SetupLog.Warn("TX", "Refusing rollback of committed transaction " + TransactionId);
                return 0;
            }
            Phase = "rolling_back";
            FlushWal();
            AppendEvent("rolling_back", "Starting LIFO rollback", null);
            int rolled = RollbackOperations(Operations, AppendEvent);
            Phase = "rolled_back";
            FlushWal();
            AppendEvent("rolled_back", "Rollback completed ops=" + rolled, null);
            SetupLog.Warn("TX", "Rolled back tx=" + TransactionId + " ops=" + rolled);
            return rolled;
        }

        private static int RollbackOperations(List<WalOperation> ops, Action<string, string, Dictionary<string, object>> emit)
        {
            int rolled = 0;
            for (int i = ops.Count - 1; i >= 0; i--)
            {
                WalOperation op = ops[i];
                if (op.State == "rolled_back") continue;
                try
                {
                    string targetLong = MigrationEngine.LongPath(op.TargetPath);
                    string backupLong = string.IsNullOrEmpty(op.BackupPath) ? "" : MigrationEngine.LongPath(op.BackupPath);
                    string sourceLong = string.IsNullOrEmpty(op.SourcePath) ? "" : MigrationEngine.LongPath(op.SourcePath);

                    if (op.Kind == "move")
                    {
                        bool dstExists = op.IsDirectory ? Directory.Exists(targetLong) : File.Exists(targetLong);
                        bool srcExists = !string.IsNullOrEmpty(sourceLong) && (op.IsDirectory ? Directory.Exists(sourceLong) : File.Exists(sourceLong));
                        if (dstExists && !srcExists && !string.IsNullOrEmpty(sourceLong))
                        {
                            string srcParent = Path.GetDirectoryName(op.SourcePath);
                            if (!string.IsNullOrEmpty(srcParent))
                                MigrationEngine.RetryIo(delegate { Directory.CreateDirectory(MigrationEngine.LongPath(srcParent)); });
                            MigrationEngine.RetryIo(delegate
                            {
                                if (op.IsDirectory) Directory.Move(targetLong, sourceLong);
                                else File.Move(targetLong, sourceLong);
                            });
                            op.State = "rolled_back";
                            rolled++;
                        }
                    }
                    else
                    {
                        bool hasBackup = !string.IsNullOrEmpty(backupLong) && (op.IsDirectory ? Directory.Exists(backupLong) : File.Exists(backupLong));
                        bool hasTarget = op.IsDirectory ? Directory.Exists(targetLong) : File.Exists(targetLong);

                        if (hasTarget && (op.State == "published" || op.State == "completed" || hasBackup))
                        {
                            if (op.IsDirectory) MigrationEngine.SafeDeleteTree(op.TargetPath);
                            else MigrationEngine.RetryIo(delegate { if (File.Exists(targetLong)) File.Delete(targetLong); });
                        }
                        if (hasBackup)
                        {
                            string tgtParent = Path.GetDirectoryName(op.TargetPath);
                            if (!string.IsNullOrEmpty(tgtParent))
                                MigrationEngine.RetryIo(delegate { Directory.CreateDirectory(MigrationEngine.LongPath(tgtParent)); });
                            MigrationEngine.RetryIo(delegate
                            {
                                if (op.IsDirectory) Directory.Move(backupLong, targetLong);
                                else File.Move(backupLong, targetLong);
                            });
                        }
                        op.State = "rolled_back";
                        rolled++;
                    }
                }
                catch (Exception ex)
                {
                    SetupLog.Error("TX", "Rollback failed for " + op.Id + ": " + ex.Message);
                    if (emit != null) emit("rollback_error", op.Id + ": " + ex.Message, null);
                }
            }
            return rolled;
        }

        private void FlushWal()
        {
            var opsArray = new List<Dictionary<string, object>>(Operations.Count);
            foreach (WalOperation op in Operations)
            {
                opsArray.Add(new Dictionary<string, object>
                {
                    { "id", op.Id },
                    { "kind", op.Kind },
                    { "src", op.SourcePath },
                    { "dst", op.TargetPath },
                    { "backup", op.BackupPath },
                    { "is_dir", op.IsDirectory },
                    { "state", op.State }
                });
            }
            var wal = new Dictionary<string, object>
            {
                { "schema", 2 },
                { "transaction_id", TransactionId },
                { "kind", Kind },
                { "phase", Phase },
                { "updated_at", NowIso() },
                { "operations", opsArray.ToArray() }
            };
            InstallLayout.WriteAtomicJson(WalPath, wal);
        }

        public void AppendEvent(string phase, string message, Dictionary<string, object> extra)
        {
            try
            {
                var ev = new Dictionary<string, object>
                {
                    { "ts", NowIso() },
                    { "tx_id", TransactionId },
                    { "phase", phase ?? "" },
                    { "message", message ?? "" }
                };
                if (extra != null)
                {
                    foreach (var kv in extra) ev[kv.Key] = kv.Value;
                }
                string line = Json.Serialize(ev) + "\n";
                MigrationEngine.RetryIo(delegate
                {
                    File.AppendAllText(MigrationEngine.LongPath(EventsPath), line, new UTF8Encoding(false));
                });
            }
            catch (Exception) { }
        }

        public static RecoverySummary RecoverPendingTransactions(string installRoot)
        {
            if (string.IsNullOrWhiteSpace(installRoot)) return new RecoverySummary();
            using (new InstallationLock(installRoot))
                return RecoverLocked(installRoot);
        }

        private static RecoverySummary RecoverLocked(string installRoot)
        {
            var summary = new RecoverySummary();
            if (string.IsNullOrWhiteSpace(installRoot)) return summary;
            string clean = Path.GetFullPath(DiskPlanner.StripExtendedPrefix(installRoot));
            string txRoot = Path.Combine(clean, InstallLayout.MaintenanceSubdir, "transactions");
            string txRootLong = MigrationEngine.LongPath(txRoot);
            if (!Directory.Exists(txRootLong)) return summary;

            string[] dirs;
            try { dirs = Directory.GetDirectories(txRootLong); }
            catch (Exception) { return summary; }

            foreach (string dirLong in dirs)
            {
                string dir = DiskPlanner.StripExtendedPrefix(dirLong);
                string walPath = Path.Combine(dir, "tx-wal.json");
                string walLong = MigrationEngine.LongPath(walPath);
                if (!File.Exists(walLong)) continue;
                summary.TransactionsScanned++;

                try
                {
                    var doc = Json.DeserializeObject(File.ReadAllText(walLong, Encoding.UTF8).TrimStart('\uFEFF')) as Dictionary<string, object>;
                    if (doc == null) continue;
                    string txId = ReleaseCatalog.GetString(doc, "transaction_id");
                    if (string.IsNullOrEmpty(txId)) txId = Path.GetFileName(dir);
                    string kind = ReleaseCatalog.GetString(doc, "kind");
                    string phase = ReleaseCatalog.GetString(doc, "phase");

                    if (phase == "committed" || phase == "rolled_back")
                    {
                        string staleBak = Path.Combine(dir, "backups");
                        if (phase == "committed" && Directory.Exists(MigrationEngine.LongPath(staleBak)))
                            MigrationEngine.SafeDeleteTree(staleBak);
                        continue;
                    }

                    // Incomplete transaction found -> roll back atomically!
                    SetupLog.Warn("TX", "Recovering incomplete transaction tx=" + txId + " phase=" + phase);
                    var tx = new TransactionJournal(clean, txId, kind);
                    object rawOps;
                    if (doc.TryGetValue("operations", out rawOps) && rawOps is IEnumerable && !(rawOps is string))
                    {
                        foreach (object item in (IEnumerable)rawOps)
                        {
                            var m = item as Dictionary<string, object>;
                            if (m == null) continue;
                            object isDirObj;
                            bool isDir = m.TryGetValue("is_dir", out isDirObj) && isDirObj is bool && (bool)isDirObj;
                            tx.Operations.Add(new WalOperation
                            {
                                Id = ReleaseCatalog.GetString(m, "id"),
                                Kind = ReleaseCatalog.GetString(m, "kind"),
                                SourcePath = ReleaseCatalog.GetString(m, "src"),
                                TargetPath = ReleaseCatalog.GetString(m, "dst"),
                                BackupPath = ReleaseCatalog.GetString(m, "backup"),
                                IsDirectory = isDir,
                                State = ReleaseCatalog.GetString(m, "state")
                            });
                        }
                    }

                    int rolled = tx.Rollback();
                    summary.TransactionsRecovered++;
                    summary.OperationsRolledBack += rolled;
                    summary.RecoveredIds.Add(txId);
                }
                catch (Exception ex)
                {
                    string warn = "Failed recovering " + dir + ": " + ex.Message;
                    summary.Warnings.Add(warn);
                    SetupLog.Error("TX", warn);
                }
            }

            return summary;
        }

        public static int ExecutePreparedUpdateTransaction(string installRoot, string txId)
        {
            return UpdateEngine.RunApplyUpdate(installRoot, txId, 0, 0, true, true);
        }

        private static void PruneOldCommittedTransactions(string installRoot, string keepTxId)
        {
            try
            {
                string txRoot = Path.Combine(installRoot, InstallLayout.MaintenanceSubdir, "transactions");
                string[] dirs = Directory.GetDirectories(MigrationEngine.LongPath(txRoot));
                if (dirs.Length <= 8) return;
                Array.Sort(dirs, delegate (string a, string b)
                {
                    return DateTime.Compare(Directory.GetLastWriteTimeUtc(b), Directory.GetLastWriteTimeUtc(a));
                });
                for (int i = 8; i < dirs.Length; i++)
                {
                    string d = DiskPlanner.StripExtendedPrefix(dirs[i]);
                    if (string.Equals(Path.GetFileName(d), keepTxId, StringComparison.OrdinalIgnoreCase)) continue;
                    string walPath = Path.Combine(d, "tx-wal.json");
                    if (!File.Exists(MigrationEngine.LongPath(walPath))) continue;
                    string txt = File.ReadAllText(MigrationEngine.LongPath(walPath), Encoding.UTF8);
                    if (txt.Contains("\"committed\"") || txt.Contains("\"rolled_back\""))
                        MigrationEngine.SafeDeleteTree(d);
                }
            }
            catch (Exception) { }
        }

        private static string NowIso()
        {
            return DateTime.UtcNow.ToString("yyyy-MM-ddTHH:mm:ss.fffZ", CultureInfo.InvariantCulture);
        }
    }
}
