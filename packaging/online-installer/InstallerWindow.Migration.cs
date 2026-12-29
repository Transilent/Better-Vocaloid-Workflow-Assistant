using System;
using System.Collections.Generic;
using System.Globalization;
using System.IO;
using System.Threading;
using System.Threading.Tasks;
using System.Windows;
using System.Windows.Controls;

namespace VwaOnlineInstaller
{
    internal sealed partial class InstallerWindow
    {
        private bool _migrating;
        private bool _migDone;
        private bool _migHadError;
        private double _migLastPct;
        private CancellationTokenSource _migCts;
        private ScanSummary _migScan = new ScanSummary();
        private int _migScanSeq;

        private StackPanel _migratePane;
        private Border _migPathsCard, _migItemsCard, _migProgressCard;
        private Border _migSrcPill, _migDstPill, _migFreePill, _migProgressTrack, _migProgressFill;
        private TextBlock _lblMigStepPaths, _lblMigOldDir, _lblMigNewDir;
        private TextBlock _lblMigSrcInfo, _lblMigDstInfo, _lblMigFreeSpace, _lblMigStepItems, _lblMigStepMode;
        private TextBlock _lblMigPct, _lblMigSpeed, _lblMigStatus;
        private TextBox _txtMigOldDir, _txtMigNewDir;
        private Button _btnMigBrowseOld, _btnMigBrowseNew, _btnMigSwap;
        private RadioButton _radMigCopy, _radMigMove;
        private CheckBox _chkMigCleanupOldApp;
        private bool _migModeUserChosen;
        private readonly Dictionary<string, CheckBox> _migChecks = new Dictionary<string, CheckBox>();
        private readonly Dictionary<string, TextBlock> _migMetas = new Dictionary<string, TextBlock>();

        private static readonly string[] MigCategoryKeys =
        {
            "config", "jobs", "presets", "accounts", "publish", "optional", "base_models", "qwen"
        };

