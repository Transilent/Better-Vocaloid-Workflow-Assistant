using System;
using VwaMigration;
using System.Collections.Generic;
using System.Globalization;
using System.IO;
using System.Net.Http;
using System.Threading;
using System.Threading.Tasks;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Input;
using System.Windows.Media;
using System.Windows.Shapes;

namespace VwaOnlineInstaller
{
    internal sealed class ThemePalette
    {
        public bool Dark;
        public Brush Base, Surface, Raised, InputBg, Border, Text, Muted, Accent, AccentInk, AccentSoft, Success, Error;

        public static ThemePalette Create(bool dark)
        {
            return dark
                ? new ThemePalette
                {
                    Dark = true,
                    Base = BrushFrom("#0E1015"),
                    Surface = BrushFrom("#171A23"),
                    Raised = BrushFrom("#202432"),
                    InputBg = BrushFrom("#12151D"),
                    Border = BrushFrom("#2B3040"),
                    Text = BrushFrom("#F3F4F9"),
                    Muted = BrushFrom("#9499B0"),
                    Accent = BrushFrom("#74D8FF"),
                    AccentInk = BrushFrom("#081420"),
                    AccentSoft = BrushFrom("#1C2638"),
                    Success = BrushFrom("#43C58E"),
                    Error = BrushFrom("#F87171")
                }
                : new ThemePalette
                {
                    Dark = false,
                    Base = BrushFrom("#F5F6FA"),
                    Surface = BrushFrom("#FFFFFF"),
                    Raised = BrushFrom("#EEF0F6"),
                    InputBg = BrushFrom("#FFFFFF"),
                    Border = BrushFrom("#D9DDE8"),
                    Text = BrushFrom("#16181F"),
                    Muted = BrushFrom("#64697A"),
                    Accent = BrushFrom("#0369A1"),
                    AccentInk = BrushFrom("#FFFFFF"),
                    AccentSoft = BrushFrom("#E0F2FE"),
                    Success = BrushFrom("#15803D"),
                    Error = BrushFrom("#DC2626")
                };
        }

        private static SolidColorBrush BrushFrom(string hex)
        {
            var b = (SolidColorBrush)(new BrushConverter().ConvertFromString(hex));
            b.Freeze();
            return b;
        }
    }

    internal sealed partial class InstallerWindow : Window
    {
        private readonly string _pinnedVersion;
        private readonly string _manifestBase;
        private bool _dark = true;
        private ThemePalette _pal = ThemePalette.Create(true);
        private int _activeTab; // 0 = Online Install / Repair Update, 1 = Offline Data & Model Migration
        private bool _releaseFetchStarted;
        private string _selectedVariant = "core";
        private ReleaseInfo _release;
        private bool _installing;
        private bool _installed;
        private string _lastProgressMessage = "";
        private bool _hadError;
        private CancellationTokenSource _cts;

        // UI controls kept as fields for instant i18n & theme updates
        private Border _rootBorder, _headerBar, _tabBar, _footerBar, _fullCard, _jpnCard, _coreCard, _configCard, _progressCard;
        private Grid _cardsGrid;
        private StackPanel _installPane;
        private Border _releasePill, _fullBadgeBox, _jpnBadgeBox, _fullSizeBox, _jpnSizeBox, _coreBadgeBox, _coreSizeBox, _freeSpacePill, _upgradeBanner;
        private Ellipse _fullDotOuter, _fullDotInner, _jpnDotOuter, _jpnDotInner, _coreDotOuter, _coreDotInner;
        private TextBlock _lblAppName, _lblSubtitle, _lblReleasePill, _lblChoose;
        private TextBlock _lblFullTitle, _lblFullBadge, _lblFullDesc, _lblFullSize;
        private TextBlock _lblJpnTitle, _lblJpnBadge, _lblJpnDesc, _lblJpnSize;
        private TextBlock _lblCoreTitle, _lblCoreBadge, _lblCoreDesc, _lblCoreSize;
        private TextBlock _lblInstallDir, _lblFreeSpace, _lblUpgrade, _lblRoute, _lblProxy;
        private TextBlock _lblPct, _lblSpeed, _lblRoutePill, _lblStatus, _lblFooterInfo;
        private TextBox _txtTargetDir, _txtProxyUrl;
        private ComboBox _cmbRoute, _cmbProxy;
        private CheckBox _chkStartMenu, _chkDesktop, _chkLaunch;
        private Button _btnTabInstall, _btnTabMigrate;
        private Button _btnRefresh, _btnMigRescan, _btnTheme, _btnLang, _btnBrowse, _btnCancel, _btnOpenDir, _btnPrimary, _btnReleases;
        private Border _progressTrack, _progressFill;
        private Border[] _stagePills = new Border[4];
        private TextBlock[] _stageLabels = new TextBlock[4];
        private int _currentStage;

        private static readonly string[] RouteKeys = { "auto", "mirror", "direct", "gitproxy", "gh-proxy", "modelscope" };
        private static readonly string[] RouteI18n = { "route_auto", "route_mirror", "route_direct", "route_gitproxy", "route_ghproxy", "route_modelscope" };
        private static readonly string[] ProxyKeys = { "system", "direct", "custom" };
        private static readonly string[] ProxyI18n = { "proxy_system", "proxy_direct", "proxy_custom" };

        public InstallerWindow(
            string pinnedVersion, string manifestBase,
            string initialTab = "install", string migSource = "", string migTarget = "", string initialInstallDir = "")
        {
            _pinnedVersion = pinnedVersion ?? "";
            _manifestBase = manifestBase ?? "";
            _activeTab = string.Equals(initialTab, "migrate", StringComparison.OrdinalIgnoreCase) ? 1 : 0;
            Width = 720;
            Height = 560;
            MinWidth = 660;
            MinHeight = 520;
            WindowStartupLocation = WindowStartupLocation.CenterScreen;
            FontFamily = new FontFamily("Microsoft YaHei UI, Segoe UI, Yu Gothic UI");
            FontSize = 12.5;
            TryApplyEmbeddedIcon();

            BuildUi(migSource, migTarget);
            if (!string.IsNullOrEmpty(initialInstallDir) && _txtTargetDir != null)
                _txtTargetDir.Text = initialInstallDir;
            ApplyTheme();
            ApplyLanguage();
            UpdateVariantCards();
            RefreshDirMeta();
            SwitchTab(_activeTab);

            SourceInitialized += delegate { WindowsIntegration.ApplyTitlebarTheme(this, _dark); };
            Loaded += delegate
            {
                if (_activeTab == 0)
                {
                    _releaseFetchStarted = true;
                    var _ = RefreshReleaseAsync();
                }
                else
                {
                    TriggerMigScan();
                }
            };
            Closing += delegate (object s, System.ComponentModel.CancelEventArgs e)
            {
                if (_installing && _cts != null) _cts.Cancel();
                if (_migrating && _migCts != null) _migCts.Cancel();
            };
        }

