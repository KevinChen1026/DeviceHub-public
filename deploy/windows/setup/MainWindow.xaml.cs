// The setup app's pages. Layout and wording follow the installer screens on
// the DeviceHub design canvas (Setup*.dc.html).

using System;
using System.Diagnostics;
using System.Linq;
using System.Threading.Tasks;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Input;
using System.Windows.Media;
using System.Windows.Shapes;

namespace DeviceHubSetup
{
    public partial class MainWindow : Window
    {
        static readonly string[] InstallSteps = { "歡迎", "連線設定", "確認", "安裝", "完成" };
        static readonly string[] UpdateSteps = { "偵測到舊版", "更新", "完成" };
        static readonly string[] ReinstallSteps = { "沿用設定", "安裝", "完成" };
        const string ExpiredNote = "這台電腦原本的 Token 已經不能用（已在「設定」頁撤銷或已過期）。\n到 Dashboard 發行新的 Token，貼在下面；程式會一起更新。";

        // Install: a new computer. Update: this computer has saved settings to carry over, either
        // with the agent installed or (reinstalling) kept by an uninstall with 「保留設定」.
        bool updating;
        bool reinstalling;
        bool busy;
        // What this computer already had, and the device its saved token belongs to
        // (null when there was no install, the saved token no longer works, or it could not be checked).
        AgentSettings saved;
        DeviceInfo savedDevice;
        // Why the saved settings could not be checked (server unreachable): they are offered unverified.
        string savedProblem;

        string[] Steps => !updating ? InstallSteps : reinstalling ? ReinstallSteps : UpdateSteps;
        string Verb => updating && !reinstalling ? "更新" : "安裝";
        // What this run will install with; `device` is set once the server confirmed url + token.
        string url = "";
        string token = "";
        DeviceInfo device;
        // The note the connect page was opened with, so 上一步 from the ready page shows it again.
        string connectNote;
        // The plain-http address the person agreed to use (asked once per address and run).
        string httpAccepted;
        // How long the install waits for the first report (depends on the interval), in seconds.
        int waitSeconds = 30;

        public MainWindow(bool uninstall = false, bool snapshot = false)
        {
            InitializeComponent();
            SourceInitialized += (s, e) => RoundCorners();
            Mark.Child = Glyphs("DH", 9, "#0F1113", (FontFamily)FindResource("UiFont"), FontWeights.Bold);
            RailFoot.Text = $"DeviceHub Agent {Paths.Version}\nWindows 10 / 11 · 64 位元";
            if (snapshot) return;
            if (uninstall) ShowUninstall();
            else Loaded += async (s, e) => await DetectAsync();
        }

#if DEBUG
        /// <summary>Development only: render each page to PNG files, using a real server for the check states.</summary>
        public async Task SnapshotAsync(string dir, string serverUrl, string goodToken)
        {
            System.IO.Directory.CreateDirectory(dir);
            int n = 0;
            async Task Shot(string name)
            {
                System.IO.File.AppendAllText(System.IO.Path.Combine(dir, "log.txt"), $"{DateTime.Now:HH:mm:ss} {name}\r\n");
                await Task.Delay(400);
                UpdateLayout();
                var root = (FrameworkElement)((Window)this).Content;
                // 2x, like a 200% display, so details can be checked.
                var bitmap = new System.Windows.Media.Imaging.RenderTargetBitmap(
                    (int)root.ActualWidth * 2, (int)root.ActualHeight * 2, 192, 192, PixelFormats.Pbgra32);
                bitmap.Render(root);
                var png = new System.Windows.Media.Imaging.PngBitmapEncoder();
                png.Frames.Add(System.Windows.Media.Imaging.BitmapFrame.Create(bitmap));
                n++;
                using (var file = System.IO.File.Create(System.IO.Path.Combine(dir, n.ToString("00") + "-" + name + ".png")))
                    png.Save(file);
            }
            async Task Confirm(int waitMs)
            {
                var button = (Button)FootButtons.Children[FootButtons.Children.Count - 1];
                button.RaiseEvent(new RoutedEventArgs(System.Windows.Controls.Primitives.ButtonBase.ClickEvent));
                await Task.Delay(waitMs);
            }

            demo = true;
            // Install
            Rail(InstallSteps, 0); Page("DeviceHub Agent", "正在檢查這台電腦…"); await Shot("install-detecting");
            ShowWelcome(); await Shot("install-welcome");
            url = ""; token = ""; ShowConnect(null); await Shot("install-connect-empty");
            url = "http://10.255.255.1:8000"; token = goodToken; ShowConnect(null); await Confirm(50); await Shot("install-checking");
            await Task.Delay(11000); await Shot("install-unreachable");
            url = serverUrl; token = "dh_wrong_token"; ShowConnect(null); await Confirm(2000); await Shot("install-token-rejected");
            url = serverUrl; token = goodToken; ShowConnect(null); await Confirm(2000); await Shot("install-verified");
            var verifiedDevice = device;
            ShowReady(); await Shot("install-ready");
            demoStopAt = 3; await InstallAsync(); await Shot("install-progress");
            demoStopAt = -1; demoFailAt = 3; await InstallAsync(); await Shot("install-step-failed");
            demoFailAt = -1; SetBusy(false);
            ShowDone(DateTime.Now); await Shot("install-done");
            ShowNoHeartbeat(); await Shot("install-no-heartbeat");
            // Update
            updating = true;
            saved = new AgentSettings { Url = url, Token = token };
            verifiedDevice.SecondsSinceSeen = 12;
            savedDevice = verifiedDevice;
            ShowUpdate(); await Shot("update-detected");
            savedDevice = null; savedProblem = "連不到這個網址（10 秒內沒有回應）。這台電腦的 Tailscale 有開著並登入嗎？";
            ShowUpdate(); await Shot("update-unverified");
            reinstalling = true; ShowUpdate(); await Shot("reinstall-unverified");
            reinstalling = false; savedProblem = null; token = "";
            ShowConnect(ExpiredNote);
            await Shot("update-token-expired");
            // The real flow gets the device back from confirming the new token.
            device = verifiedDevice; token = goodToken;
            demoStopAt = 2; await InstallAsync(); await Shot("update-progress");
            demoStopAt = -1; SetBusy(false);
            ShowDone(DateTime.Now); await Shot("update-done");
            // Uninstall
            ShowUninstall(); await Shot("uninstall-confirm");
            await UninstallAsync(keepData: true); await Shot("uninstall-done");
        }