        private StackPanel BuildMigrationPane(string initialSource, string initialTarget)
        {
            _migratePane = new StackPanel();

            // Card 1: Source & Target Paths
            _migPathsCard = new Border { CornerRadius = new CornerRadius(12), BorderThickness = new Thickness(1), Padding = new Thickness(16, 13, 16, 13), Margin = new Thickness(0, 0, 0, 12) };
            var pStack = new StackPanel();
            _migPathsCard.Child = pStack;

            var pHead = new DockPanel { Margin = new Thickness(0, 0, 0, 10) };
            _lblMigStepPaths = new TextBlock { FontSize = 13.5, FontWeight = FontWeights.SemiBold, VerticalAlignment = VerticalAlignment.Center };
            _btnMigSwap = MakePillButton(OnMigSwapDirs);
            _btnMigSwap.Padding = new Thickness(10, 4, 10, 4);
            DockPanel.SetDock(_btnMigSwap, Dock.Right);
            pHead.Children.Add(_btnMigSwap);
            pHead.Children.Add(_lblMigStepPaths);
            pStack.Children.Add(pHead);

            // Old dir
            var oldRowHead = new DockPanel { Margin = new Thickness(0, 0, 0, 4) };
            _lblMigOldDir = new TextBlock { FontSize = 12, VerticalAlignment = VerticalAlignment.Center };
            _migSrcPill = new Border { CornerRadius = new CornerRadius(7), Padding = new Thickness(8, 2, 8, 2), HorizontalAlignment = HorizontalAlignment.Right };
            _lblMigSrcInfo = new TextBlock { FontSize = 11.5 };
            _migSrcPill.Child = _lblMigSrcInfo;
            DockPanel.SetDock(_migSrcPill, Dock.Right);
            oldRowHead.Children.Add(_migSrcPill);
            oldRowHead.Children.Add(_lblMigOldDir);
            pStack.Children.Add(oldRowHead);

            _txtMigOldDir = new TextBox { Padding = new Thickness(10, 6, 10, 6), VerticalContentAlignment = VerticalAlignment.Center };
            _txtMigOldDir.TextChanged += delegate { TriggerMigScan(); };
            _btnMigBrowseOld = MakePillButton(OnMigBrowseOld);
            pStack.Children.Add(MakeMigPathPickerRow(_txtMigOldDir, _btnMigBrowseOld));

            // New dir
            var newRowHead = new DockPanel { Margin = new Thickness(0, 8, 0, 4) };
            _lblMigNewDir = new TextBlock { FontSize = 12, VerticalAlignment = VerticalAlignment.Center };
            var dstPills = new StackPanel { Orientation = Orientation.Horizontal, HorizontalAlignment = HorizontalAlignment.Right };
            _migFreePill = new Border { CornerRadius = new CornerRadius(7), Padding = new Thickness(8, 2, 8, 2), Margin = new Thickness(0, 0, 6, 0) };
            _lblMigFreeSpace = new TextBlock { FontSize = 11.5 };
            _migFreePill.Child = _lblMigFreeSpace;
            _migDstPill = new Border { CornerRadius = new CornerRadius(7), Padding = new Thickness(8, 2, 8, 2) };
            _lblMigDstInfo = new TextBlock { FontSize = 11.5 };
            _migDstPill.Child = _lblMigDstInfo;
            dstPills.Children.Add(_migFreePill);
            dstPills.Children.Add(_migDstPill);
            DockPanel.SetDock(dstPills, Dock.Right);
            newRowHead.Children.Add(dstPills);
            newRowHead.Children.Add(_lblMigNewDir);
            pStack.Children.Add(newRowHead);

            _txtMigNewDir = new TextBox { Padding = new Thickness(10, 6, 10, 6), VerticalContentAlignment = VerticalAlignment.Center };
            _txtMigNewDir.TextChanged += delegate { TriggerMigScan(); };
            _btnMigBrowseNew = MakePillButton(OnMigBrowseNew);
            pStack.Children.Add(MakeMigPathPickerRow(_txtMigNewDir, _btnMigBrowseNew));
            _migratePane.Children.Add(_migPathsCard);

            // Card 2: Migration Items + Mode
            _migItemsCard = new Border { CornerRadius = new CornerRadius(12), BorderThickness = new Thickness(1), Padding = new Thickness(16, 13, 16, 13), Margin = new Thickness(0, 0, 0, 12) };
            var iStack = new StackPanel();
            _migItemsCard.Child = iStack;

            _lblMigStepItems = new TextBlock { FontSize = 13.5, FontWeight = FontWeights.SemiBold, Margin = new Thickness(0, 0, 0, 8) };
            iStack.Children.Add(_lblMigStepItems);

            foreach (string key in MigCategoryKeys)
            {
                var row = new DockPanel { Margin = new Thickness(0, 3, 0, 3) };
                var meta = new TextBlock { FontSize = 11.5, VerticalAlignment = VerticalAlignment.Center, Margin = new Thickness(10, 0, 0, 0) };
                DockPanel.SetDock(meta, Dock.Right);
                var chk = new CheckBox { IsChecked = true, VerticalContentAlignment = VerticalAlignment.Center };
                row.Children.Add(meta);
                row.Children.Add(chk);
                iStack.Children.Add(row);
                _migChecks[key] = chk;
                _migMetas[key] = meta;
            }

            _lblMigStepMode = new TextBlock { FontSize = 13, FontWeight = FontWeights.SemiBold, Margin = new Thickness(0, 11, 0, 6) };
            iStack.Children.Add(_lblMigStepMode);
            _radMigMove = new RadioButton { GroupName = "MigTransferMode", IsChecked = true, Margin = new Thickness(0, 2, 0, 4) };
            _radMigCopy = new RadioButton { GroupName = "MigTransferMode", IsChecked = false, Margin = new Thickness(0, 2, 0, 4) };
            _chkMigCleanupOldApp = new CheckBox { IsChecked = false, Margin = new Thickness(22, 2, 0, 0), VerticalContentAlignment = VerticalAlignment.Center };
            _radMigMove.Click += delegate { _migModeUserChosen = true; _chkMigCleanupOldApp.IsEnabled = true; };
            _radMigCopy.Click += delegate { _migModeUserChosen = true; _chkMigCleanupOldApp.IsEnabled = false; _chkMigCleanupOldApp.IsChecked = false; };
            iStack.Children.Add(_radMigMove);
            iStack.Children.Add(_chkMigCleanupOldApp);
            iStack.Children.Add(_radMigCopy);
            _migratePane.Children.Add(_migItemsCard);

            // Card 3: Progress
            _migProgressCard = new Border { CornerRadius = new CornerRadius(12), BorderThickness = new Thickness(1), Padding = new Thickness(16, 13, 16, 13) };
            var prStack = new StackPanel();
            _migProgressCard.Child = prStack;

            _migProgressTrack = new Border { Height = 10, CornerRadius = new CornerRadius(5), ClipToBounds = true, Margin = new Thickness(0, 0, 0, 8) };
            _migProgressFill = new Border { Height = 10, CornerRadius = new CornerRadius(5), HorizontalAlignment = HorizontalAlignment.Left, Width = 0 };
            _migProgressTrack.Child = _migProgressFill;
            _migProgressTrack.SizeChanged += delegate { UpdateMigProgressBar(_migLastPct); };
            prStack.Children.Add(_migProgressTrack);

            var metaRow = new DockPanel { Margin = new Thickness(0, 0, 0, 4) };
            _lblMigSpeed = new TextBlock { FontSize = 12 };
            DockPanel.SetDock(_lblMigSpeed, Dock.Right);
            _lblMigPct = new TextBlock { FontSize = 12, Text = "0%" };
            metaRow.Children.Add(_lblMigSpeed);
            metaRow.Children.Add(_lblMigPct);
            prStack.Children.Add(metaRow);

            _lblMigStatus = new TextBlock { FontSize = 12.5, TextWrapping = TextWrapping.Wrap };
            prStack.Children.Add(_lblMigStatus);
            _migratePane.Children.Add(_migProgressCard);

            if (!string.IsNullOrEmpty(initialSource)) _txtMigOldDir.Text = initialSource;
            if (!string.IsNullOrEmpty(initialTarget))
            {
                _txtMigNewDir.Text = initialTarget;
            }
            else
            {
                string exeDir = AppDomain.CurrentDomain.BaseDirectory.TrimEnd('\\');
                var selfProbe = MigrationEngine.InspectInstall(exeDir);
                if (selfProbe.HasLauncher && !string.IsNullOrEmpty(selfProbe.Version))
                    _txtMigNewDir.Text = exeDir;
            }

            return _migratePane;
        }

