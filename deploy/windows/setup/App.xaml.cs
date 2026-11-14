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
            bool uninstall = e.Args.Contains("--uninstall", StringComparer.OrdinalIgnoreCase);
#if DEBUG
            // Development only: render every page to PNG files for review.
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
                // Uninstalling deletes the folder this exe runs from, so continue from a temp copy.
                string copy = Path.Combine(Path.GetTempPath(), "DeviceHubSetup-uninstall.exe");
                File.Copy(Process.GetCurrentProcess().MainModule.FileName, copy, overwrite: true);
                Process.Start(new ProcessStartInfo(copy, "--uninstall") { UseShellExecute = false });
                Shutdown();
                return;
            }

            var window = new MainWindow(uninstall);
            window.Show();
        }

        static bool RunningFromAppDir()
        {
            string dir = Path.GetDirectoryName(Process.GetCurrentProcess().MainModule.FileName);
            return string.Equals(Path.GetFullPath(dir).TrimEnd('\\'), Path.GetFullPath(Paths.AppDir).TrimEnd('\\'),
                StringComparison.OrdinalIgnoreCase);
        }
    }
}