        private void BuildUi(string migSource, string migTarget)
        {
            _rootBorder = new Border();
            var mainGrid = new Grid();
            mainGrid.RowDefinitions.Add(new RowDefinition { Height = GridLength.Auto }); // Header
            mainGrid.RowDefinitions.Add(new RowDefinition { Height = GridLength.Auto }); // Mode Tab Bar
            mainGrid.RowDefinitions.Add(new RowDefinition { Height = new GridLength(1, GridUnitType.Star) }); // Body
            mainGrid.RowDefinitions.Add(new RowDefinition { Height = GridLength.Auto }); // Footer
            _rootBorder.Child = mainGrid;

            // --- Header with Prism Frost specular rim ---
            _headerBar = new Border { Padding = new Thickness(18, 12, 18, 12), BorderThickness = new Thickness(0, 2, 0, 1) };
            var hdrGrid = new Grid();
            hdrGrid.ColumnDefinitions.Add(new ColumnDefinition { Width = GridLength.Auto });
            hdrGrid.ColumnDefinitions.Add(new ColumnDefinition { Width = new GridLength(1, GridUnitType.Star) });
            hdrGrid.ColumnDefinitions.Add(new ColumnDefinition { Width = GridLength.Auto });

            var logoBadge = new Border
            {
                Width = 36, Height = 36, CornerRadius = new CornerRadius(9), Margin = new Thickness(0, 0, 12, 0),
                ClipToBounds = true,
                Background = new LinearGradientBrush(
                    (Color)ColorConverter.ConvertFromString("#D2A2FF"),
                    (Color)ColorConverter.ConvertFromString("#74D8FF"),
                    new Point(0, 0), new Point(1, 1))
            };
            var appIconImg = LoadEmbeddedAppIconImage();
            if (appIconImg != null)
            {
                logoBadge.Child = new Image { Source = appIconImg, Width = 36, Height = 36, Stretch = Stretch.UniformToFill };
            }
            else
            {
                logoBadge.Child = new TextBlock
                {
                    Text = "V", FontSize = 19, FontWeight = FontWeights.Bold, Foreground = Brushes.White,
                    HorizontalAlignment = HorizontalAlignment.Center, VerticalAlignment = VerticalAlignment.Center
                };
            }
            hdrGrid.Children.Add(logoBadge);

            var titleStack = new StackPanel { VerticalAlignment = VerticalAlignment.Center, Margin = new Thickness(0, 0, 10, 0) };
            var titleTop = new DockPanel { VerticalAlignment = VerticalAlignment.Center, LastChildFill = false };
            _lblAppName = new TextBlock { FontSize = 15.5, FontWeight = FontWeights.SemiBold, VerticalAlignment = VerticalAlignment.Center, TextTrimming = TextTrimming.CharacterEllipsis };
            _releasePill = new Border { CornerRadius = new CornerRadius(9), Padding = new Thickness(8, 2, 8, 2), Margin = new Thickness(8, 0, 0, 0), VerticalAlignment = VerticalAlignment.Center, MaxWidth = 155 };
            _lblReleasePill = new TextBlock { FontSize = 11, FontWeight = FontWeights.SemiBold, TextTrimming = TextTrimming.CharacterEllipsis };
            _releasePill.Child = _lblReleasePill;
            titleTop.Children.Add(_lblAppName);
            titleTop.Children.Add(_releasePill);
            _lblSubtitle = new TextBlock { FontSize = 11.5, Margin = new Thickness(0, 2, 0, 0), TextTrimming = TextTrimming.CharacterEllipsis };
            titleStack.Children.Add(titleTop);
            titleStack.Children.Add(_lblSubtitle);
            Grid.SetColumn(titleStack, 1);
            hdrGrid.Children.Add(titleStack);

            var hdrActions = new StackPanel { Orientation = Orientation.Horizontal, VerticalAlignment = VerticalAlignment.Center };
            _btnRefresh = MakePillButton(delegate { var _ = RefreshReleaseAsync(); });
            _btnMigRescan = MakePillButton(TriggerMigScan);
            _btnTheme = MakePillButton(delegate { _dark = !_dark; ApplyTheme(); WindowsIntegration.ApplyTitlebarTheme(this, _dark); });
            _btnLang = MakePillButton(CycleLanguage);
            _btnRefresh.Margin = new Thickness(0, 0, 6, 0);
            _btnMigRescan.Margin = new Thickness(0, 0, 6, 0);
            _btnTheme.Margin = new Thickness(0, 0, 6, 0);
            hdrActions.Children.Add(_btnRefresh);
            hdrActions.Children.Add(_btnMigRescan);
            hdrActions.Children.Add(_btnTheme);
            hdrActions.Children.Add(_btnLang);
            Grid.SetColumn(hdrActions, 2);
            hdrGrid.Children.Add(hdrActions);

            _headerBar.Child = hdrGrid;
            mainGrid.Children.Add(_headerBar);

            // --- Mode Tab Bar (Online Install / Repair Update vs Local Data & Model Migration) ---
            _tabBar = new Border { Padding = new Thickness(18, 6, 18, 6), BorderThickness = new Thickness(0, 0, 0, 1) };
            var tabGrid = new Grid();
            tabGrid.ColumnDefinitions.Add(new ColumnDefinition { Width = new GridLength(1, GridUnitType.Star) });
            tabGrid.ColumnDefinitions.Add(new ColumnDefinition { Width = new GridLength(10) });
            tabGrid.ColumnDefinitions.Add(new ColumnDefinition { Width = new GridLength(1, GridUnitType.Star) });
            _btnTabInstall = MakePillButton(delegate { SwitchTab(0); });
            _btnTabMigrate = MakePillButton(delegate { SwitchTab(1); });
            _btnTabInstall.Padding = new Thickness(14, 7, 14, 7);
            _btnTabMigrate.Padding = new Thickness(14, 7, 14, 7);
            _btnTabInstall.FontWeight = FontWeights.SemiBold;
            _btnTabMigrate.FontWeight = FontWeights.SemiBold;
            Grid.SetColumn(_btnTabInstall, 0);
            Grid.SetColumn(_btnTabMigrate, 2);
            tabGrid.Children.Add(_btnTabInstall);
            tabGrid.Children.Add(_btnTabMigrate);
            _tabBar.Child = tabGrid;
            Grid.SetRow(_tabBar, 1);
            mainGrid.Children.Add(_tabBar);

            // --- Scrollable Body ---
            var scroll = new ScrollViewer { VerticalScrollBarVisibility = ScrollBarVisibility.Auto, Padding = new Thickness(18, 10, 18, 10) };
            _mainScroll = scroll;
            var bodyHost = new Grid();
            _installPane = new StackPanel();
            var body = _installPane;
            bodyHost.Children.Add(_installPane);
            bodyHost.Children.Add(BuildMigrationPane(migSource, migTarget));
            scroll.Content = bodyHost;
            Grid.SetRow(scroll, 2);
            mainGrid.Children.Add(scroll);

            // Section 1: Edition cards
            _lblChoose = new TextBlock { FontSize = 13, FontWeight = FontWeights.SemiBold, Margin = new Thickness(0, 0, 0, 8) };
            body.Children.Add(_lblChoose);

            _cardsGrid = new Grid { Margin = new Thickness(0, 0, 0, 14) };
            _coreCard = BuildEditionCard("core", out _coreDotOuter, out _coreDotInner, out _lblCoreTitle, out _coreBadgeBox, out _lblCoreBadge, out _lblCoreDesc, out _coreSizeBox, out _lblCoreSize);
            _jpnCard = BuildEditionCard("jpn", out _jpnDotOuter, out _jpnDotInner, out _lblJpnTitle, out _jpnBadgeBox, out _lblJpnBadge, out _lblJpnDesc, out _jpnSizeBox, out _lblJpnSize);
            _fullCard = BuildEditionCard("full", out _fullDotOuter, out _fullDotInner, out _lblFullTitle, out _fullBadgeBox, out _lblFullBadge, out _lblFullDesc, out _fullSizeBox, out _lblFullSize);
            body.Children.Add(_cardsGrid);

            // Section 2: Install Dir & Network Config Card
            _configCard = new Border { CornerRadius = new CornerRadius(12), BorderThickness = new Thickness(1), Padding = new Thickness(16, 14, 16, 14), Margin = new Thickness(0, 0, 0, 14) };
            var cfgStack = new StackPanel();
            _configCard.Child = cfgStack;

            // Dir Row
            var dirHeader = new DockPanel { Margin = new Thickness(0, 0, 0, 6) };
            _lblInstallDir = new TextBlock { FontWeight = FontWeights.SemiBold, VerticalAlignment = VerticalAlignment.Center };
            _freeSpacePill = new Border { CornerRadius = new CornerRadius(8), Padding = new Thickness(8, 2, 8, 2), HorizontalAlignment = HorizontalAlignment.Right };
            _lblFreeSpace = new TextBlock { FontSize = 11.5 };
            _freeSpacePill.Child = _lblFreeSpace;
            DockPanel.SetDock(_freeSpacePill, Dock.Right);
            dirHeader.Children.Add(_freeSpacePill);
            dirHeader.Children.Add(_lblInstallDir);
            cfgStack.Children.Add(dirHeader);

            var dirRow = new Grid { Margin = new Thickness(0, 0, 0, 8) };
            dirRow.ColumnDefinitions.Add(new ColumnDefinition { Width = new GridLength(1, GridUnitType.Star) });
            dirRow.ColumnDefinitions.Add(new ColumnDefinition { Width = new GridLength(8) });
            dirRow.ColumnDefinitions.Add(new ColumnDefinition { Width = GridLength.Auto });
            _txtTargetDir = new TextBox { Text = WindowsIntegration.DefaultInstallDir(), Padding = new Thickness(10, 7, 10, 7), VerticalContentAlignment = VerticalAlignment.Center };
            _txtTargetDir.TextChanged += delegate { RefreshDirMeta(); };
            _btnBrowse = MakePillButton(OnBrowseFolder);
            _btnBrowse.Padding = new Thickness(14, 7, 14, 7);
            Grid.SetColumn(_txtTargetDir, 0);
            Grid.SetColumn(_btnBrowse, 2);
            dirRow.Children.Add(_txtTargetDir);
            dirRow.Children.Add(_btnBrowse);
            cfgStack.Children.Add(dirRow);

            _upgradeBanner = new Border { CornerRadius = new CornerRadius(8), Padding = new Thickness(10, 6, 10, 6), Margin = new Thickness(0, 0, 0, 10), Visibility = Visibility.Collapsed };
            _lblUpgrade = new TextBlock { FontSize = 12, TextWrapping = TextWrapping.Wrap };
            _upgradeBanner.Child = _lblUpgrade;
            cfgStack.Children.Add(_upgradeBanner);

            // Network Row (2 cols)
            var netGrid = new Grid { Margin = new Thickness(0, 2, 0, 10) };
            netGrid.ColumnDefinitions.Add(new ColumnDefinition { Width = new GridLength(1, GridUnitType.Star) });
            netGrid.ColumnDefinitions.Add(new ColumnDefinition { Width = new GridLength(12) });
            netGrid.ColumnDefinitions.Add(new ColumnDefinition { Width = new GridLength(1, GridUnitType.Star) });

            var routeCol = new StackPanel();
            _lblRoute = new TextBlock { FontSize = 12, Margin = new Thickness(0, 0, 0, 4) };
            _cmbRoute = new ComboBox { Height = 32 };
            for (int i = 0; i < RouteKeys.Length; i++) _cmbRoute.Items.Add(RouteKeys[i]);
            _cmbRoute.SelectedIndex = 0;
            routeCol.Children.Add(_lblRoute);
            routeCol.Children.Add(_cmbRoute);
            Grid.SetColumn(routeCol, 0);
            netGrid.Children.Add(routeCol);

            var proxyCol = new StackPanel();
            _lblProxy = new TextBlock { FontSize = 12, Margin = new Thickness(0, 0, 0, 4) };
            _cmbProxy = new ComboBox { Height = 32 };
            for (int i = 0; i < ProxyKeys.Length; i++) _cmbProxy.Items.Add(ProxyKeys[i]);
            _cmbProxy.SelectedIndex = 0;
            _cmbProxy.SelectionChanged += delegate
            {
                _txtProxyUrl.Visibility = _cmbProxy.SelectedIndex == 2 ? Visibility.Visible : Visibility.Collapsed;
            };
            proxyCol.Children.Add(_lblProxy);
            proxyCol.Children.Add(_cmbProxy);
            Grid.SetColumn(proxyCol, 2);
            netGrid.Children.Add(proxyCol);
            cfgStack.Children.Add(netGrid);

            _txtProxyUrl = new TextBox { Padding = new Thickness(10, 6, 10, 6), Margin = new Thickness(0, 0, 0, 10), Visibility = Visibility.Collapsed };
            cfgStack.Children.Add(_txtProxyUrl);

            // Options Checkboxes
            var optWrap = new WrapPanel { Margin = new Thickness(0, 2, 0, 0) };
            _chkStartMenu = new CheckBox { IsChecked = true, Margin = new Thickness(0, 0, 18, 4) };
            _chkDesktop = new CheckBox { IsChecked = true, Margin = new Thickness(0, 0, 18, 4) };
            _chkLaunch = new CheckBox { IsChecked = true, Margin = new Thickness(0, 0, 0, 4) };
            optWrap.Children.Add(_chkStartMenu);
            optWrap.Children.Add(_chkDesktop);
            optWrap.Children.Add(_chkLaunch);
            cfgStack.Children.Add(optWrap);
            body.Children.Add(_configCard);

            // Section 3: Progress & 4-Stage Stepper Card
            _progressCard = new Border { CornerRadius = new CornerRadius(12), BorderThickness = new Thickness(1), Padding = new Thickness(16, 14, 16, 14) };
            var progStack = new StackPanel();
            _progressCard.Child = progStack;

            var stageGrid = new Grid { Margin = new Thickness(0, 0, 0, 12) };
            for (int i = 0; i < 4; i++)
            {
                stageGrid.ColumnDefinitions.Add(new ColumnDefinition { Width = new GridLength(1, GridUnitType.Star) });
                var pill = new Border { CornerRadius = new CornerRadius(8), Padding = new Thickness(8, 5, 8, 5), Margin = new Thickness(i == 0 ? 0 : 6, 0, 0, 0) };
                var tb = new TextBlock { FontSize = 11.5, FontWeight = FontWeights.SemiBold, TextAlignment = TextAlignment.Center, TextTrimming = TextTrimming.CharacterEllipsis };
                pill.Child = tb;
                Grid.SetColumn(pill, i);
                stageGrid.Children.Add(pill);
                _stagePills[i] = pill;
                _stageLabels[i] = tb;
            }
            progStack.Children.Add(stageGrid);

            _progressTrack = new Border { Height = 10, CornerRadius = new CornerRadius(5), ClipToBounds = true, Margin = new Thickness(0, 0, 0, 8) };
            _progressFill = new Border { Height = 10, CornerRadius = new CornerRadius(5), HorizontalAlignment = HorizontalAlignment.Left, Width = 0 };
            _progressTrack.Child = _progressFill;
            _progressTrack.SizeChanged += delegate { UpdateProgressBarWidth(_lastPercent); };
            progStack.Children.Add(_progressTrack);

            var metaGrid = new Grid { Margin = new Thickness(0, 0, 0, 6) };
            metaGrid.ColumnDefinitions.Add(new ColumnDefinition { Width = new GridLength(1, GridUnitType.Star) });
            metaGrid.ColumnDefinitions.Add(new ColumnDefinition { Width = GridLength.Auto });
            metaGrid.ColumnDefinitions.Add(new ColumnDefinition { Width = GridLength.Auto });
            _lblPct = new TextBlock { FontSize = 12, Text = "0%" };
            _lblSpeed = new TextBlock { FontSize = 12, Margin = new Thickness(12, 0, 12, 0) };
            _lblRoutePill = new TextBlock { FontSize = 12 };
            Grid.SetColumn(_lblPct, 0);
            Grid.SetColumn(_lblSpeed, 1);
            Grid.SetColumn(_lblRoutePill, 2);
            metaGrid.Children.Add(_lblPct);
            metaGrid.Children.Add(_lblSpeed);
            metaGrid.Children.Add(_lblRoutePill);
            progStack.Children.Add(metaGrid);

            _lblStatus = new TextBlock { FontSize = 12.5, TextWrapping = TextWrapping.Wrap };
            progStack.Children.Add(_lblStatus);
            body.Children.Add(_progressCard);

            // --- Footer ---
            _footerBar = new Border { Padding = new Thickness(22, 12, 22, 14), BorderThickness = new Thickness(0, 1, 0, 0) };
            var ftrGrid = new Grid();
            ftrGrid.ColumnDefinitions.Add(new ColumnDefinition { Width = new GridLength(1, GridUnitType.Star) });
            ftrGrid.ColumnDefinitions.Add(new ColumnDefinition { Width = GridLength.Auto });

            var ftrLeft = new StackPanel { Orientation = Orientation.Horizontal, VerticalAlignment = VerticalAlignment.Center };
            _btnReleases = MakeLinkButton(delegate
            {
                WindowsIntegration.OpenUrl(_release != null ? _release.ReleaseUrl : ReleaseCatalog.ReleasesBase);
            });
            _lblFooterInfo = new TextBlock { FontSize = 11.5, VerticalAlignment = VerticalAlignment.Center, Margin = new Thickness(10, 0, 0, 0) };
            ftrLeft.Children.Add(_btnReleases);
            ftrLeft.Children.Add(_lblFooterInfo);
            ftrGrid.Children.Add(ftrLeft);

            var ftrRight = new StackPanel { Orientation = Orientation.Horizontal, VerticalAlignment = VerticalAlignment.Center };
            _btnOpenDir = MakePillButton(delegate
            {
                string dir = _activeTab == 1 ? _txtMigNewDir.Text.Trim() : _txtTargetDir.Text.Trim();
                WindowsIntegration.OpenFolder(dir);
            });
            _btnOpenDir.Visibility = Visibility.Collapsed;
            _btnOpenDir.Margin = new Thickness(0, 0, 8, 0);
            _btnCancel = MakePillButton(delegate
            {
                if (_activeTab == 1) OnMigCancelClicked();
                else OnCancelClicked();
            });
            _btnCancel.Visibility = Visibility.Collapsed;
            _btnCancel.Margin = new Thickness(0, 0, 8, 0);
            _btnPrimary = MakePrimaryButton(delegate
            {
                if (_activeTab == 1) OnMigPrimaryClicked();
                else OnPrimaryClicked();
            });
            ftrRight.Children.Add(_btnOpenDir);
            ftrRight.Children.Add(_btnCancel);
            ftrRight.Children.Add(_btnPrimary);
            Grid.SetColumn(ftrRight, 1);
            ftrGrid.Children.Add(ftrRight);

            _footerBar.Child = ftrGrid;
            Grid.SetRow(_footerBar, 3);
            mainGrid.Children.Add(_footerBar);

            Content = _rootBorder;
        }