        private Grid MakeMigPathPickerRow(TextBox box, Button btn)
        {
            var g = new Grid();
            g.ColumnDefinitions.Add(new ColumnDefinition { Width = new GridLength(1, GridUnitType.Star) });
            g.ColumnDefinitions.Add(new ColumnDefinition { Width = new GridLength(8) });
            g.ColumnDefinitions.Add(new ColumnDefinition { Width = GridLength.Auto });
            btn.Padding = new Thickness(14, 6, 14, 6);
            Grid.SetColumn(box, 0);
            Grid.SetColumn(btn, 2);
            g.Children.Add(box);
            g.Children.Add(btn);
            return g;
        }

        private void ApplyMigrationTheme()
        {
            _migPathsCard.Background = _pal.Surface; _migPathsCard.BorderBrush = _pal.Border;
            _migItemsCard.Background = _pal.Surface; _migItemsCard.BorderBrush = _pal.Border;
            _migProgressCard.Background = _pal.Surface; _migProgressCard.BorderBrush = _pal.Border;

            _lblMigStepPaths.Foreground = _pal.Text;
            _lblMigOldDir.Foreground = _pal.Muted;
            _lblMigNewDir.Foreground = _pal.Muted;
            _migSrcPill.Background = _pal.Raised; _lblMigSrcInfo.Foreground = _pal.Muted;
            _migDstPill.Background = _pal.Raised; _lblMigDstInfo.Foreground = _pal.Muted;
            _migFreePill.Background = _pal.Raised; _lblMigFreeSpace.Foreground = _pal.Muted;
            _lblMigStepItems.Foreground = _pal.Text;
            _lblMigStepMode.Foreground = _pal.Text;

            StyleTextBox(_txtMigOldDir);
            StyleTextBox(_txtMigNewDir);
            StylePillButton(_btnMigBrowseOld);
            StylePillButton(_btnMigBrowseNew);
            StylePillButton(_btnMigSwap);

            foreach (var kv in _migChecks)
            {
                kv.Value.Foreground = _pal.Text;
                StyleCheckBox(kv.Value);
            }
            foreach (var kv in _migMetas) kv.Value.Foreground = _pal.Muted;
            _radMigCopy.Foreground = _pal.Text;
            _radMigMove.Foreground = _pal.Text;
            _chkMigCleanupOldApp.Foreground = _pal.Muted;
            StyleCheckBox(_chkMigCleanupOldApp);

            _migProgressTrack.Background = _pal.InputBg;
            _migProgressFill.Background = _migHadError ? _pal.Error : (_migDone ? _pal.Success : _pal.Accent);
            _lblMigPct.Foreground = _pal.Muted;
            _lblMigSpeed.Foreground = _pal.Muted;
            _lblMigStatus.Foreground = _migHadError ? _pal.Error : (_migDone ? _pal.Success : _pal.Text);
        }