        /// <summary>
        /// Development only: click through every 上一步 / back path like a person would and
        /// write what each step showed to dir\backtest.txt. Ends with "PASS" or the first failure.
        /// </summary>
        public async Task BackTestAsync(string dir, string serverUrl, string goodToken)
        {
            System.IO.Directory.CreateDirectory(dir);
            var log = new System.Text.StringBuilder();
            string Heading() => (PageBody.Children.Count > 0 ? PageBody.Children[0] as TextBlock : null)?.Text ?? "(none)";
            string Buttons() => string.Join(" | ", FootButtons.Children.OfType<Button>().Select(b => $"{b.Content}{(b.IsEnabled ? "" : "(off)")}"));
            void Expect(string step, string heading, string buttons = null)
            {
                string line = $"{step}: [{Heading()}] {Buttons()}";
                log.AppendLine(line);
                if (Heading() != heading || (buttons != null && Buttons() != buttons))
                    throw new Exception($"{step}: expected [{heading}] {buttons}");
            }
            async Task Click(string label, int waitMs = 200)
            {
                var button = FootButtons.Children.OfType<Button>().First(b => (string)b.Content == label);
                if (!button.IsEnabled) throw new Exception($"button {label} is disabled");
                button.RaiseEvent(new RoutedEventArgs(System.Windows.Controls.Primitives.ButtonBase.ClickEvent));
                await Task.Delay(waitMs);
            }
            const string expired = ExpiredNote;
            try
            {
                // New install: welcome -> connect -> verify -> ready, then back twice.
                updating = false; saved = null; savedDevice = null; url = serverUrl; token = goodToken;
                ShowWelcome(); Expect("install welcome", "安裝 DeviceHub Agent");
                await Click("下一步"); Expect("install connect", "連線到 DeviceHub", "上一步 | 確認");
                await Click("確認", 2000); Expect("install verified", "連線到 DeviceHub", "上一步 | 下一步");
                await Click("下一步"); Expect("install ready", "準備安裝", "上一步 | 安裝");
                await Click("上一步"); Expect("ready -> back", "連線到 DeviceHub", "上一步 | 確認");
                await Click("確認", 2000); await Click("下一步"); Expect("confirm again", "準備安裝");
                await Click("上一步"); await Click("上一步"); Expect("connect -> back", "安裝 DeviceHub Agent");

                // Update with working saved settings: detour to a new token and back.
                updating = true;
                saved = new AgentSettings { Url = serverUrl, Token = goodToken };
                var check = await Server.CheckAsync(serverUrl, goodToken);
                savedDevice = check.Device;
                ShowUpdate(); Expect("update", "更新 DeviceHub Agent", "取消 | 更新");
                var link = ((TextBlock)PageBody.Children.OfType<TextBlock>().Last()).Inlines.OfType<System.Windows.Documents.Hyperlink>().First();
                link.RaiseEvent(new RoutedEventArgs(System.Windows.Documents.Hyperlink.ClickEvent)); await Task.Delay(200);
                Expect("other token", "連線到 DeviceHub", "上一步 | 確認(off)");
                await Click("上一步"); Expect("other token -> back", "更新 DeviceHub Agent", "取消 | 更新");
                if (token != goodToken || device == null) throw new Exception("update page lost the saved token or device");

                // Saved token revoked: paste a new one, go to ready, come back.
                saved = new AgentSettings { Url = serverUrl, Token = "dh_revoked" }; savedDevice = null; token = "";
                ShowConnect(expired); Expect("expired", "需要新的 Token", "取消 | 確認(off)");
                token = goodToken; ShowConnect(expired); await Click("確認", 2000); await Click("下一步");
                Expect("expired ready", "準備更新", "上一步 | 更新");
                await Click("上一步"); Expect("expired ready -> back", "需要新的 Token", "取消 | 確認");
                log.AppendLine("PASS");
            }
            catch (Exception ex)
            {
                log.AppendLine("FAIL " + ex);
            }
            System.IO.File.WriteAllText(System.IO.Path.Combine(dir, "backtest.txt"), log.ToString());
        }
#endif

        // ---------------------------------------------------------------- frame

        // From System32 only (the assembly-wide default in Core.cs, repeated here where it is used).
        [System.Runtime.InteropServices.DllImport("dwmapi.dll")]
        [System.Runtime.InteropServices.DefaultDllImportSearchPaths(System.Runtime.InteropServices.DllImportSearchPath.System32)]
        static extern int DwmSetWindowAttribute(IntPtr hwnd, int attribute, ref int value, int size);

        const int DWMWA_WINDOW_CORNER_PREFERENCE = 33;
        const int DWMWA_BORDER_COLOR = 34;
        const int DWMWCP_ROUND = 2;

        /// <summary>
        /// Windows 11 rounds the window (and draws its edge and shadow) for us. On Windows 10
        /// the call fails and the square window keeps the 1px edge from the XAML.
        /// </summary>
        void RoundCorners()
        {
            var hwnd = new System.Windows.Interop.WindowInteropHelper(this).Handle;
            int round = DWMWCP_ROUND;
            if (DwmSetWindowAttribute(hwnd, DWMWA_WINDOW_CORNER_PREFERENCE, ref round, sizeof(int)) != 0) return;
            int edge = 0x36302A;  // #2A3036 as COLORREF (0x00BBGGRR)
            DwmSetWindowAttribute(hwnd, DWMWA_BORDER_COLOR, ref edge, sizeof(int));
            BorderThickness = new Thickness(0);
        }

        void TitleBar_MouseLeftButtonDown(object sender, MouseButtonEventArgs e) => DragMove();

        void CloseButton_Click(object sender, RoutedEventArgs e) => Close();

        protected override void OnClosing(System.ComponentModel.CancelEventArgs e)
        {
            // Stopping half way through an install would leave it half done.
            if (busy) e.Cancel = true;
            base.OnClosing(e);
        }

        void SetBusy(bool value)
        {
            busy = value;
            CloseButton.IsEnabled = !value;
        }

        void Rail(string[] steps, int current)
        {
            RailColumn.Width = new GridLength(steps == null ? 0 : 188);
            RailBorder.Visibility = steps == null ? Visibility.Collapsed : Visibility.Visible;
            RailSteps.Children.Clear();
            if (steps == null) return;
            for (int i = 0; i < steps.Length; i++)
            {
                bool done = i < current, now = i == current;
                var dot = Circle(20, done ? "#3B5A45" : now ? "#9DB9E0" : "#2E343B", done ? "#1B2A21" : "#00000000",
                    done ? (UIElement)Tick("#8DD3A6", 10) : CenteredNumber(i + 1, now ? "#E7E9EC" : "#8A919A"));
                var row = new StackPanel { Orientation = Orientation.Horizontal };
                row.Children.Add(dot);
                row.Children.Add(new TextBlock
                {
                    Text = steps[i], Margin = new Thickness(10, 0, 0, 0), FontSize = 13, VerticalAlignment = VerticalAlignment.Center,
                    Foreground = Brush(now ? "#E7E9EC" : done ? "#A3AAB2" : "#8A919A"),
                    FontWeight = now ? FontWeights.SemiBold : FontWeights.Normal,
                });
                RailSteps.Children.Add(new Border
                {
                    Padding = new Thickness(8, 7, 8, 7), Margin = new Thickness(0, 0, 0, 4), CornerRadius = new CornerRadius(7),
                    Background = Brush(now ? "#1F242A" : "#00000000"), Child = row,
                });
            }
        }

        void Page(string title, string lead = null)
        {
            PageScroll.ScrollToTop();
            PageBody.Children.Clear();
            FootButtons.Children.Clear();
            FootNote.Text = "";
            if (title != null) PageBody.Children.Add(Heading(title));
            if (lead != null) PageBody.Children.Add(Text(lead, "#A3AAB2", 13, top: 6));
        }

        Button Foot(string label, Action click, string style = "Btn", bool enabled = true)
        {
            var button = new Button { Content = label, Style = (Style)FindResource(style), IsEnabled = enabled };
            if (click != null) button.Click += (s, e) => click();
            FootButtons.Children.Add(button);
            return button;
        }

        // ---------------------------------------------------------------- building blocks

        static SolidColorBrush Brush(string hex) => (SolidColorBrush)new BrushConverter().ConvertFromString(hex);

        static TextBlock Heading(string text) =>
            new TextBlock { Text = text, FontSize = 20, FontWeight = FontWeights.SemiBold, TextWrapping = TextWrapping.Wrap };

        static TextBlock Text(string text, string color = "#E7E9EC", double size = 13, double top = 0, bool mono = false)
        {
            var block = new TextBlock
            {
                Text = text, Foreground = Brush(color), FontSize = size, TextWrapping = TextWrapping.Wrap,
                Margin = new Thickness(0, top, 0, 0), LineHeight = size * 1.55,
                // Every line exactly LineHeight tall whatever the font, so mixed fonts line up.
                LineStackingStrategy = LineStackingStrategy.BlockLineHeight,
            };
            if (mono) block.FontFamily = (FontFamily)Application.Current.FindResource("MonoFont");
            return block;
        }