        private double _lastPercent;

        private Border BuildEditionCard(
            string variant,
            out Ellipse dotOuter, out Ellipse dotInner,
            out TextBlock lblTitle, out Border badgeBox, out TextBlock lblBadge,
            out TextBlock lblDesc, out Border sizeBox, out TextBlock lblSize)
        {
            var card = new Border
            {
                CornerRadius = new CornerRadius(12),
                BorderThickness = new Thickness(1.5),
                Padding = new Thickness(15, 13, 15, 13),
                Cursor = Cursors.Hand
            };
            card.MouseLeftButtonUp += delegate
            {
                if (_installing) return;
                _selectedVariant = variant;
                UpdateVariantCards();
            };

            var stack = new StackPanel();
            var top = new DockPanel { Margin = new Thickness(0, 0, 0, 8) };

            var radioGrid = new Grid { Width = 18, Height = 18, Margin = new Thickness(0, 0, 9, 0), VerticalAlignment = VerticalAlignment.Center };
            dotOuter = new Ellipse { Width = 18, Height = 18, StrokeThickness = 2 };
            dotInner = new Ellipse { Width = 8, Height = 8, HorizontalAlignment = HorizontalAlignment.Center, VerticalAlignment = VerticalAlignment.Center };
            radioGrid.Children.Add(dotOuter);
            radioGrid.Children.Add(dotInner);

            lblTitle = new TextBlock { FontSize = 15, FontWeight = FontWeights.SemiBold, VerticalAlignment = VerticalAlignment.Center };
            badgeBox = new Border { CornerRadius = new CornerRadius(9), Padding = new Thickness(8, 2, 8, 2), HorizontalAlignment = HorizontalAlignment.Right, VerticalAlignment = VerticalAlignment.Center };
            lblBadge = new TextBlock { FontSize = 11, FontWeight = FontWeights.SemiBold };
            badgeBox.Child = lblBadge;

            DockPanel.SetDock(radioGrid, Dock.Left);
            DockPanel.SetDock(badgeBox, Dock.Right);
            top.Children.Add(radioGrid);
            top.Children.Add(badgeBox);
            top.Children.Add(lblTitle);
            stack.Children.Add(top);

            lblDesc = new TextBlock { FontSize = 11.5, TextWrapping = TextWrapping.Wrap, LineHeight = 16.5, MinHeight = 40, Margin = new Thickness(0, 0, 0, 8) };
            stack.Children.Add(lblDesc);

            sizeBox = new Border { CornerRadius = new CornerRadius(7), Padding = new Thickness(9, 4, 9, 4), HorizontalAlignment = HorizontalAlignment.Left };
            lblSize = new TextBlock { FontSize = 11.5, FontWeight = FontWeights.SemiBold };
            sizeBox.Child = lblSize;
            stack.Children.Add(sizeBox);

            card.Child = stack;
            return card;
        }