        private void ApplyMigrationLanguage()
        {
            _lblMigStepPaths.Text = I18n.T("mig_step_paths");
            _lblMigOldDir.Text = I18n.T("mig_old_dir");
            _lblMigNewDir.Text = I18n.T("mig_new_dir");
            _txtMigOldDir.ToolTip = I18n.T("mig_old_placeholder");
            _txtMigNewDir.ToolTip = I18n.T("mig_new_placeholder");
            _btnMigBrowseOld.Content = I18n.T("browse");
            _btnMigBrowseNew.Content = I18n.T("browse");
            _btnMigSwap.Content = I18n.T("mig_swap_dirs");
            _lblMigStepItems.Text = I18n.T("mig_step_items");
            foreach (string k in MigCategoryKeys) _migChecks[k].Content = I18n.T("mig_item_" + k);
            _lblMigStepMode.Text = I18n.T("mig_step_mode");
            _radMigCopy.Content = I18n.T("mig_mode_copy");
            _radMigMove.Content = I18n.T("mig_mode_move");
            _chkMigCleanupOldApp.Content = I18n.T("mig_cleanup_old_app");
            if (!_migrating && !_migDone && !_migHadError)
                _lblMigStatus.Text = I18n.T("mig_status_ready");
        }

        private void TriggerMigScan()
        {
            int seq = Interlocked.Increment(ref _migScanSeq);
            string s = (_txtMigOldDir.Text ?? "").Trim();
            string t = (_txtMigNewDir.Text ?? "").Trim();
            Task.Run(delegate
            {
                var summary = MigrationEngine.Scan(s, t);
                Dispatcher.BeginInvoke(new Action(delegate
                {
                    if (seq != _migScanSeq) return;
                    _migScan = summary;
                    RenderMigScanSummary();
                }));
            });
        }