        /// <summary>
        /// A rounded box with a 1px edge. Drawn as two nested Borders (edge colour, then fill)
        /// rather than one Border with BorderBrush: WPF paints a single Border's background
        /// under the anti-aliased stroke, which leaves uneven, smudged rounded corners.
        /// </summary>
        static Border Box(string edge, string fill, double radius, Thickness padding, UIElement child, Thickness margin = default)
        {
            var inner = new Border
            {
                Background = Brush(fill), CornerRadius = new CornerRadius(Math.Max(0, radius - 1)),
                Padding = padding, Child = child,
            };
            return new Border
            {
                Background = Brush(edge), CornerRadius = new CornerRadius(radius), Padding = new Thickness(1),
                Margin = margin, Child = inner,
            };
        }

        /// <summary>Set a Box's edge colour (e.g. red for an error).</summary>
        static void SetEdge(Border box, string edge) => box.Background = Brush(edge);

        /// <summary>A circle with a 1px ring and something centred in it; vector ellipses stay round at any scale.</summary>
        static Grid Circle(double size, string ring, string fill, UIElement content)
        {
            var grid = new Grid { Width = size, Height = size, VerticalAlignment = VerticalAlignment.Center };
            grid.Children.Add(new Ellipse { Fill = Brush(fill), Stroke = Brush(ring), StrokeThickness = 1 });
            grid.Children.Add(content);
            return grid;
        }

        /// <summary>A step number centred in its circle: fixed line box, centred both ways.</summary>
        static UIElement CenteredNumber(int n, string color) =>
            Glyphs(n.ToString(), 11, color, (FontFamily)Application.Current.FindResource("UiFont"), FontWeights.Medium);

        /// <summary>
        /// Text as outlines, cropped to the ink itself. A TextBlock is centred by its line box
        /// (ascent and descent), so digits and capitals sit visibly off-centre in small circles
        /// and squares; outlines are centred by what is actually drawn.
        /// </summary>
        public static Path Glyphs(string text, double size, string color, FontFamily family, FontWeight weight)
        {
            var typeface = new Typeface(family, FontStyles.Normal, weight, FontStretches.Normal);
            var formatted = new FormattedText(text, System.Globalization.CultureInfo.InvariantCulture,
                FlowDirection.LeftToRight, typeface, size, Brushes.Black, 1.0);
            var geometry = formatted.BuildGeometry(new Point(0, 0));
            var bounds = geometry.Bounds;
            geometry.Transform = new TranslateTransform(-bounds.X, -bounds.Y);
            return new Path
            {
                Data = geometry, Fill = Brush(color), Width = bounds.Width, Height = bounds.Height,
                HorizontalAlignment = HorizontalAlignment.Center, VerticalAlignment = VerticalAlignment.Center,
                // Fractional placement: whole-pixel rounding would undo the exact centring.
                SnapsToDevicePixels = false, UseLayoutRounding = false,
            };
        }

        static Border Card(UIElement child, string border = "#262B31", string background = "#171A1E", double top = 16) =>
            Box(border, background, 10, new Thickness(16, 10, 16, 10), child, new Thickness(0, top, 0, 0));

        /// <summary>Two-column label/value rows separated by thin lines.</summary>
        static StackPanel Rows(params (string label, UIElement value)[] rows)
        {
            var panel = new StackPanel();
            for (int i = 0; i < rows.Length; i++)
            {
                var grid = new Grid { Margin = new Thickness(0, 4, 0, 4) };
                grid.ColumnDefinitions.Add(new ColumnDefinition { Width = new GridLength(118) });
                grid.ColumnDefinitions.Add(new ColumnDefinition());
                var label = Text(rows[i].label, "#8A919A");
                label.VerticalAlignment = VerticalAlignment.Center;
                if (rows[i].value is FrameworkElement value) value.VerticalAlignment = VerticalAlignment.Center;
                grid.Children.Add(label);
                Grid.SetColumn((UIElement)rows[i].value, 1);
                grid.Children.Add(rows[i].value);
                if (i > 0) panel.Children.Add(new Border { Height = 1, Background = Brush("#22262B") });
                panel.Children.Add(grid);
            }
            return panel;
        }

        static (string, UIElement) Row(string label, string value, bool mono = false, string color = "#E7E9EC") =>
            (label, Text(value, color, 13, mono: mono));

        static Path Tick(string color, double size) => new Path
        {
            Data = Geometry.Parse("M1,5.5 L4.5,9 L11,2"), Stroke = Brush(color), StrokeThickness = 2,
            StrokeStartLineCap = PenLineCap.Round, StrokeEndLineCap = PenLineCap.Round, StrokeLineJoin = PenLineJoin.Round,
            Width = size + 2, Height = size, Stretch = Stretch.Uniform, VerticalAlignment = VerticalAlignment.Center,
            HorizontalAlignment = HorizontalAlignment.Center,
        };

        static Path Cross(string color) => new Path
        {
            Data = Geometry.Parse("M0,0 L9,9 M9,0 L0,9"), Stroke = Brush(color), StrokeThickness = 2,
            StrokeStartLineCap = PenLineCap.Round, StrokeEndLineCap = PenLineCap.Round, Width = 9, Height = 9,
            VerticalAlignment = VerticalAlignment.Center, HorizontalAlignment = HorizontalAlignment.Center,
        };

        static Border Banner(string text, bool warn) =>
            Box(warn ? "#4A3B1E" : "#2B3A52", warn ? "#221D14" : "#161B24", 8, new Thickness(12, 9, 12, 9),
                Text(text, warn ? "#EBD3A2" : "#C3D2EA", 12.5), new Thickness(0, 14, 0, 0));

        /// <summary>One line of a progress checklist.</summary>
        class CheckLine
        {
            readonly ContentControl icon = new ContentControl { Width = 16, Height = 16 };
            readonly TextBlock label;
            readonly TextBlock detail;
            public readonly Grid Element = new Grid { Margin = new Thickness(0, 6, 0, 6) };

            public CheckLine(string text)
            {
                Element.ColumnDefinitions.Add(new ColumnDefinition { Width = new GridLength(26) });
                Element.ColumnDefinitions.Add(new ColumnDefinition());
                Element.ColumnDefinitions.Add(new ColumnDefinition { Width = GridLength.Auto });
                label = Text(text, "#6E757D");
                detail = Text("", "#8A919A", 12);
                detail.TextAlignment = TextAlignment.Right;
                Grid.SetColumn(label, 1);
                Grid.SetColumn(detail, 2);
                Element.Children.Add(icon);
                Element.Children.Add(label);
                Element.Children.Add(detail);
                Pending();
            }

            public void Pending(string note = "")
            {
                icon.Content = new Ellipse { Width = 13, Height = 13, Stroke = Brush("#3A414A"), StrokeDashArray = new DoubleCollection { 2, 2 } };
                label.Foreground = Brush("#6E757D");
                detail.Text = note;
            }

            public void Running(string note = "")
            {
                var ring = new Ellipse
                {
                    Width = 13, Height = 13, StrokeThickness = 2,
                    Stroke = new LinearGradientBrush(Color.FromRgb(0x9D, 0xB9, 0xE0), Color.FromRgb(0x2E, 0x34, 0x3B), 90),
                    RenderTransformOrigin = new Point(0.5, 0.5), RenderTransform = new RotateTransform(),
                };
                var spin = new System.Windows.Media.Animation.DoubleAnimation(0, 360, TimeSpan.FromSeconds(0.9))
                {
                    RepeatBehavior = System.Windows.Media.Animation.RepeatBehavior.Forever,
                };
                ring.RenderTransform.BeginAnimation(RotateTransform.AngleProperty, spin);
                icon.Content = ring;
                label.Foreground = Brush("#E7E9EC");
                detail.Text = note;
            }