        private static ControlTemplate MakeRoundedButtonTemplate(double radius)
        {
            var tmpl = new ControlTemplate(typeof(Button));
            var borderFactory = new FrameworkElementFactory(typeof(Border), "bd");
            borderFactory.SetValue(Border.CornerRadiusProperty, new CornerRadius(radius));
            borderFactory.SetBinding(Border.BackgroundProperty, new System.Windows.Data.Binding("Background") { RelativeSource = new System.Windows.Data.RelativeSource(System.Windows.Data.RelativeSourceMode.TemplatedParent) });
            borderFactory.SetBinding(Border.BorderBrushProperty, new System.Windows.Data.Binding("BorderBrush") { RelativeSource = new System.Windows.Data.RelativeSource(System.Windows.Data.RelativeSourceMode.TemplatedParent) });
            borderFactory.SetBinding(Border.BorderThicknessProperty, new System.Windows.Data.Binding("BorderThickness") { RelativeSource = new System.Windows.Data.RelativeSource(System.Windows.Data.RelativeSourceMode.TemplatedParent) });
            borderFactory.SetBinding(Border.PaddingProperty, new System.Windows.Data.Binding("Padding") { RelativeSource = new System.Windows.Data.RelativeSource(System.Windows.Data.RelativeSourceMode.TemplatedParent) });

            var presenter = new FrameworkElementFactory(typeof(ContentPresenter));
            presenter.SetValue(ContentPresenter.HorizontalAlignmentProperty, HorizontalAlignment.Center);
            presenter.SetValue(ContentPresenter.VerticalAlignmentProperty, VerticalAlignment.Center);
            borderFactory.AppendChild(presenter);
            tmpl.VisualTree = borderFactory;

            var hoverTrigger = new Trigger { Property = UIElement.IsMouseOverProperty, Value = true };
            hoverTrigger.Setters.Add(new Setter(UIElement.OpacityProperty, 0.88, "bd"));
            tmpl.Triggers.Add(hoverTrigger);

            var disabledTrigger = new Trigger { Property = UIElement.IsEnabledProperty, Value = false };
            disabledTrigger.Setters.Add(new Setter(UIElement.OpacityProperty, 0.45, "bd"));
            tmpl.Triggers.Add(disabledTrigger);
            return tmpl;
        }

        private Button MakePillButton(Action onClick)
        {
            var btn = new Button
            {
                Padding = new Thickness(12, 6, 12, 6),
                Cursor = Cursors.Hand,
                BorderThickness = new Thickness(1),
                FontSize = 12,
                Template = MakeRoundedButtonTemplate(8)
            };
            btn.Click += delegate { onClick(); };
            return btn;
        }

        private Button MakePrimaryButton(Action onClick)
        {
            var btn = new Button
            {
                Padding = new Thickness(22, 9, 22, 9),
                Cursor = Cursors.Hand,
                BorderThickness = new Thickness(0),
                FontSize = 13,
                FontWeight = FontWeights.SemiBold,
                Template = MakeRoundedButtonTemplate(9)
            };
            btn.Click += delegate { onClick(); };
            return btn;
        }

        private Button MakeLinkButton(Action onClick)
        {
            var btn = new Button
            {
                Padding = new Thickness(4, 2, 4, 2),
                Cursor = Cursors.Hand,
                BorderThickness = new Thickness(0),
                Background = Brushes.Transparent,
                FontSize = 12,
                FontWeight = FontWeights.SemiBold,
                Template = MakeRoundedButtonTemplate(4)
            };
            btn.Click += delegate { onClick(); };
            return btn;
        }

        private void SwitchTab(int tab)
        {
            if (_installing || _migrating) return;
            _activeTab = (tab == 1) ? 1 : 0;
            _installPane.Visibility = (_activeTab == 0) ? Visibility.Visible : Visibility.Collapsed;
            _migratePane.Visibility = (_activeTab == 1) ? Visibility.Visible : Visibility.Collapsed;
            _releasePill.Visibility = (_activeTab == 0) ? Visibility.Visible : Visibility.Collapsed;
            _btnRefresh.Visibility = (_activeTab == 0) ? Visibility.Visible : Visibility.Collapsed;
            _btnMigRescan.Visibility = (_activeTab == 1) ? Visibility.Visible : Visibility.Collapsed;
            UpdateTabBarState();
            UpdatePrimaryButtonState();
            if (_activeTab == 0 && !_releaseFetchStarted && IsLoaded)
            {
                _releaseFetchStarted = true;
                var _ = RefreshReleaseAsync();
            }
            else if (_activeTab == 1)
            {
                TriggerMigScan();
            }
        }

        private void UpdateTabBarState()
        {
            bool busy = _installing || _migrating;
            _btnTabInstall.IsEnabled = !busy;
            _btnTabMigrate.IsEnabled = !busy;
            _btnMigRescan.IsEnabled = !busy;
            StyleTabButton(_btnTabInstall, _activeTab == 0);
            StyleTabButton(_btnTabMigrate, _activeTab == 1);
        }

        private void StyleTabButton(Button btn, bool active)
        {
            btn.Background = active ? _pal.AccentSoft : _pal.InputBg;
            btn.Foreground = active ? _pal.Accent : _pal.Muted;
            btn.BorderBrush = active ? _pal.Accent : _pal.Border;
        }

        private void CycleLanguage()
        {
            if (I18n.CurrentLanguage == "zh-CN") I18n.CurrentLanguage = "en";
            else if (I18n.CurrentLanguage == "en") I18n.CurrentLanguage = "ja";
            else I18n.CurrentLanguage = "zh-CN";
            ApplyLanguage();
            UpdateReleaseDisplay();
            RefreshDirMeta();
            RenderMigScanSummary();
        }