        private void RenderMigScanSummary()
        {
            RenderMigProbePill(_txtMigOldDir.Text.Trim(), _migScan.SourceInfo, _migSrcPill, _lblMigSrcInfo);
            RenderMigProbePill(_txtMigNewDir.Text.Trim(), _migScan.TargetInfo, _migDstPill, _lblMigDstInfo);

            long free = _migScan.TargetInfo.Exists
                ? WindowsIntegration.GetAvailableFreeSpace(MigrationEngine.NormalizeInstallPath(_txtMigNewDir.Text))
                : -1;
            _lblMigFreeSpace.Text = free >= 0 ? I18n.F("mig_free_space", ReleaseCatalog.FormatBytes(free)) : "—";

            if (!_migModeUserChosen && _migScan.SourceInfo.Exists && _migScan.TargetInfo.Exists)
            {
                bool sameDrive = WindowsIntegration.IsSameDrive(_txtMigOldDir.Text.Trim(), _txtMigNewDir.Text.Trim());
                _radMigMove.IsChecked = sameDrive;
                _radMigCopy.IsChecked = !sameDrive;
                _chkMigCleanupOldApp.IsEnabled = sameDrive;
                if (!sameDrive) _chkMigCleanupOldApp.IsChecked = false;
            }

            foreach (string k in MigCategoryKeys)
            {
                CategoryStats st;
                if (!_migScan.Categories.TryGetValue(k, out st)) continue;
                if (st.AlreadyInTarget)
                {
                    _migMetas[k].Text = I18n.T("mig_meta_already_in_target");
                    _migMetas[k].Foreground = _pal.Success;
                    _migChecks[k].IsChecked = false;
                }
                else if (st.FileCount == 0)
                {
                    _migMetas[k].Text = I18n.T("mig_meta_none");
                    _migMetas[k].Foreground = _pal.Muted;
                }
                else if (k == "config")
                {
                    _migMetas[k].Text = I18n.T("mig_meta_config_ready");
                    _migMetas[k].Foreground = _pal.Accent;
                }
                else
                {
                    _migMetas[k].Text = I18n.F("mig_meta_count_size", st.FileCount, ReleaseCatalog.FormatBytes(st.TotalBytes));
                    _migMetas[k].Foreground = _pal.Accent;
                }
            }
        }

        private void RenderMigProbePill(string rawPath, InstallProbe p, Border pill, TextBlock lbl)
        {
            if (string.IsNullOrEmpty(rawPath))
            {
                lbl.Text = I18n.T("mig_dir_empty");
                lbl.Foreground = _pal.Muted;
                pill.Background = _pal.Raised;
            }
            else if (!p.Exists)
            {
                lbl.Text = I18n.T("mig_dir_not_found");
                lbl.Foreground = _pal.Error;
                pill.Background = _pal.Raised;
            }
            else if (!string.IsNullOrEmpty(p.Version))
            {
                lbl.Text = I18n.F("mig_dir_detected", p.Version, string.IsNullOrEmpty(p.Variant) ? "VWA" : p.Variant);
                lbl.Foreground = _pal.Success;
                pill.Background = _pal.AccentSoft;
            }
            else if (p.HasConfigOrJobs)
            {
                lbl.Text = I18n.T("mig_dir_legacy_data");
                lbl.Foreground = _pal.Accent;
                pill.Background = _pal.AccentSoft;
            }
            else
            {
                lbl.Text = I18n.T("mig_dir_no_vwa");
                lbl.Foreground = _pal.Error;
                pill.Background = _pal.Raised;
            }
        }

        private void OnMigBrowseOld()
        {
            string picked = WindowsIntegration.PickFolder(this, I18n.T("mig_old_dir"), _txtMigOldDir.Text.Trim());
            if (!string.IsNullOrEmpty(picked)) _txtMigOldDir.Text = picked;
        }

        private void OnMigBrowseNew()
        {
            string picked = WindowsIntegration.PickFolder(this, I18n.T("mig_new_dir"), _txtMigNewDir.Text.Trim());
            if (!string.IsNullOrEmpty(picked)) _txtMigNewDir.Text = picked;
        }

        private void OnMigSwapDirs()
        {
            string a = _txtMigOldDir.Text;
            _txtMigOldDir.Text = _txtMigNewDir.Text;
            _txtMigNewDir.Text = a;
        }

        private void SetMigrationInputsEnabled(bool enabled)
        {
            _txtMigOldDir.IsEnabled = enabled;
            _txtMigNewDir.IsEnabled = enabled;
            _btnMigBrowseOld.IsEnabled = enabled;
            _btnMigBrowseNew.IsEnabled = enabled;
            _btnMigSwap.IsEnabled = enabled;
            _radMigCopy.IsEnabled = enabled;
            _radMigMove.IsEnabled = enabled;
            _chkMigCleanupOldApp.IsEnabled = enabled && (_radMigMove.IsChecked == true);
            foreach (var kv in _migChecks) kv.Value.IsEnabled = enabled;
        }

