using System;
using System.Diagnostics;
using System.IO;
using System.Linq;
using System.Windows;

namespace DeviceHubSetup
{
    public partial class App : Application
    {
        protected override void OnStartup(StartupEventArgs e)
        {
            base.OnStartup(e);
            DispatcherUnhandledException += OnUnexpectedError;
            bool uninstall = e.Args.Contains("--uninstall", StringComparer.OrdinalIgnoreCase);
#if DEBUG
            // Development only: render every page to PNG files for review.
            int back = Array.IndexOf(e.Args, "--backtest");
            if (back >= 0 && back + 3 < e.Args.Length)
            {
                var tester = new MainWindow(snapshot: true);
                tester.Show();
                tester.Dispatcher.InvokeAsync(async () =>
                {
                    await tester.BackTestAsync(e.Args[back + 1], e.Args[back + 2], e.Args[back + 3]);
                    Shutdown();
                });
                return;
            }
            int snap = Array.IndexOf(e.Args, "--snapshot");
            if (snap >= 0 && snap + 3 < e.Args.Length)
            {
                var shots = new MainWindow(snapshot: true);
                shots.Show();
                shots.Dispatcher.InvokeAsync(async () =>
                {
                    try { await shots.SnapshotAsync(e.Args[snap + 1], e.Args[snap + 2], e.Args[snap + 3]); }
                    catch (Exception ex)
                    {
                        File.AppendAllText(Path.Combine(e.Args[snap + 1], "log.txt"), ex + "\r\n");
                    }
                    Shutdown();
                });
                return;
            }
#endif

            if (uninstall && RunningFromAppDir())
            {
                // Uninstalling deletes the folder this exe runs from, so continue from a copy: in
                // a new folder of its own that only administrators can change (see PrivateTemp),
                // so a second uninstall started meanwhile gets its own copy too. A running exe
                // cannot delete itself; Windows removes the copy at the next restart.
                string dir = PrivateTemp.Create();
                string copy = Path.Combine(dir, "DeviceHubSetup.exe");
                File.Copy(Process.GetCurrentProcess().MainModule.FileName, copy);
                PrivateTemp.DeleteAtRestart(dir);
                Process.Start(new ProcessStartInfo(copy, "--uninstall") { UseShellExecute = false });
                Shutdown();
                return;
            }

            var window = new MainWindow(uninstall);
            window.Show();
        }

        /// <summary>
        /// A bug must not leave a frozen or vanished window: say what happened, keep the
        /// details in %TEMP%\DeviceHubSetup-error.log, and let the window carry on. With no
        /// window open (it failed while starting), the app ends instead: otherwise it would
        /// stay behind as an invisible elevated process.
        /// </summary>
        void OnUnexpectedError(object sender, System.Windows.Threading.DispatcherUnhandledExceptionEventArgs e)
        {
            string log = Path.Combine(Path.GetTempPath(), "DeviceHubSetup-error.log");
            string at = DateTime.Now.ToString("yyyy'-'MM'-'dd HH':'mm':'ss", System.Globalization.CultureInfo.InvariantCulture);
            try { File.AppendAllText(log, $"{at} {Paths.Version}\r\n{e.Exception}\r\n\r\n"); }
            catch { }
            MessageBox.Show(
                $"安裝程式發生未預期的錯誤：{e.Exception.Message}\n\n詳細內容已存到 {log}",
                "DeviceHub Agent 安裝程式", MessageBoxButton.OK, MessageBoxImage.Error);
            e.Handled = true;
            if (Windows.Count == 0) Shutdown(1);
        }

        static bool RunningFromAppDir()
        {
            string dir = Path.GetDirectoryName(Process.GetCurrentProcess().MainModule.FileName);
            return string.Equals(Path.GetFullPath(dir).TrimEnd('\\'), Path.GetFullPath(Paths.AppDir).TrimEnd('\\'),
                StringComparison.OrdinalIgnoreCase);
        }
    }
}