        private void ApplyTheme()
        {
            _pal = ThemePalette.Create(_dark);
            Background = _pal.Base;
            Foreground = _pal.Text;
            _rootBorder.Background = _pal.Base;
            _headerBar.Background = _pal.Surface;
            _headerBar.BorderBrush = _pal.Border;
            _tabBar.Background = _pal.Base;
            _tabBar.BorderBrush = _pal.Border;
            _footerBar.Background = _pal.Surface;
            _footerBar.BorderBrush = _pal.Border;
            _configCard.Background = _pal.Surface;
            _configCard.BorderBrush = _pal.Border;
            _progressCard.Background = _pal.Surface;
            _progressCard.BorderBrush = _pal.Border;

            StyleComboBox(_cmbRoute);
            StyleComboBox(_cmbProxy);

            _lblAppName.Foreground = _pal.Text;
            _lblSubtitle.Foreground = _pal.Muted;
            _releasePill.Background = _pal.AccentSoft;
            _lblReleasePill.Foreground = _pal.Accent;
            _lblChoose.Foreground = _pal.Text;
            _lblInstallDir.Foreground = _pal.Text;
            _lblRoute.Foreground = _pal.Muted;
            _lblProxy.Foreground = _pal.Muted;
            _freeSpacePill.Background = _pal.Raised;
            _lblFreeSpace.Foreground = _pal.Muted;
            _upgradeBanner.Background = _pal.AccentSoft;
            _lblUpgrade.Foreground = _pal.Accent;

            StyleTextBox(_txtTargetDir);
            StyleTextBox(_txtProxyUrl);
            StylePillButton(_btnRefresh);
            StylePillButton(_btnMigRescan);
            StylePillButton(_btnTheme);
            StylePillButton(_btnLang);
            StylePillButton(_btnBrowse);
            StylePillButton(_btnCancel);
            StylePillButton(_btnOpenDir);

            _btnPrimary.Foreground = _pal.AccentInk;
            _btnReleases.Foreground = _pal.Accent;
            _lblFooterInfo.Foreground = _pal.Muted;

            _chkStartMenu.Foreground = _pal.Text;
            _chkDesktop.Foreground = _pal.Text;
            _chkLaunch.Foreground = _pal.Text;
            StyleCheckBox(_chkStartMenu);
            StyleCheckBox(_chkDesktop);
            StyleCheckBox(_chkLaunch);
            ApplyDarkScrollBarStyle();

            // Prism Frost top specular rim on header bar
            var prismRim = new LinearGradientBrush
            {
                StartPoint = new Point(0, 0),
                EndPoint = new Point(1, 0)
            };
            prismRim.GradientStops.Add(new GradientStop((Color)ColorConverter.ConvertFromString(_dark ? "#D2A2FF" : "#A78BFA"), 0.0));
            prismRim.GradientStops.Add(new GradientStop((Color)ColorConverter.ConvertFromString(_dark ? "#7CE4FF" : "#38BDF8"), 0.5));
            prismRim.GradientStops.Add(new GradientStop((Color)ColorConverter.ConvertFromString(_dark ? "#8FA2FF" : "#6366F1"), 1.0));
            _headerBar.BorderBrush = prismRim;

            _progressTrack.Background = _pal.InputBg;
            _progressFill.Background = _hadError ? _pal.Error : (_installed ? _pal.Success : _pal.Accent);
            _lblPct.Foreground = _pal.Muted;
            _lblSpeed.Foreground = _pal.Muted;
            _lblRoutePill.Foreground = _pal.Muted;
            _lblStatus.Foreground = _hadError ? _pal.Error : (_installed ? _pal.Success : _pal.Text);

            _btnTheme.Content = _dark ? "☀" : "☾";
            ApplyMigrationTheme();
            UpdateTabBarState();
            UpdateVariantCards();
            UpdateStagePills(_currentStage);
            UpdatePrimaryButtonState();
        }

        private void StyleTextBox(TextBox tb)
        {
            tb.Background = _pal.InputBg;
            tb.Foreground = _pal.Text;
            tb.BorderBrush = _pal.Border;
            tb.CaretBrush = _pal.Accent;
            tb.BorderThickness = new Thickness(1);
            var tmpl = new ControlTemplate(typeof(TextBox));
            var bd = new FrameworkElementFactory(typeof(Border));
            bd.SetValue(Border.CornerRadiusProperty, new CornerRadius(8));
            bd.SetValue(Border.BackgroundProperty, _pal.InputBg);
            bd.SetValue(Border.BorderBrushProperty, _pal.Border);
            bd.SetValue(Border.BorderThicknessProperty, new Thickness(1));
            bd.SetValue(Border.PaddingProperty, new Thickness(4, 2, 4, 2));
            var host = new FrameworkElementFactory(typeof(ScrollViewer), "PART_ContentHost");
            host.SetValue(FrameworkElement.VerticalAlignmentProperty, VerticalAlignment.Center);
            bd.AppendChild(host);
            tmpl.VisualTree = bd;
            tb.Template = tmpl;
        }

        private void StyleComboBox(ComboBox cb)
        {
            cb.Background = _pal.InputBg;
            cb.Foreground = _pal.Text;
            cb.BorderBrush = _pal.Border;
            var itemStyle = new Style(typeof(ComboBoxItem));
            itemStyle.Setters.Add(new Setter(Control.BackgroundProperty, _pal.Surface));
            itemStyle.Setters.Add(new Setter(Control.ForegroundProperty, _pal.Text));
            itemStyle.Setters.Add(new Setter(Control.PaddingProperty, new Thickness(10, 6, 10, 6)));
            var hover = new Trigger { Property = ComboBoxItem.IsHighlightedProperty, Value = true };
            hover.Setters.Add(new Setter(Control.BackgroundProperty, _pal.AccentSoft));
            hover.Setters.Add(new Setter(Control.ForegroundProperty, _pal.Accent));
            itemStyle.Triggers.Add(hover);
            cb.ItemContainerStyle = itemStyle;

            // Clean XAML ControlTemplate for flat dark/light rounded ComboBox
            string xaml =
                "<ControlTemplate xmlns='http://schemas.microsoft.com/winfx/2006/xaml/presentation' " +
                "xmlns:x='http://schemas.microsoft.com/winfx/2006/xaml' TargetType='ComboBox'>" +
                "<Grid>" +
                "<ToggleButton Name='ToggleButton' Focusable='False' ClickMode='Press' " +
                "IsChecked='{Binding Path=IsDropDownOpen, Mode=TwoWay, RelativeSource={RelativeSource TemplatedParent}}'>" +
                "<ToggleButton.Template><ControlTemplate TargetType='ToggleButton'>" +
                "<Border CornerRadius='8' Background='" + (_dark ? "#12151D" : "#FFFFFF") + "' " +
                "BorderBrush='" + (_dark ? "#2B3040" : "#D9DDE8") + "' BorderThickness='1'>" +
                "<Grid><Grid.ColumnDefinitions><ColumnDefinition Width='*'/><ColumnDefinition Width='28'/></Grid.ColumnDefinitions>" +
                "<TextBlock Grid.Column='1' Text='▾' HorizontalAlignment='Center' VerticalAlignment='Center' " +
                "Foreground='" + (_dark ? "#9499B0" : "#64697A") + "' FontSize='12'/>" +
                "</Grid></Border></ControlTemplate></ToggleButton.Template></ToggleButton>" +
                "<ContentPresenter Name='ContentSite' IsHitTestVisible='False' Content='{TemplateBinding SelectionBoxItem}' " +
                "ContentTemplate='{TemplateBinding SelectionBoxItemTemplate}' Margin='11,0,30,0' VerticalAlignment='Center' HorizontalAlignment='Left'/>" +
                "<Popup Name='Popup' Placement='Bottom' IsOpen='{TemplateBinding IsDropDownOpen}' AllowsTransparency='True' Focusable='False' PopupAnimation='Fade'>" +
                "<Border MinWidth='{TemplateBinding ActualWidth}' MaxHeight='{TemplateBinding MaxDropDownHeight}' Margin='0,4,0,0' " +
                "CornerRadius='8' Background='" + (_dark ? "#171A23" : "#FFFFFF") + "' " +
                "BorderBrush='" + (_dark ? "#2B3040" : "#D9DDE8") + "' BorderThickness='1' Padding='2'>" +
                "<ScrollViewer><StackPanel IsItemsHost='True'/></ScrollViewer></Border></Popup>" +
                "</Grid></ControlTemplate>";
            cb.Template = (ControlTemplate)System.Windows.Markup.XamlReader.Parse(xaml);
        }

        private ScrollViewer _mainScroll;

        private void TryApplyEmbeddedIcon()
        {
            var img = LoadEmbeddedAppIconImage();
            if (img != null) Icon = img;
        }

        private static System.Windows.Media.Imaging.BitmapImage LoadEmbeddedAppIconImage()
        {
            try
            {
                using (Stream s = System.Reflection.Assembly.GetExecutingAssembly().GetManifestResourceStream("VwaSetup.AppIcon.png"))
                {
                    if (s == null) return null;
                    var bmp = new System.Windows.Media.Imaging.BitmapImage();
                    bmp.BeginInit();
                    bmp.CacheOption = System.Windows.Media.Imaging.BitmapCacheOption.OnLoad;
                    bmp.StreamSource = s;
                    bmp.EndInit();
                    bmp.Freeze();
                    return bmp;
                }
            }
            catch (Exception) { return null; }
        }