            public void Done(string note = "") { icon.Content = Tick("#8DD3A6", 11); label.Foreground = Brush("#E7E9EC"); detail.Text = note; }

            public void Skipped(string note) { icon.Content = new Rectangle { Width = 10, Height = 2, Fill = Brush("#6E757D") }; label.Foreground = Brush("#A3AAB2"); detail.Text = note; }

            public void Failed(string note) { icon.Content = Cross("#F2A396"); label.Foreground = Brush("#E7E9EC"); detail.Text = note; }
        }

        /// <summary>Label above a dark input box, with a message line under it.</summary>
        class Field
        {
            public readonly StackPanel Element = new StackPanel { Margin = new Thickness(0, 16, 0, 0) };
            public readonly Border Box;
            public readonly TextBlock Message;

            public Field(string label, string hint, UIElement input, UIElement trailing = null)
            {
                var head = new DockPanel();
                var right = Text(hint, "#A3AAB2", 12);
                DockPanel.SetDock(right, Dock.Right);
                head.Children.Add(right);
                head.Children.Add(Text(label, "#A3AAB2", 12));
                Element.Children.Add(head);

                var inner = new DockPanel();
                if (trailing != null) { DockPanel.SetDock(trailing, Dock.Right); inner.Children.Add(trailing); }
                inner.Children.Add(input);
                Box = Box("#2A3036", "#0B0D0F", 8, new Thickness(10, 0, 4, 0), inner, new Thickness(0, 6, 0, 0));
                Box.Height = 38;
                Element.Children.Add(Box);
                Message = Text("", "#F2A396", 12, top: 6);
                Message.Visibility = Visibility.Collapsed;
                Element.Children.Add(Message);
            }

            public void State(string kind, string message = null)
            {
                SetEdge(Box, kind == "err" ? "#7A4A3A" : kind == "ok" ? "#3B5A45" : "#2A3036");
                Message.Text = message ?? "";
                Message.Visibility = string.IsNullOrEmpty(message) ? Visibility.Collapsed : Visibility.Visible;
            }
        }

        // ---------------------------------------------------------------- start

        async Task DetectAsync()
        {
            Rail(InstallSteps, 0);
            Page("DeviceHub Agent", "正在檢查這台電腦…");
            // Settings in a folder another account could have made or written are not used at all.
            string problem = await Task.Run(() => DataFolder.Problem());
            if (problem != null)
            {
                ShowUnsafeFolder(problem);
                return;
            }
            saved = AgentSettings.Load();
            if (saved == null || string.IsNullOrEmpty(saved.Url) || string.IsNullOrEmpty(saved.Token))
            {
                ShowWelcome();
                return;
            }

            // Installed: an update. Not installed but settings kept by 「保留設定」: a reinstall
            // that carries them over the same way.
            updating = true;
            reinstalling = !Installed.Exists;
            await CheckSavedAsync();
        }

        /// <summary>Ask the server about the saved URL and token, then show what fits.</summary>
        async Task CheckSavedAsync()
        {
            Rail(Steps, 0);
            Page(reinstalling ? "重新安裝 DeviceHub Agent" : "更新 DeviceHub Agent", "正在向伺服器確認這台電腦原本的設定…");
            url = saved.Url;
            token = saved.Token;
            var check = await Server.CheckAsync(saved.Url, saved.Token);
            savedDevice = check.Ok ? check.Device : null;
            savedProblem = null;
            if (check.Ok)
            {
                ShowUpdate();
            }
            else if (check.TokenRejected)
            {
                // Only DeviceHub's own 401 means the token itself is no good.
                token = "";
                ShowConnect(ExpiredNote);
            }
            else
            {
                // Server unreachable, not answering properly, or refusing reports from this device
                // for now (403, e.g. disabled): the token is probably still fine, keep it.
                savedProblem = check.ServerOk ? check.TokenProblem : check.ServerProblem;
                ShowUpdate();
            }
        }

        void ShowUnsafeFolder(string problem)
        {
            Rail(InstallSteps, 0);
            Page("設定資料夾不安全", "安裝程式沒有變更這台電腦上的任何東西。");
            PageBody.Children.Add(Banner(problem, warn: true));
            Foot("關閉", Close, "BtnPrimary").Focus();
        }

        // ---------------------------------------------------------------- pages: install

        void ShowWelcome()
        {
            updating = false;
            reinstalling = false;
            Rail(InstallSteps, 0);
            Page("安裝 DeviceHub Agent", "Agent 會在這台電腦背景執行，每 15 秒把 CPU、記憶體、磁碟和網路狀態回報給你的 DeviceHub 伺服器。");
            PageBody.Children.Add(Card(Rows(
                Row("開始前準備", "在 Dashboard 的「設定」新增這台設備，\n並發行一個 Agent Token"),
                Row("需要", "這台電腦已連上 Tailscale，連得到 Pi 上的 DeviceHub"),
                Row("執行方式", "開機時自動啟動，不需要登入，不會出現視窗"),
                Row("不需要", "Python 或其他套件，程式都包含在安裝檔裡"))));
            Foot("取消", Close);
            Foot("下一步", () => ShowConnect(null), "BtnPrimary").Focus();
        }