        private void UpdateMigProgressBar(double pct)
        {
            _migLastPct = Math.Max(0, Math.Min(100, pct));
            double trackW = _migProgressTrack.ActualWidth;
            if (trackW > 0) _migProgressFill.Width = trackW * (_migLastPct / 100.0);
        }

        private void OnMigCancelClicked()
        {
            if (_migCts != null && !_migCts.IsCancellationRequested)
            {
                _btnCancel.IsEnabled = false;
                _btnCancel.Content = I18n.T("btn_cancelling");
                _migCts.Cancel();
            }
        }

        private async void OnMigPrimaryClicked()
        {
            if (_migDone)
            {
                WindowsIntegration.LaunchVwa(MigrationEngine.NormalizeInstallPath(_txtMigNewDir.Text));
                Close();
                return;
            }
            if (_migrating) return;

            var opts = new MigrationOptions
            {
                SourceDir = _txtMigOldDir.Text.Trim(),
                TargetDir = _txtMigNewDir.Text.Trim(),
                MoveMode = _radMigMove.IsChecked == true,
                CleanupOldApp = (_radMigMove.IsChecked == true) && (_chkMigCleanupOldApp.IsChecked == true),
                IncludeConfig = _migChecks["config"].IsChecked == true,
                IncludeJobs = _migChecks["jobs"].IsChecked == true,
                IncludePresets = _migChecks["presets"].IsChecked == true,
                IncludeAccounts = _migChecks["accounts"].IsChecked == true,
                IncludePublish = _migChecks["publish"].IsChecked == true,
                IncludeOptional = _migChecks["optional"].IsChecked == true,
                IncludeBaseModels = _migChecks["base_models"].IsChecked == true,
                IncludeQwen = _migChecks["qwen"].IsChecked == true
            };

            _migrating = true;
            _migDone = false;
            _migHadError = false;
            _migCts = new CancellationTokenSource();
            _migProgressFill.Background = _pal.Accent;
            _lblMigStatus.Foreground = _pal.Text;
            UpdateMigProgressBar(0);
            SetMigrationInputsEnabled(false);
            UpdateTabBarState();
            UpdatePrimaryButtonState();

            try
            {
                await MigrationEngine.ExecuteAsync(opts, delegate (MigrationProgress p)
                {
                    Dispatcher.BeginInvoke(new Action(delegate
                    {
                        UpdateMigProgressBar(p.Percent);
                        _lblMigPct.Text = string.Format(CultureInfo.InvariantCulture, "{0:0.0}% ({1}/{2})", p.Percent, p.DoneFiles, p.TotalFiles);
                        _lblMigSpeed.Text = p.SpeedBps > 1024 ? (ReleaseCatalog.FormatBytes((long)p.SpeedBps) + "/s") : "";
                        _lblMigStatus.Text = p.Message;
                    }));
                }, _migCts.Token);

                _migDone = true;
                _migrating = false;
                _migProgressFill.Background = _pal.Success;
                _lblMigStatus.Foreground = _pal.Success;
                UpdateMigProgressBar(100);
                SetMigrationInputsEnabled(true);
                UpdateTabBarState();
                UpdatePrimaryButtonState();
                TriggerMigScan();
            }
            catch (OperationCanceledException)
            {
                _migrating = false;
                _migHadError = false;
                _lblMigStatus.Foreground = _pal.Muted;
                _lblMigStatus.Text = I18n.T("mig_status_cancelled");
                SetMigrationInputsEnabled(true);
                UpdateTabBarState();
                UpdatePrimaryButtonState();
            }
            catch (Exception ex)
            {
                _migrating = false;
                _migHadError = true;
                _migProgressFill.Background = _pal.Error;
                _lblMigStatus.Foreground = _pal.Error;
                _lblMigStatus.Text = I18n.F("mig_status_error", ex.Message);
                SetMigrationInputsEnabled(true);
                UpdateTabBarState();
                UpdatePrimaryButtonState();
            }
            finally
            {
                if (_migCts != null) { _migCts.Dispose(); _migCts = null; }
            }
        }
    }
}