        private void StyleCheckBox(CheckBox chk)
        {
            if (chk == null) return;
            string boxBg = _dark ? "#12151D" : "#FFFFFF";
            string boxBorder = _dark ? "#3D455C" : "#B8C0D4";
            string accent = _dark ? "#74D8FF" : "#0369A1";
            string checkInk = _dark ? "#081420" : "#FFFFFF";
            string textHex = _dark ? "#F3F4F9" : "#16181F";
            string xaml =
                "<ControlTemplate xmlns='http://schemas.microsoft.com/winfx/2006/xaml/presentation' " +
                "xmlns:x='http://schemas.microsoft.com/winfx/2006/xaml' TargetType='CheckBox'>" +
                "<StackPanel Orientation='Horizontal' VerticalAlignment='Center'>" +
                "<Border Name='box' Width='16' Height='16' CornerRadius='4' Margin='0,0,7,0' " +
                "Background='" + boxBg + "' BorderBrush='" + boxBorder + "' BorderThickness='1.2' VerticalAlignment='Center'>" +
                "<TextBlock Name='mark' Text='✓' FontSize='11' FontWeight='Bold' Foreground='" + checkInk + "' " +
                "HorizontalAlignment='Center' VerticalAlignment='Center' Visibility='Collapsed'/>" +
                "</Border>" +
                "<ContentPresenter VerticalAlignment='Center' TextElement.Foreground='" + textHex + "'/>" +
                "</StackPanel>" +
                "<ControlTemplate.Triggers>" +
                "<Trigger Property='IsChecked' Value='True'>" +
                "<Setter TargetName='box' Property='Background' Value='" + accent + "'/>" +
                "<Setter TargetName='box' Property='BorderBrush' Value='" + accent + "'/>" +
                "<Setter TargetName='mark' Property='Visibility' Value='Visible'/>" +
                "</Trigger>" +
                "<Trigger Property='IsEnabled' Value='False'><Setter Property='Opacity' Value='0.48'/></Trigger>" +
                "</ControlTemplate.Triggers></ControlTemplate>";
            chk.Template = (ControlTemplate)System.Windows.Markup.XamlReader.Parse(xaml);
        }

        private void ApplyDarkScrollBarStyle()
        {
            string thumbBg = _dark ? "#2E3548" : "#CBD2E0";
            string thumbHover = _dark ? "#434E6B" : "#9FAAC0";
            string trackBg = _dark ? "#12151D" : "#EEF0F6";
            string xaml =
                "<Style xmlns='http://schemas.microsoft.com/winfx/2006/xaml/presentation' " +
                "xmlns:x='http://schemas.microsoft.com/winfx/2006/xaml' TargetType='ScrollBar'>" +
                "<Setter Property='Width' Value='8'/>" +
                "<Setter Property='MinWidth' Value='8'/>" +
                "<Setter Property='Background' Value='" + trackBg + "'/>" +
                "<Setter Property='Template'><Setter.Value>" +
                "<ControlTemplate TargetType='ScrollBar'>" +
                "<Border Background='" + trackBg + "' CornerRadius='4'>" +
                "<Track Name='PART_Track' IsDirectionReversed='True'>" +
                "<Track.Thumb><Thumb><Thumb.Template><ControlTemplate TargetType='Thumb'>" +
                "<Border Name='tbd' Background='" + thumbBg + "' CornerRadius='4' Margin='1'/>" +
                "<ControlTemplate.Triggers><Trigger Property='IsMouseOver' Value='True'>" +
                "<Setter TargetName='tbd' Property='Background' Value='" + thumbHover + "'/>" +
                "</Trigger></ControlTemplate.Triggers></ControlTemplate></Thumb.Template></Thumb></Track.Thumb>" +
                "</Track></Border></ControlTemplate></Setter.Value></Setter></Style>";
            var style = (Style)System.Windows.Markup.XamlReader.Parse(xaml);
            Resources[typeof(System.Windows.Controls.Primitives.ScrollBar)] = style;
        }

        public void SetPreviewStep(int step)
        {
            if (step == 3)
            {
                UpdateStagePills(2);
                UpdateProgressBarWidth(64.5);
                _lblPct.Text = "64.5%";
                _lblSpeed.Text = "42.8 MB/s";
                _lblRoutePill.Text = "ModelScope · 4T";
                _lblStatus.Text = I18n.T("status_verifying");
                if (_mainScroll != null) _mainScroll.ScrollToBottom();
            }
            else if (step == 2 && _mainScroll != null)
            {
                _mainScroll.ScrollToVerticalOffset(120);
            }
        }

        private void StylePillButton(Button btn)
        {
            btn.Background = _pal.Raised;
            btn.Foreground = _pal.Text;
            btn.BorderBrush = _pal.Border;
        }

        private void UpdateVariantCards()
        {
            bool showCore = _release == null || _release.CorePlan != null;
            bool showJpn = _release != null && _release.JpnPlan != null;
            bool showFull = _release == null || _release.FullPlan != null;
            if (!showCore && !showJpn && !showFull)
            {
                showCore = true;
                showFull = true;
            }

            if (_cardsGrid != null)
            {
                var visibleCards = new List<Border>();
                if (showCore) visibleCards.Add(_coreCard);
                if (showJpn) visibleCards.Add(_jpnCard);
                if (showFull) visibleCards.Add(_fullCard);
                _cardsGrid.Children.Clear();
                _cardsGrid.ColumnDefinitions.Clear();
                for (int i = 0; i < visibleCards.Count; i++)
                {
                    if (i > 0)
                        _cardsGrid.ColumnDefinitions.Add(new ColumnDefinition { Width = new GridLength(12) });
                    _cardsGrid.ColumnDefinitions.Add(new ColumnDefinition { Width = new GridLength(1, GridUnitType.Star) });
                    int col = _cardsGrid.ColumnDefinitions.Count - 1;
                    Grid.SetColumn(visibleCards[i], col);
                    _cardsGrid.Children.Add(visibleCards[i]);
                }
            }

            _coreCard.Visibility = showCore ? Visibility.Visible : Visibility.Collapsed;
            _jpnCard.Visibility = showJpn ? Visibility.Visible : Visibility.Collapsed;
            _fullCard.Visibility = showFull ? Visibility.Visible : Visibility.Collapsed;

            StyleCard(_fullCard, _fullDotOuter, _fullDotInner, _lblFullTitle, _fullBadgeBox, _lblFullBadge, _lblFullDesc, _fullSizeBox, _lblFullSize, _selectedVariant == "full");
            StyleCard(_jpnCard, _jpnDotOuter, _jpnDotInner, _lblJpnTitle, _jpnBadgeBox, _lblJpnBadge, _lblJpnDesc, _jpnSizeBox, _lblJpnSize, _selectedVariant == "jpn");
            StyleCard(_coreCard, _coreDotOuter, _coreDotInner, _lblCoreTitle, _coreBadgeBox, _lblCoreBadge, _lblCoreDesc, _coreSizeBox, _lblCoreSize, _selectedVariant == "core");
            _coreCard.IsEnabled = showCore;
            _jpnCard.IsEnabled = showJpn;
            _fullCard.IsEnabled = showFull;
        }

        private void StyleCard(
            Border card, Ellipse outer, Ellipse inner, TextBlock title, Border badgeBox, TextBlock badge,
            TextBlock desc, Border sizeBox, TextBlock size, bool selected)
        {
            card.Background = selected ? _pal.AccentSoft : _pal.Surface;
            card.BorderBrush = selected ? _pal.Accent : _pal.Border;
            outer.Stroke = selected ? _pal.Accent : _pal.Muted;
            inner.Fill = selected ? _pal.Accent : Brushes.Transparent;
            title.Foreground = _pal.Text;
            badgeBox.Background = selected ? _pal.Accent : _pal.Raised;
            badge.Foreground = selected ? _pal.AccentInk : _pal.Muted;
            desc.Foreground = _pal.Muted;
            sizeBox.Background = _pal.InputBg;
            size.Foreground = selected ? _pal.Accent : _pal.Text;
        }

        private void UpdateStagePills(int stage)
        {
            _currentStage = stage;
            for (int i = 0; i < 4; i++)
            {
                int idx = i + 1;
                if (_installed || stage > idx)
                {
                    _stagePills[i].Background = _pal.Raised;
                    _stageLabels[i].Foreground = _pal.Success;
                }
                else if (stage == idx)
                {
                    _stagePills[i].Background = _pal.AccentSoft;
                    _stageLabels[i].Foreground = _pal.Accent;
                }
                else
                {
                    _stagePills[i].Background = _pal.InputBg;
                    _stageLabels[i].Foreground = _pal.Muted;
                }
            }
        }