        void ShowConnect(string note)
        {
            device = null;
            connectNote = note;
            Rail(Steps, updating ? 0 : 1);
            Page(updating && note != null ? "需要新的 Token" : "連線到 DeviceHub");
            if (note != null) PageBody.Children.Add(Banner(note, warn: true));
            else PageBody.Children.Add(Text("貼上 Dashboard「設定」頁顯示的網址和 Token。按「確認」時會先向伺服器確認，沒問題才會繼續。", "#A3AAB2", 13, top: 6));

            var urlBox = new TextBox { Text = url };
            var urlField = new Field("伺服器網址", "你開 Dashboard 用的網址", urlBox);

            var hidden = new PasswordBox
            {
                // What was typed before (coming back from the ready page); empty the first time.
                Password = token, PasswordChar = '•',
                FontFamily = (FontFamily)FindResource("MonoFont"),
            };
            var shown = new TextBox { Visibility = Visibility.Collapsed };
            var eye = new Button { Content = "顯示", Style = (Style)FindResource("BtnPlain"), Margin = new Thickness(0) };
            var tokenInputs = new Grid();
            tokenInputs.Children.Add(hidden);
            tokenInputs.Children.Add(shown);
            var tokenField = new Field("Agent Token", "Dashboard「設定 → Agent Token」發行，只顯示一次", tokenInputs, eye);
            Func<string> tokenText = () => (shown.Visibility == Visibility.Visible ? shown.Text : hidden.Password).Trim();
            // Set while 顯示／隱藏 copies the token from one box to the other: the same token, so
            // a confirmed check stays confirmed.
            bool toggling = false;
            eye.Click += (s, e) =>
            {
                bool show = shown.Visibility != Visibility.Visible;
                toggling = true;
                try { if (show) shown.Text = hidden.Password; else hidden.Password = shown.Text; }
                finally { toggling = false; }
                shown.Visibility = show ? Visibility.Visible : Visibility.Collapsed;
                hidden.Visibility = show ? Visibility.Collapsed : Visibility.Visible;
                eye.Content = show ? "隱藏" : "顯示";
            };

            // Under the URL box: what the address was shortened to, and the plain-http warning.
            var urlNote = Text("", "#EBD3A2", 12, top: 6);
            urlNote.Visibility = Visibility.Collapsed;
            urlField.Element.Children.Add(urlNote);
            Action<string> showUrlNote = changed =>
            {
                string http = Server.IsPlainHttp(urlBox.Text)
                    ? "http:// 不加密：Token 和回報內容會以明文經過網路。請盡量用 https:// 網址。" : null;
                string text = string.Join("\n", new[] { changed, http }.Where(t => t != null));
                urlNote.Text = text;
                urlNote.Visibility = text.Length > 0 ? Visibility.Visible : Visibility.Collapsed;
            };
            showUrlNote(null);

            PageBody.Children.Add(urlField.Element);
            PageBody.Children.Add(tokenField.Element);

            var serverLine = new CheckLine("連到伺服器");
            var tokenLine = new CheckLine("確認 Token");
            var checklist = new StackPanel();
            checklist.Children.Add(serverLine.Element);
            checklist.Children.Add(tokenLine.Element);
            var checkCard = Card(checklist);
            checkCard.Visibility = Visibility.Collapsed;
            PageBody.Children.Add(checkCard);

            var verified = new ContentControl();
            PageBody.Children.Add(verified);

            FootNote.Text = "可以用 Ctrl+V 或右鍵貼上";
            Button back = null;
            // Back goes to the page this one was reached from: the welcome page on a new
            // install, the update page when the saved settings still work or could not be
            // checked. Otherwise this is the first page, so there is only 取消.
            if (!updating) back = Foot("上一步", ShowWelcome);
            else if (savedDevice != null || savedProblem != null) back = Foot("上一步", ShowUpdate);
            else Foot("取消", Close);
            var confirm = Foot("確認", null, "BtnPrimary");

            Action refresh = () =>
            {
                // Any edit after a check starts over.
                if (device != null || checkCard.Visibility == Visibility.Visible)
                {
                    device = null;
                    verified.Content = null;
                    checkCard.Visibility = Visibility.Collapsed;
                    urlField.State("");
                    tokenField.State("");
                    confirm.Content = "確認";
                }
                confirm.IsEnabled = urlBox.Text.Trim().Length > 0 && tokenText().Length > 0;
            };
            urlBox.TextChanged += (s, e) => { refresh(); showUrlNote(null); };
            hidden.PasswordChanged += (s, e) => { if (!toggling) refresh(); };
            shown.TextChanged += (s, e) => { if (!toggling) refresh(); };
            confirm.IsEnabled = urlBox.Text.Trim().Length > 0 && tokenText().Length > 0;

            confirm.Click += async (s, e) =>
            {
                if (device != null)
                {
                    ShowReady();
                    return;
                }
                string typed = urlBox.Text.Trim();
                url = Server.Normalize(typed);
                if (url != typed)
                {
                    // Show what is actually used (fires TextChanged, which resets the note first).
                    urlBox.Text = url;
                    // A trailing slash or upper-case host name is not worth a note.
                    if (!string.Equals(url, typed.TrimEnd('/'), StringComparison.OrdinalIgnoreCase))
                        showUrlNote(typed.IndexOf("://", StringComparison.Ordinal) < 0
                            ? $"已改成 {url}（沒寫 http:// 或 https:// 時用 https://）。"
                            : $"已改成 {url}：只需要到主機名稱和連接埠，後面的路徑已去掉。");
                }
                // Plain http works (e.g. a LAN test server), but only when asked for explicitly.
                if (Server.IsPlainHttp(url) && !demo && url != httpAccepted && MessageBox.Show(this,
                        $"{url} 使用 http://，連線沒有加密。\n\n" +
                        "Agent Token 和每次回報的內容會以明文經過網路，同一個網路上的其他人可能看到 Token 並冒用它。" +
                        "只建議在自己的區網測試時使用；平常請用 https:// 網址（例如 Tailscale 的 https://pi5.xxxx.ts.net）。\n\n" +
                        "仍要使用 http:// 嗎？",
                        "未加密的連線", MessageBoxButton.YesNo, MessageBoxImage.Warning, MessageBoxResult.No) != MessageBoxResult.Yes)
                {
                    urlBox.Focus();
                    return;
                }
                if (Server.IsPlainHttp(url)) httpAccepted = url;
                token = tokenText();
                SetBusy(true);
                confirm.IsEnabled = false;
                confirm.Content = "確認中…";
                if (back != null) back.IsEnabled = false;
                checkCard.Visibility = Visibility.Visible;
                serverLine.Running();
                tokenLine.Pending();

                var result = await Server.CheckAsync(url, token);

                SetBusy(false);
                if (back != null) back.IsEnabled = true;
                confirm.Content = "確認";
                confirm.IsEnabled = true;
                if (!result.ServerOk)
                {
                    serverLine.Failed("連不上");
                    tokenLine.Pending("等伺服器連上後檢查");
                    urlField.State("err", result.ServerProblem);
                    tokenField.State("");
                    return;
                }
                serverLine.Done($"{result.ServerMs} ms");
                urlField.State("ok");
                if (result.Device == null)
                {
                    tokenLine.Failed("不接受");
                    tokenField.State("err", result.TokenProblem);
                    return;
                }
                tokenLine.Done();
                tokenField.State("ok");
                device = result.Device;
                checkCard.Visibility = Visibility.Collapsed;
                verified.Content = DeviceCard(device);
                confirm.Content = "下一步";
                confirm.Focus();
            };
            (url.Length == 0 ? (Control)urlBox : note != null ? hidden : (Control)hidden).Focus();
        }

        // The interval this run writes: the saved one (already checked by AgentSettings.Load) or the default.
        string PlannedInterval => saved?.Interval ?? "15";

        /// <summary>The 伺服器 row; a plain-http address is marked as unencrypted.</summary>
        static (string, UIElement) ServerRow(string address) =>
            Server.IsPlainHttp(address) ? Row("伺服器", address + "（http，未加密）", mono: true, color: "#EBD3A2")
                                        : Row("伺服器", address, mono: true);

        static UIElement DeviceCard(DeviceInfo d)
        {
            string type = d.Type == "desktop" ? "桌機" : d.Type == "laptop" ? "筆電" : d.Type == "raspberry_pi" ? "Raspberry Pi" : d.Type;
            string where = d.Location == "remote" ? "外地（經 Tailscale）" : d.Location == "home" ? "家中（與 Pi 同區網）" : null;
            var panel = new StackPanel();
            panel.Children.Add(Text("這個 Token 屬於", "#8DD3A6", 12));
            panel.Children.Add(new TextBlock { Text = d.Name, FontSize = 16, FontWeight = FontWeights.SemiBold, TextWrapping = TextWrapping.Wrap });
            panel.Children.Add(Text(string.Join(" · ", new[] { type, where, $"協定 {d.Protocol}" }), "#A3AAB2", 12));
            var outer = new StackPanel();
            outer.Children.Add(Card(panel, "#2C4A36", "#151C17"));
            outer.Children.Add(Text("不是這台？回 Dashboard 換另一台設備的 Token。", "#8A919A", 12, top: 10));
            return outer;
        }

        void ShowReady()
        {
            Rail(Steps, updating ? 0 : 2);
            Page("準備" + Verb, "確認下面的內容，按「" + Verb + "」開始。");
            PageBody.Children.Add(Card(Rows(
                Row("設備", device.Name),
                ServerRow(url),
                Row("程式", Paths.AppDir, mono: true),
                Row("設定與記錄", Paths.DataDir, mono: true),
                Row("啟動方式", "開機時以 SYSTEM 執行，不需登入；停止後自動重啟"),
                Row("回報間隔", PlannedInterval + " 秒"))));
            PageBody.Children.Add(Text("Token 只存在這台電腦的 agent.env，只有系統管理員能讀取。", "#8A919A", 12, top: 12));
            Foot("上一步", () => ShowConnect(connectNote));
            Foot(Verb, () => _ = InstallAsync(), "BtnPrimary").Focus();
        }