        private void ApplyLanguage()
        {
            Title = I18n.T("window_title");
            _lblAppName.Text = I18n.T("app_name");
            _lblSubtitle.Text = I18n.T("subtitle");
            _btnTabInstall.Content = I18n.T("tab_install");
            _btnTabMigrate.Content = I18n.T("tab_migrate");
            _lblChoose.Text = I18n.T("step_choose");
            _lblFullTitle.Text = I18n.T("full_title");
            _lblFullBadge.Text = I18n.T("full_badge");
            _lblFullDesc.Text = I18n.T("full_desc");
            _lblJpnTitle.Text = I18n.T("jpn_title");
            _lblJpnBadge.Text = I18n.T("jpn_badge");
            _lblJpnDesc.Text = I18n.T("jpn_desc");
            _lblCoreTitle.Text = I18n.T("core_title");
            _lblCoreBadge.Text = I18n.T("core_badge");
            _lblCoreDesc.Text = I18n.T("core_desc");
            _lblInstallDir.Text = I18n.T("install_dir");
            _btnBrowse.Content = I18n.T("browse");
            _lblRoute.Text = I18n.T("network_route");
            _lblProxy.Text = I18n.T("proxy_mode");
            _txtProxyUrl.ToolTip = I18n.T("proxy_placeholder");
            _chkStartMenu.Content = I18n.T("opt_startmenu");
            _chkDesktop.Content = I18n.T("opt_desktop");
            _chkLaunch.Content = I18n.T("opt_launch");
            _stageLabels[0].Text = I18n.T("stage_download");
            _stageLabels[1].Text = I18n.T("stage_verify");
            _stageLabels[2].Text = I18n.T("stage_extract");
            _stageLabels[3].Text = I18n.T("stage_finish");
            _btnRefresh.Content = I18n.T("btn_refresh");
            _btnMigRescan.Content = I18n.T("mig_btn_rescan");
            _btnLang.Content = I18n.CurrentLanguage == "zh-CN" ? "中 / EN" : (I18n.CurrentLanguage == "en" ? "EN / 日" : "日 / 中");
            _btnCancel.Content = I18n.T("btn_cancel");
            _btnOpenDir.Content = I18n.T("btn_open_dir");
            _btnReleases.Content = I18n.T("footer_releases");
            _lblFooterInfo.Text = I18n.T("footer_info");

            int rSel = Math.Max(0, _cmbRoute.SelectedIndex);
            _cmbRoute.Items.Clear();
            for (int i = 0; i < RouteI18n.Length; i++) _cmbRoute.Items.Add(I18n.T(RouteI18n[i]));
            _cmbRoute.SelectedIndex = rSel;

            int pSel = Math.Max(0, _cmbProxy.SelectedIndex);
            _cmbProxy.Items.Clear();
            for (int i = 0; i < ProxyI18n.Length; i++) _cmbProxy.Items.Add(I18n.T(ProxyI18n[i]));
            _cmbProxy.SelectedIndex = pSel;

            if (!_installing && !_installed && !_hadError)
                _lblStatus.Text = I18n.T("status_ready");
            ApplyMigrationLanguage();
            UpdatePrimaryButtonState();
        }

        private void UpdatePrimaryButtonState()
        {
            if (_activeTab == 1)
            {
                if (_migDone)
                {
                    _btnPrimary.Content = I18n.T("mig_btn_launch");
                    _btnPrimary.Background = _pal.Success;
                    _btnPrimary.IsEnabled = true;
                    _btnOpenDir.Visibility = Visibility.Visible;
                    _btnCancel.Visibility = Visibility.Collapsed;
                }
                else if (_migrating)
                {
                    _btnPrimary.Content = I18n.T("mig_btn_start");
                    _btnPrimary.Background = _pal.Accent;
                    _btnPrimary.IsEnabled = false;
                    _btnCancel.Visibility = Visibility.Visible;
                    _btnCancel.IsEnabled = true;
                    _btnOpenDir.Visibility = Visibility.Collapsed;
                }
                else
                {
                    _btnPrimary.Content = _migHadError ? I18n.T("mig_btn_retry") : I18n.T("mig_btn_start");
                    _btnPrimary.Background = _pal.Accent;
                    _btnPrimary.IsEnabled = true;
                    _btnCancel.Visibility = Visibility.Collapsed;
                    _btnOpenDir.Visibility = Visibility.Collapsed;
                }
                return;
            }

            if (_installed)
            {
                _btnPrimary.Content = I18n.T("btn_launch");
                _btnPrimary.Background = _pal.Success;
                _btnPrimary.IsEnabled = true;
                _btnOpenDir.Visibility = Visibility.Visible;
                _btnCancel.Visibility = Visibility.Collapsed;
            }
            else if (_installing)
            {
                _btnPrimary.Content = I18n.T("btn_install");
                _btnPrimary.Background = _pal.Accent;
                _btnPrimary.IsEnabled = false;
                _btnCancel.Visibility = Visibility.Visible;
                _btnCancel.IsEnabled = true;
                _btnOpenDir.Visibility = Visibility.Collapsed;
            }
            else
            {
                _btnPrimary.Content = _hadError ? I18n.T("btn_retry") : I18n.T("btn_install");
                _btnPrimary.Background = _pal.Accent;
                _btnPrimary.IsEnabled = (_release != null);
                _btnCancel.Visibility = Visibility.Collapsed;
                _btnOpenDir.Visibility = Visibility.Collapsed;
            }
        }

        private void UpdateReleaseDisplay()
        {
            if (_release == null)
            {
                _lblFullSize.Text = I18n.T("size_loading");
                _lblJpnSize.Text = I18n.T("size_loading");
                _lblCoreSize.Text = I18n.T("size_loading");
                return;
            }
            _lblReleasePill.Text = string.IsNullOrEmpty(_pinnedVersion)
                ? I18n.F("release_ready", _release.Version)
                : I18n.F("release_pinned", _release.Version);
            _lblFullSize.Text = FormatPlanSize(_release.FullPlan);
            _lblJpnSize.Text = FormatPlanSize(_release.JpnPlan);
            _lblCoreSize.Text = FormatPlanSize(_release.CorePlan);
        }

        private static string FormatPlanSize(PortableVariantPlan p)
        {
            if (p == null) return "—";
            string sz = ReleaseCatalog.FormatBytes(p.TotalBytes);
            return p.Parts.Count > 1 ? I18n.F("size_parts", sz, p.Parts.Count) : I18n.F("size_single", sz);
        }

        private void RefreshDirMeta()
        {
            string dir = (_txtTargetDir.Text ?? "").Trim();
            long free = WindowsIntegration.GetAvailableFreeSpace(dir);
            _lblFreeSpace.Text = free >= 0 ? I18n.F("free_space", ReleaseCatalog.FormatBytes(free)) : "—";
            string existing = WindowsIntegration.DetectExistingVersion(dir);
            if (!string.IsNullOrEmpty(existing))
            {
                _upgradeBanner.Background = _pal.AccentSoft;
                _lblUpgrade.Foreground = _pal.Accent;
                _lblUpgrade.Text = I18n.F("upgrade_detected", existing);
                _upgradeBanner.Visibility = Visibility.Visible;
                return;
            }
            bool nonEmptyUnknown = false;
            string nestedHint = "";
            try
            {
                if (!string.IsNullOrEmpty(dir))
                {
                    string full = MigrationEngine.NormalizeInstallPath(dir);
                    if (Directory.Exists(MigrationEngine.LongPath(full))
                        && Directory.GetFileSystemEntries(MigrationEngine.LongPath(full)).Length > 0
                        && !MigrationEngine.IsRecognizedUpgradeRoot(full))
                    {
                        nonEmptyUnknown = true;
                        nestedHint = MigrationEngine.FindNestedInstallHint(full, 2);
                    }
                }
            }
            catch (Exception) { }
            if (nonEmptyUnknown)
            {
                _upgradeBanner.Background = _pal.Raised;
                _lblUpgrade.Foreground = _pal.Error;
                string msg = I18n.T("err_not_vwa_root");
                if (!string.IsNullOrEmpty(nestedHint))
                    msg += " " + I18n.F("err_not_vwa_root_nested_hint", nestedHint);
                _lblUpgrade.Text = msg;
                _upgradeBanner.Visibility = Visibility.Visible;
            }
            else
            {
                _upgradeBanner.Visibility = Visibility.Collapsed;
            }
        }

        private void OnBrowseFolder()
        {
            string picked = WindowsIntegration.PickFolder(this, _txtTargetDir.Text.Trim());
            if (!string.IsNullOrEmpty(picked))
            {
                string leaf = System.IO.Path.GetFileName(picked.TrimEnd('\\', '/'));
                if (!string.Equals(leaf, "VWA", StringComparison.OrdinalIgnoreCase) && !File.Exists(System.IO.Path.Combine(picked, MigrationRules.VersionFile)))
                    picked = System.IO.Path.Combine(picked, "VWA");
                _txtTargetDir.Text = picked;
            }
        }

        private string SelectedRouteKey()
        {
            int idx = _cmbRoute.SelectedIndex;
            return (idx >= 0 && idx < RouteKeys.Length) ? RouteKeys[idx] : "auto";
        }

        private string SelectedProxyKey()
        {
            int idx = _cmbProxy.SelectedIndex;
            return (idx >= 0 && idx < ProxyKeys.Length) ? ProxyKeys[idx] : "system";
        }

        private async Task RefreshReleaseAsync()
        {
            if (_installing) return;
            _btnRefresh.IsEnabled = false;
            _lblReleasePill.Text = I18n.T("checking_release");
            _lblFullSize.Text = I18n.T("size_loading");
            _lblJpnSize.Text = I18n.T("size_loading");
            _lblCoreSize.Text = I18n.T("size_loading");
            try
            {
                using (HttpClient client = DownloadEngine.CreateHttpClient(SelectedProxyKey(), _txtProxyUrl.Text))
                {
                    _release = await ReleaseCatalog.FetchReleaseAsync(
                        client, _pinnedVersion, SelectedRouteKey(), _manifestBase, CancellationToken.None);
                }
                if (_release.Plan(_selectedVariant) == null)
                    _selectedVariant = _release.CorePlan != null ? "core" : _release.FullPlan != null ? "full" : "jpn";
                UpdateReleaseDisplay();
                UpdateVariantCards();
                _hadError = false;
                _lblStatus.Text = I18n.T("status_ready");
                _lblStatus.Foreground = _pal.Text;
            }
            catch (Exception ex)
            {
                _release = null;
                _lblReleasePill.Text = I18n.T("release_fail");
                _lblStatus.Text = I18n.F("status_error", ex.Message);
                _lblStatus.Foreground = _pal.Error;
            }
            finally
            {
                _btnRefresh.IsEnabled = true;
                UpdatePrimaryButtonState();
            }
        }

        private void OnCancelClicked()
        {
            if (_cts != null && !_cts.IsCancellationRequested)
            {
                _btnCancel.Content = I18n.T("btn_cancelling");
                _btnCancel.IsEnabled = false;
                _cts.Cancel();
            }
        }

        private async void OnPrimaryClicked()
        {
            if (_installed)
            {
                WindowsIntegration.LaunchVwa(_txtTargetDir.Text.Trim());
                Close();
                return;
            }
            if (_installing) return;
            if (_release == null)
            {
                _lblStatus.Text = I18n.T("err_no_release");
                _lblStatus.Foreground = _pal.Error;
                return;
            }
            PortableVariantPlan plan = _release.Plan(_selectedVariant);
            if (plan == null)
            {
                _lblStatus.Text = I18n.T("err_no_release");
                _lblStatus.Foreground = _pal.Error;
                return;
            }

            _installing = true;
            _hadError = false;
            _lastProgressMessage = "";
            _cts = new CancellationTokenSource();
            SetInputsEnabled(false);
            UpdateTabBarState();
            UpdatePrimaryButtonState();
            _progressFill.Background = _pal.Accent;
            _lblStatus.Foreground = _pal.Text;

            var opts = new InstallOptions
            {
                Variant = _selectedVariant,
                SplitLayout = ReleaseCatalog.UsesSplitLayout(plan),
                InstallMode = "user",
                SelectedPacks = new System.Collections.Generic.List<string> { "core", "pack_ai_base", "pack_ja_lyrics" },
                TargetDir = _txtTargetDir.Text.Trim(),
                RouteSource = SelectedRouteKey(),
                ProxyMode = SelectedProxyKey(),
                ProxyUrl = _txtProxyUrl.Text.Trim(),
                Workers = 4,
                CreateStartMenu = _chkStartMenu.IsChecked == true,
                CreateDesktop = _chkDesktop.IsChecked == true,
                LaunchAfter = _chkLaunch.IsChecked == true,
                ManifestBaseOverride = _manifestBase
            };

            try
            {
                using (HttpClient client = DownloadEngine.CreateHttpClient(opts.ProxyMode, opts.ProxyUrl))
                {
                    await DownloadEngine.ExecuteInstallAsync(client, plan, opts, OnProgressReport, _cts.Token);
                }
                _installing = false;
                _installed = true;
                UpdateStagePills(5);
                UpdateProgressBarWidth(100);
                _progressFill.Background = _pal.Success;
                _lblStatus.Foreground = _pal.Success;
                // Keep the final progress message: for an in-place upgrade it contains the
                // retained backup path. Replacing it with the generic status here hid that
                // path even though the backup and receipt were correct.
                _lblStatus.Text = string.IsNullOrEmpty(_lastProgressMessage)
                    ? I18n.F("status_done", plan.Version)
                    : _lastProgressMessage;
                _lblSpeed.Text = "";
                UpdateTabBarState();
                UpdatePrimaryButtonState();
                RefreshDirMeta();
                if (opts.LaunchAfter)
                {
                    WindowsIntegration.LaunchVwa(opts.TargetDir);
                }
            }
            catch (OperationCanceledException)
            {
                _installing = false;
                _hadError = true;
                _lblStatus.Text = I18n.T("status_cancelled");
                _lblStatus.Foreground = _pal.Muted;
                _lblSpeed.Text = "";
                SetInputsEnabled(true);
                UpdateTabBarState();
                UpdatePrimaryButtonState();
            }
            catch (Exception ex)
            {
                _installing = false;
                _hadError = true;
                _progressFill.Background = _pal.Error;
                _lblStatus.Foreground = _pal.Error;
                _lblStatus.Text = I18n.F("status_error", ex.Message);
                _lblSpeed.Text = "";
                SetInputsEnabled(true);
                UpdateTabBarState();
                UpdatePrimaryButtonState();
            }
        }

        private void SetInputsEnabled(bool enabled)
        {
            _txtTargetDir.IsEnabled = enabled;
            _btnBrowse.IsEnabled = enabled;
            _cmbRoute.IsEnabled = enabled;
            _cmbProxy.IsEnabled = enabled;
            _txtProxyUrl.IsEnabled = enabled;
            _chkStartMenu.IsEnabled = enabled;
            _chkDesktop.IsEnabled = enabled;
            _btnRefresh.IsEnabled = enabled;
        }

        private void OnProgressReport(InstallProgress p)
        {
            _lastProgressMessage = p.Message ?? "";
            Dispatcher.BeginInvoke(new Action(delegate
            {
                UpdateStagePills(p.Stage);
                UpdateProgressBarWidth(p.Percent);
                _lblStatus.Text = p.Message;
                if (p.Stage == 1 || p.Stage == 2)
                {
                    _lblPct.Text = string.Format(CultureInfo.InvariantCulture, "{0:0.0}% ({1} / {2})",
                        p.Percent, ReleaseCatalog.FormatBytes(p.DoneBytes), ReleaseCatalog.FormatBytes(p.TotalBytes));
                }
                else
                {
                    _lblPct.Text = string.Format(CultureInfo.InvariantCulture, "{0:0}%", p.Percent);
                }
                if (p.Stage == 1 && p.SpeedBps > 0)
                {
                    string spd = ReleaseCatalog.FormatBytes((long)p.SpeedBps) + "/s";
                    long rem = Math.Max(0, p.TotalBytes - p.DoneBytes);
                    int etaSec = (int)Math.Min(359999, rem / p.SpeedBps);
                    TimeSpan ts = TimeSpan.FromSeconds(etaSec);
                    string etaText = ts.Hours > 0
                        ? string.Format(CultureInfo.InvariantCulture, "{0:00}:{1:00}:{2:00}", ts.Hours, ts.Minutes, ts.Seconds)
                        : string.Format(CultureInfo.InvariantCulture, "{0:00}:{1:00}", ts.Minutes, ts.Seconds);
                    _lblSpeed.Text = spd + " · " + I18n.F("eta_fmt", etaText);
                }
                else
                {
                    _lblSpeed.Text = "";
                }
                _lblRoutePill.Text = !string.IsNullOrEmpty(p.ActiveRoute)
                    ? I18n.F("route_pill", p.ActiveRoute, p.Workers)
                    : "";
            }));
        }

        public void SetThemeDark(bool dark)
        {
            _dark = dark;
            ApplyTheme();
            WindowsIntegration.ApplyTitlebarTheme(this, _dark);
        }

        public void SaveScreenshot(string pngPath)
        {
            UpdateLayout();
            int w = Math.Max(1, (int)Math.Round(_rootBorder.ActualWidth > 0 ? _rootBorder.ActualWidth : ActualWidth));
            int h = Math.Max(1, (int)Math.Round(_rootBorder.ActualHeight > 0 ? _rootBorder.ActualHeight : ActualHeight));
            var rtb = new System.Windows.Media.Imaging.RenderTargetBitmap(w, h, 96, 96, PixelFormats.Pbgra32);
            rtb.Render(_rootBorder);
            var encoder = new System.Windows.Media.Imaging.PngBitmapEncoder();
            encoder.Frames.Add(System.Windows.Media.Imaging.BitmapFrame.Create(rtb));
            using (var fs = new FileStream(pngPath, FileMode.Create, FileAccess.Write))
                encoder.Save(fs);
        }

        private void UpdateProgressBarWidth(double percent)
        {
            _lastPercent = Math.Max(0.0, Math.Min(100.0, percent));
            double trackW = _progressTrack.ActualWidth;
            if (trackW > 0) _progressFill.Width = trackW * (_lastPercent / 100.0);
        }
    }
}