        // ---------------------------------------------------------------- pages: update

        void ShowUpdate()
        {
            updating = true;
            // Updating keeps what this computer has: put the saved settings back, also after
            // a detour through 「改用其他伺服器或 Token」 that was abandoned with 上一步.
            url = saved.Url;
            token = saved.Token;
            device = savedDevice;
            bool verified = device != null;
            Rail(Steps, 0);
            Page(reinstalling ? "重新安裝 DeviceHub Agent" : "更新 DeviceHub Agent",
                reinstalling ? "這台電腦保留了上次解除安裝時的設定，會沿用原本的伺服器網址和 Token，不用再貼一次。"
                             : "這台電腦已經裝過 Agent。更新只會換掉程式，伺服器網址和 Token 照舊沿用。");
            if (!verified)
                PageBody.Children.Add(Banner(
                    $"目前無法向伺服器確認原本的設定：{savedProblem}\n" +
                    "伺服器暫時連不到時，原本的 Token 通常仍然有效，不需要重新發行。可以等連線恢復後按「重試」，" +
                    $"或直接沿用原本的設定{Verb}（未經確認）。", warn: true));

            var deviceText = new TextBlock { FontSize = 13, TextWrapping = TextWrapping.Wrap };
            var rows = new System.Collections.Generic.List<(string, UIElement)>
            {
                reinstalling ? Row("版本", Paths.Version, mono: true)
                             : Row("版本", $"{Installed.Version ?? "舊版（PowerShell 安裝）"} → {Paths.Version}", mono: true),
                ("設備", deviceText),
                ServerRow(url),
            };
            // Only when the saved interval had to be changed (it is otherwise carried over silently).
            if (saved.IntervalNote != null)
                rows.Add(Row("回報間隔", saved.IntervalNote, color: "#EBD3A2"));
            if (verified)
            {
                deviceText.Inlines.Add(device.Name);
                deviceText.Inlines.Add(new System.Windows.Documents.Run(" · Token 有效") { Foreground = Brush("#8DD3A6"), FontSize = 12 });
                string seen = device.SecondsSinceSeen == null ? "尚未回報"
                    : device.SecondsSinceSeen < 90 ? $"{device.SecondsSinceSeen:0} 秒前"
                    : device.SecondsSinceSeen < 5400 ? $"{device.SecondsSinceSeen / 60:0} 分鐘前" : $"{device.SecondsSinceSeen / 3600:0} 小時前";
                rows.Add(Row("最後回報", seen));
            }
            else
            {
                deviceText.Inlines.Add(new System.Windows.Documents.Run("未確認，沿用原本的 Token") { Foreground = Brush("#EBD3A2") });
            }
            PageBody.Children.Add(Card(Rows(rows.ToArray())));

            var change = new TextBlock { Margin = new Thickness(0, 12, 0, 0), FontSize = 12 };
            if (!reinstalling)
                change.Inlines.Add(new System.Windows.Documents.Run("更新時 Agent 會暫停約 10 秒，Dashboard 不會把它判成離線。 ") { Foreground = Brush("#8A919A") });
            var link = new System.Windows.Documents.Hyperlink(new System.Windows.Documents.Run("改用其他伺服器或 Token")) { Foreground = Brush("#C9D3DE") };
            link.Click += (s, e) => { token = ""; ShowConnect(null); };
            change.Inlines.Add(link);
            PageBody.Children.Add(change);
            Foot("取消", Close);
            if (verified)
            {
                Foot(Verb, () => _ = InstallAsync(), "BtnPrimary").Focus();
            }
            else
            {
                Foot($"沿用原設定{Verb}", () => _ = InstallAsync());
                Foot("重試", () => _ = CheckSavedAsync(), "BtnPrimary").Focus();
            }
        }

        // ---------------------------------------------------------------- install

        // Snapshot mode: steps do nothing; stop (still running) or fail at that step.
        int demoStopAt = -1;
        int demoFailAt = -1;
        bool demo;

        Task Work(Action action, int step)
        {
            if (!demo) return Task.Run(action);
            if (step == demoFailAt) throw new InvalidOperationException("建立開機排程工作失敗：存取被拒。");
            return Task.CompletedTask;
        }

        async Task InstallAsync()
        {
            Rail(Steps, updating ? 1 : 3);
            Page("正在" + Verb);
            var bar = new ProgressBar { Height = 6, Margin = new Thickness(0, 16, 0, 0), Maximum = 6, Foreground = Brush("#9DB9E0"), Background = Brush("#22262B"), BorderThickness = new Thickness(0) };
            var status = Text("", "#8A919A", 12, top: 8);
            PageBody.Children.Add(bar);
            PageBody.Children.Add(status);

            var stop = new CheckLine("停止舊版 Agent");
            var copy = new CheckLine("複製程式檔案");
            var write = new CheckLine("寫入設定並限制讀取權限");
            var task = new CheckLine("建立開機排程工作");
            var start = new CheckLine("啟動 Agent");
            var settings = new AgentSettings { Url = url, Token = token, Interval = PlannedInterval };
            waitSeconds = (int)Agent.FirstReportTimeout(settings).TotalSeconds;
            var wait = new CheckLine("等待伺服器收到第一次回報");
            wait.Pending($"最多 {waitSeconds} 秒");
            var list = new StackPanel();
            foreach (var line in new[] { stop, copy, write, task, start, wait }) list.Children.Add(line.Element);
            PageBody.Children.Add(Card(list));
            var cancel = Foot("取消", null, enabled: false);

            SetBusy(true);
            CheckLine current = stop;
            try
            {
                status.Text = "停止舊版 Agent…"; stop.Running();
                bool existed = demo ? false : await Task.Run(() => Agent.Stop());
                if (existed) stop.Done(); else stop.Skipped("沒有舊版，略過");
                bar.Value = 1;

                current = copy; status.Text = "複製程式檔案…"; copy.Running();
                if (demoStopAt == 1) return;
                // Lock down ProgramData\DeviceHub first: the engine also works in it (removes the
                // old PowerShell install's folders), and nothing may land there with loose permissions.
                await Work(() => { DataFolder.Secure(); Agent.CopyFiles(); }, 1);
                copy.Done(); bar.Value = 2;

                current = write; status.Text = "寫入設定…"; write.Running();
                if (demoStopAt == 2) return;
                await Work(() => settings.Save(), 2);
                write.Done(); bar.Value = 3;

                current = task; status.Text = "建立開機排程工作…"; task.Running();
                if (demoStopAt == 3) return;
                await Work(() => Agent.CreateTask(), 3);
                task.Done(); bar.Value = 4;

                current = start; status.Text = "啟動 Agent…"; start.Running();
                var startedAt = DateTime.Now;
                if (demoStopAt == 4) return;
                await Work(() => Agent.Start(), 4);
                start.Done(); bar.Value = 5;

                current = wait; status.Text = "等待伺服器收到第一次回報…"; wait.Running($"最多 {waitSeconds} 秒");
                if (demoStopAt == 5) return;
                var reported = await Agent.WaitForHeartbeatAsync(settings, startedAt, TimeSpan.FromSeconds(waitSeconds));
                SetBusy(false);
                // Also fills in the device when the saved settings were used unverified.
                if (reported != null) { device = reported; wait.Done(); bar.Value = 6; ShowDone(DateTime.Now); }
                else ShowNoHeartbeat();
            }
            catch (Exception ex)
            {
                // Stop turned the old agent's task off; it must not stay off if this run ends here.
                if (!demo) await Task.Run(() => Agent.Enable());
                SetBusy(false);
                current.Failed("失敗");
                status.Text = ex.Message;
                status.Foreground = Brush("#F2A396");
                FootButtons.Children.Clear();
                Foot("關閉", Close);
                Foot("再試一次", () => _ = InstallAsync(), "BtnPrimary");
            }
            cancel.IsEnabled = false;
        }

        void ShowDone(DateTime at)
        {
            Rail(Steps, updating ? 2 : 4);
            Page(null);
            PageBody.Children.Add(Outcome(true, $"{device.Name} 已開始回報", $"伺服器在 {at:HH:mm:ss} 收到第一次心跳。"));
            PageBody.Children.Add(Card(Rows(
                Row("狀態", "在線", color: "#8DD3A6"),
                Row("之後", "每次開機自動執行，不需要登入，也不用再開這個程式"),
                Row("解除安裝", "Windows 設定 → 應用程式 → DeviceHub Agent"))));
            PageBody.Children.Add(Banner("Tailscale 要開啟「Run unattended」，登入前才連得到 Pi；不然這台電腦要等有人登入後才會出現在線上。", warn: false));
            Foot("開啟 Dashboard", OpenDashboard);
            Foot("完成", Close, "BtnPrimary").Focus();
        }

        void ShowNoHeartbeat(string problem = null)
        {
            Rail(Steps, updating ? 2 : 4);
            Page(null);
            PageBody.Children.Add(Outcome(false, "已安裝，但沒有收到回報",
                problem == null
                    ? $"Agent 有啟動，{waitSeconds} 秒內伺服器沒有收到心跳。程式和設定都已裝好，問題排除後會自動開始回報。"
                    : $"重新啟動 Agent 失敗：{problem}"));
            var head = new DockPanel { Margin = new Thickness(0, 16, 0, 0) };
            var path = Text(Paths.LogFile, "#A3AAB2", 12, mono: true);
            DockPanel.SetDock(path, Dock.Right);
            head.Children.Add(path);
            head.Children.Add(Text("記錄檔最後幾行", "#A3AAB2", 12));
            PageBody.Children.Add(head);
            PageBody.Children.Add(Box("#22262B", "#0B0D0F", 8, new Thickness(12, 10, 12, 10),
                new TextBlock
                {
                    // "2026-11-14 16:37:05,112 ERROR ..." -> "16:37:05 ERROR ..."
                    Text = System.Text.RegularExpressions.Regex.Replace(
                        Agent.LogTail(4), @"(?m)^\d{4}-\d\d-\d\d (\d\d:\d\d:\d\d),\d+", "$1"),
                    FontFamily = (FontFamily)FindResource("MonoFont"), FontSize = 11.5,
                    Foreground = Brush("#A3AAB2"), TextWrapping = TextWrapping.Wrap, LineHeight = 18,
                },
                new Thickness(0, 6, 0, 0)));
            string log = Agent.LogTail(4);
            string hint = log.Contains("rejected the agent token")
                ? "伺服器拒絕了 Token：可能已在「設定」頁撤銷。發行新的 Token，再執行一次安裝程式貼上。"
                : log.Contains("Timeout") || log.Contains("cannot reach")
                    ? "連線逾時通常是 Tailscale 斷線，或防火牆擋住了這台電腦的對外連線。"
                    : "可以查看完整的記錄檔；排除問題後按「再試一次」，Agent 會重新啟動並立刻回報。";
            PageBody.Children.Add(Text(hint, "#8A919A", 12, top: 12));
            Foot("查看記錄檔", () => ShowLog(problem));
            var retry = Foot("再試一次", null);
            retry.Click += (s, e) => _ = RetryHeartbeatAsync(retry);
            Foot("關閉", Close, "BtnPrimary");
        }

        /// <summary>
        /// Restart the agent, so one that is waiting out a long retry delay reports right away,
        /// then wait for its report again.
        /// </summary>
        async Task RetryHeartbeatAsync(Button retry)
        {
            foreach (Button b in FootButtons.Children) b.IsEnabled = false;
            retry.Content = "重新啟動 Agent…";
            SetBusy(true);
            var since = DateTime.Now;
            DeviceInfo reported = null;
            // Started with `_ =`: an exception would vanish and leave the window busy for good.
            try
            {
                try
                {
                    await Task.Run(() => Agent.Restart());
                }
                catch (Exception ex)
                {
                    ShowNoHeartbeat(ex.Message);
                    return;
                }
                retry.Content = $"等待回報（最多 {waitSeconds} 秒）…";
                reported = await Agent.WaitForHeartbeatAsync(new AgentSettings { Url = url, Token = token }, since,
                    TimeSpan.FromSeconds(waitSeconds));
            }
            catch (Exception)
            {
                // Could not tell whether it reported: the same page as no report.
                reported = null;
            }
            finally
            {
                SetBusy(false);
            }
            if (reported != null) { device = reported; ShowDone(DateTime.Now); } else ShowNoHeartbeat();
        }

        /// <summary>
        /// The agent's log, read-only inside this window. Not opened in Notepad: this app runs
        /// elevated, so Notepad would too (with an administrator's Open dialog), and an editor
        /// started without elevation cannot read the file (SYSTEM and Administrators only).
        /// </summary>
        void ShowLog(string problem)
        {
            Page("Agent 記錄檔");
            PageBody.Children.Add(Text(Paths.LogFile + "（最後 500 行）", "#8A919A", 12, top: 4, mono: true));
            var view = new TextBox
            {
                IsReadOnly = true, IsReadOnlyCaretVisible = true, TextWrapping = TextWrapping.NoWrap, FontSize = 11.5,
                VerticalContentAlignment = VerticalAlignment.Top, Foreground = Brush("#A3AAB2"),
                HorizontalScrollBarVisibility = ScrollBarVisibility.Auto, VerticalScrollBarVisibility = ScrollBarVisibility.Auto,
            };
            Action load = () =>
            {
                view.Text = Agent.LogTail(500);
                view.CaretIndex = view.Text.Length;
                view.ScrollToEnd();
            };
            load();
            // Scrolling needs the laid-out control; the first time, wait until it is.
            view.Loaded += (s, e) => view.ScrollToEnd();
            var box = Box("#22262B", "#0B0D0F", 8, new Thickness(8, 6, 4, 6), view, new Thickness(0, 8, 0, 0));
            box.Height = 286;
            PageBody.Children.Add(box);
            FootNote.Text = "可以選取並複製內容";
            Foot("重新整理", load);
            Foot("返回", () => ShowNoHeartbeat(problem), "BtnPrimary").Focus();
        }

        static UIElement Outcome(bool ok, string title, string lead)
        {
            // The badge sits centred against the title and lead beside it.
            var badge = Circle(40, ok ? "#3B5A45" : "#4A3B1E", ok ? "#1B2A21" : "#221D14",
                ok ? (UIElement)Tick("#8DD3A6", 16)
                    : new Path
                    {
                        // An exclamation mark drawn as lines, so it is centred exactly (glyphs sit on a baseline).
                        Data = Geometry.Parse("M0,0 L0,9 M0,14 L0,14.5"), Stroke = Brush("#E2B04A"), StrokeThickness = 2.4,
                        StrokeStartLineCap = PenLineCap.Round, StrokeEndLineCap = PenLineCap.Round,
                        HorizontalAlignment = HorizontalAlignment.Center, VerticalAlignment = VerticalAlignment.Center,
                    });
            var text = new StackPanel { Margin = new Thickness(12, 0, 0, 0), VerticalAlignment = VerticalAlignment.Center };
            text.Children.Add(Heading(title));
            text.Children.Add(Text(lead, "#A3AAB2", 13, top: 2));
            var grid = new Grid();
            grid.ColumnDefinitions.Add(new ColumnDefinition { Width = GridLength.Auto });
            grid.ColumnDefinitions.Add(new ColumnDefinition());
            Grid.SetColumn(text, 1);
            grid.Children.Add(badge);
            grid.Children.Add(text);
            return grid;
        }

        void OpenDashboard()
        {
            // Through Explorer, so the browser does not start with this app's administrator rights.
            try { Process.Start(Paths.Explorer, url); } catch { }
        }

        // ---------------------------------------------------------------- uninstall

        void ShowUninstall()
        {
            TitleText.Text = "解除安裝 DeviceHub Agent";
            Title = TitleText.Text;
            Rail(null, 0);
            Page("解除安裝 DeviceHub Agent", "這台電腦會停止回報，Dashboard 上會變成離線。");
            PageBody.Children.Add(Card(Rows(
                Row("會移除", "程式、開機排程工作"),
                Row("設定與記錄", Paths.DataDir, mono: true))));
            var keep = new CheckBox { Content = "保留設定與記錄檔（之後重新安裝不用再貼 Token）", IsChecked = true, Margin = new Thickness(0, 16, 0, 0) };
            PageBody.Children.Add(keep);
            // What happens to the token follows the checkbox.
            var note = Banner("", warn: false);
            var noteText = (TextBlock)((Border)note.Child).Child;
            Action explain = () => noteText.Text = keep.IsChecked == true
                ? "保留設定時不會撤銷 Token：它在伺服器上仍然有效，之後重新安裝會直接沿用。" +
                  "這台電腦不再使用的話，請取消勾選，或之後到 Dashboard「設定」撤銷它的 Token。"
                : "會先向伺服器撤銷這台電腦的 Agent Token，再刪除設定，之後要重新安裝得發行新的 Token。" +
                  "伺服器連不到時仍會繼續解除安裝，完成後會告訴你要到 Dashboard「設定」手動撤銷。";
            explain();
            keep.Checked += (s, e) => explain();
            keep.Unchecked += (s, e) => explain();
            PageBody.Children.Add(note);
            Foot("取消", Close);
            Foot("解除安裝", () => _ = UninstallAsync(keep.IsChecked == true), "BtnDanger");
        }

        async Task UninstallAsync(bool keepData)
        {
            Page("正在解除安裝");
            var stop = new CheckLine("停止 Agent");
            var task = new CheckLine("移除開機排程工作");
            var revoke = new CheckLine("撤銷 Agent Token");
            var files = new CheckLine("移除程式檔案");
            var data = new CheckLine("設定與記錄檔");
            var list = new StackPanel();
            foreach (var line in new[] { stop, task, revoke, files, data }) list.Children.Add(line.Element);
            PageBody.Children.Add(Card(list));
            SetBusy(true);
            // Read before anything is removed, and only from a folder that only SYSTEM or
            // administrators could have written: a token or URL from anywhere else is never sent.
            string folderProblem = null;
            AgentSettings env = null;
            if (!keepData && !demo)
                (folderProblem, env) = await Task.Run(() => ReadForRevoke());
            // Said on the final page: what became of the token (null: nothing to say).
            UIElement tokenNote = null;
            CheckLine current = stop;
            try
            {
                stop.Running(); await Work(() => Agent.Stop(), 10); stop.Done();
                current = task; task.Running(); await Work(() => Agent.RemoveTask(), 11); task.Done();
                // The agent is stopped and nothing restarts it, so it does not go on sending
                // heartbeats with a revoked token. Never fails the uninstall.
                current = revoke;
                if (keepData) revoke.Skipped("保留設定，Token 仍然有效");
                else if (demo) revoke.Skipped("略過");
                else if (folderProblem != null)
                {
                    revoke.Skipped("設定資料夾不安全，未撤銷");
                    tokenNote = Banner(
                        "沒有撤銷 Token：設定資料夾的權限不安全，為了安全沒有讀取或送出裡面的設定。" +
                        "這台電腦的 Token 若還有效，請到 Dashboard「設定」撤銷它。", warn: true);
                }
                else if (env == null || string.IsNullOrEmpty(env.Url) || string.IsNullOrEmpty(env.Token))
                {
                    revoke.Skipped("沒有找到 Token");
                }
                else
                {
                    revoke.Running();
                    tokenNote = await RevokeAsync(env, revoke);
                }
                current = files; files.Running(); await Work(() => Agent.RemoveFiles(), 12); files.Done();
                current = data;
                if (keepData) data.Skipped("依你的選擇保留");
                else { data.Running(); await Work(() => Agent.RemoveData(), 13); data.Done("已刪除"); }
                SetBusy(false);
                PageBody.Children.Insert(0, Text(keepData ? "之後要重新安裝，執行安裝程式即可，會沿用保留的設定。" : "DeviceHub Agent 已從這台電腦移除。", "#A3AAB2", 13, top: 6));
                PageBody.Children.Insert(0, Heading("已解除安裝"));
                PageBody.Children.RemoveAt(2); // the "正在解除安裝" heading
                if (tokenNote != null) PageBody.Children.Add(tokenNote);
                Foot("關閉", Close, "BtnPrimary").Focus();
            }
            catch (Exception ex)
            {
                SetBusy(false);
                current.Failed("失敗");
                PageBody.Children.Add(Text(ex.Message, "#F2A396", 12, top: 10));
                // A later step failed: what happened to the token still matters.
                if (tokenNote != null) PageBody.Children.Add(tokenNote);
                Foot("關閉", Close, "BtnPrimary");
            }
        }

        /// <summary>
        /// The saved settings for the revoke, or why the data folder is not trusted (then no
        /// settings: agent.env is not read). Never throws; anything unexpected counts as untrusted.
        /// </summary>
        static (string, AgentSettings) ReadForRevoke()
        {
            try
            {
                string problem = DataFolder.Problem();
                return problem != null ? (problem, null) : (null, AgentSettings.Load());
            }
            catch (Exception ex)
            {
                return (ex.Message, null);
            }
        }

        /// <summary>
        /// Revoke the saved token on the server and mark the line. Returns what to say on the
        /// final page, or null when there is nothing worth saying (already invalid).
        /// </summary>
        async Task<UIElement> RevokeAsync(AgentSettings env, CheckLine line)
        {
            var (outcome, problem, answered) = await Server.RevokeAsync(env.Url, env.Token);
            if (outcome == RevokeOutcome.Revoked)
            {
                line.Done("已撤銷");
                return Banner("這台電腦的 Agent Token 已在伺服器上撤銷，不能再使用。", warn: false);
            }
            if (outcome == RevokeOutcome.AlreadyInvalid)
            {
                // Revoked on the dashboard earlier, or expired: nothing was left to revoke.
                line.Done("原本就已失效");
                return null;
            }
            line.Failed("未能撤銷");
            // The device's name, when the server answers at all (it may e.g. have failed with 500).
            string name = null;
            if (answered)
            {
                var (device, _, _) = await Server.WhoAmIAsync(env.Url, env.Token);
                name = device?.Name;
            }
            string prefix = env.Token.Length > 10 ? env.Token.Substring(0, 10) : null;
            string which = (name != null ? $"「{name}」的 Token" : "這台電腦的 Token") +
                           (prefix != null ? $"（開頭為 {prefix}）" : "");
            return Banner(
                $"無法向伺服器撤銷 Token（{problem}）。{which}在伺服器上仍然有效，" +
                $"請到 Dashboard（{env.Url}）的「設定」頁撤銷它。解除安裝的其他部分不受影響。", warn: true);
        }
    }
}
