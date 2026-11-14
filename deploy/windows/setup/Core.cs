// Non-UI parts of the setup app: talking to the DeviceHub server, and
// installing / uninstalling the agent on this computer.

using System;
using System.Diagnostics;
using System.IO;
using System.Linq;
using System.Net;
using System.Net.Http;
using System.Net.Http.Headers;
using System.Reflection;
using System.Security.AccessControl;
using System.Security.Principal;
using System.Text;
using System.Threading.Tasks;
using System.Runtime.Serialization;
using System.Runtime.Serialization.Json;
using Microsoft.Win32;

namespace DeviceHubSetup
{
    /// <summary>Where things live on this computer.</summary>
    static class Paths
    {
        public static readonly string AppDir = Path.Combine(
            Environment.GetFolderPath(Environment.SpecialFolder.ProgramFiles), "DeviceHub Agent");
        public static readonly string DataDir = Path.Combine(
            Environment.GetFolderPath(Environment.SpecialFolder.CommonApplicationData), "DeviceHub");
        public static readonly string EnvFile = Path.Combine(DataDir, "agent.env");
        public static readonly string LogDir = Path.Combine(DataDir, "logs");
        public static readonly string LogFile = Path.Combine(LogDir, "agent.log");
        public static readonly string AgentExe = Path.Combine(AppDir, "devicehub-agent.exe");
        public static readonly string Uninstaller = Path.Combine(AppDir, "unins000.exe");

        public const string TaskName = @"\DeviceHub\DeviceHub Agent";
        // Must match AppId in deploy/windows/installer/engine.iss.
        public const string UninstallKey =
            @"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\{6B3C1E52-7F4A-4C3B-9A1E-2D8F0C5B7A41}_is1";

        public static string Version =>
            Assembly.GetExecutingAssembly().GetCustomAttribute<AssemblyInformationalVersionAttribute>()
                ?.InformationalVersion.Split('+')[0] ?? "0.0.0";
    }

    class DeviceInfo
    {
        public int Id;
        public string Name;
        public string Type;
        public string Location;
        public int Protocol;
        public double? SecondsSinceSeen;
    }

    /// <summary>GET /api/agent/whoami (server/app/api/agent.py).</summary>
    [DataContract]
    class WhoAmIReply
    {
        [DataMember(Name = "device_id")] public int DeviceId { get; set; }
        [DataMember(Name = "device_name")] public string DeviceName { get; set; }
        [DataMember(Name = "device_type")] public string DeviceType { get; set; }
        [DataMember(Name = "network_location")] public string NetworkLocation { get; set; }
        [DataMember(Name = "protocol_version")] public int ProtocolVersion { get; set; }
        [DataMember(Name = "seconds_since_seen")] public double? SecondsSinceSeen { get; set; }
    }

    /// <summary>Outcome of asking the server about a URL and token.</summary>
    class CheckResult
    {
        public bool ServerOk;
        public long ServerMs;
        public string ServerProblem;
        public DeviceInfo Device;
        public string TokenProblem;
        public bool Ok => ServerOk && Device != null;
    }

    static class Server
    {
        static readonly HttpClient Http;

        static Server()
        {
            // .NET Framework may still default to TLS 1.0.
            ServicePointManager.SecurityProtocol |= SecurityProtocolType.Tls12;
            Http = new HttpClient { Timeout = TimeSpan.FromSeconds(10) };
        }

        public static string Normalize(string url) => (url ?? "").Trim().TrimEnd('/');

        public static async Task<CheckResult> CheckAsync(string url, string token)
        {
            var result = new CheckResult();
            url = Normalize(url);
            if (!Uri.TryCreate(url, UriKind.Absolute, out var uri) ||
                (uri.Scheme != "https" && uri.Scheme != "http"))
            {
                result.ServerProblem = "網址格式不正確，要以 https:// 開頭，例如 https://pi5.xxxx.ts.net";
                return result;
            }

            var watch = Stopwatch.StartNew();
            try
            {
                var health = await Http.GetAsync(url + "/health").ConfigureAwait(false);
                var body = await health.Content.ReadAsStringAsync().ConfigureAwait(false);
                if (!health.IsSuccessStatusCode || !body.Contains("\"ok\""))
                {
                    result.ServerProblem = "這個網址有回應，但看起來不是 DeviceHub 伺服器。請確認是開 Dashboard 用的網址。";
                    return result;
                }
            }
            catch (TaskCanceledException)
            {
                result.ServerProblem = "連不到這個網址（10 秒內沒有回應）。這台電腦的 Tailscale 有開著並登入嗎？";
                return result;
            }
            catch (Exception ex)
            {
                result.ServerProblem = $"連不到這個網址（{Root(ex).Message.TrimEnd('.', '。')}）。這台電腦的 Tailscale 有開著並登入嗎？";
                return result;
            }
            result.ServerOk = true;
            result.ServerMs = watch.ElapsedMilliseconds;

            token = (token ?? "").Trim();
            if (token.Length == 0)
            {
                result.TokenProblem = "請貼上 Agent Token。";
                return result;
            }
            var (device, problem) = await WhoAmIAsync(url, token).ConfigureAwait(false);
            result.Device = device;
            result.TokenProblem = problem;
            return result;
        }

        public static async Task<(DeviceInfo, string)> WhoAmIAsync(string url, string token)
        {
            try
            {
                var request = new HttpRequestMessage(HttpMethod.Get, Normalize(url) + "/api/agent/whoami");
                request.Headers.Authorization = new AuthenticationHeaderValue("Bearer", token);
                var response = await Http.SendAsync(request).ConfigureAwait(false);
                if (response.StatusCode == HttpStatusCode.Unauthorized)
                    return (null, "伺服器不接受這個 Token：可能貼錯了，或已經在「設定」頁撤銷。請重新發行一個再貼上。");
                if (response.StatusCode == HttpStatusCode.Forbidden)
                    return (null, "這個 Token 所屬的設備已在「設定」頁停用。");
                if (!response.IsSuccessStatusCode)
                    return (null, $"伺服器回應錯誤（HTTP {(int)response.StatusCode}）。");
                // Parse the UTF-8 bytes directly so Chinese device names come through intact.
                var bytes = await response.Content.ReadAsByteArrayAsync().ConfigureAwait(false);
                WhoAmIReply reply;
                using (var stream = new MemoryStream(bytes))
                    reply = (WhoAmIReply)new DataContractJsonSerializer(typeof(WhoAmIReply)).ReadObject(stream);
                return (new DeviceInfo
                {
                    Id = reply.DeviceId,
                    Name = reply.DeviceName,
                    Type = reply.DeviceType,
                    Location = reply.NetworkLocation,
                    Protocol = reply.ProtocolVersion,
                    SecondsSinceSeen = reply.SecondsSinceSeen,
                }, null);
            }
            catch (Exception ex)
            {
                return (null, $"無法確認 Token（{Root(ex).Message.TrimEnd('.', '。')}）。");
            }
        }

        static Exception Root(Exception ex)
        {
            while (ex.InnerException != null) ex = ex.InnerException;
            return ex;
        }
    }

    /// <summary>The agent's settings file: server URL, token, interval.</summary>
    class AgentSettings
    {
        public string Url;
        public string Token;
        public string Interval = "15";

        public static AgentSettings Load()
        {
            if (!File.Exists(Paths.EnvFile)) return null;
            string[] lines;
            try { lines = File.ReadAllLines(Paths.EnvFile, Encoding.UTF8); }
            catch (Exception) { return null; }  // unreadable: treat as not set up
            var settings = new AgentSettings();
            foreach (var raw in lines)
            {
                var line = raw.Trim();
                if (line.Length == 0 || line.StartsWith("#")) continue;
                var eq = line.IndexOf('=');
                if (eq < 0) continue;
                var key = line.Substring(0, eq).Trim();
                var value = line.Substring(eq + 1).Trim().Trim('"', '\'');
                if (key == "DEVICEHUB_AGENT_SERVER_URL") settings.Url = value;
                else if (key == "DEVICEHUB_AGENT_TOKEN") settings.Token = value;
                else if (key == "DEVICEHUB_AGENT_INTERVAL_S" && value.Length > 0) settings.Interval = value;
            }
            return settings;
        }

        /// <summary>Write agent.env readable by SYSTEM and Administrators only (it holds the token).</summary>
        public void Save()
        {
            Directory.CreateDirectory(Paths.DataDir);
            Directory.CreateDirectory(Paths.LogDir);
            var text = string.Join("\r\n", new[]
            {
                "# DeviceHub agent settings, written by the DeviceHub Agent setup app.",
                "# Readable by SYSTEM and Administrators only. Run the setup app again to change them.",
                "DEVICEHUB_AGENT_SERVER_URL=" + Url,
                "DEVICEHUB_AGENT_TOKEN=" + Token,
                "DEVICEHUB_AGENT_INTERVAL_S=" + Interval,
                "",
            });
            // No BOM: it would become part of the first key.
            File.WriteAllText(Paths.EnvFile, text, new UTF8Encoding(false));

            var security = new FileSecurity();
            security.SetAccessRuleProtection(true, false);
            foreach (var sid in new[] { WellKnownSidType.LocalSystemSid, WellKnownSidType.BuiltinAdministratorsSid })
            {
                security.AddAccessRule(new FileSystemAccessRule(
                    new SecurityIdentifier(sid, null), FileSystemRights.FullControl, AccessControlType.Allow));
            }
            File.SetAccessControl(Paths.EnvFile, security);
        }
    }

    /// <summary>Installed state, read from the registry entry the engine creates.</summary>
    static class Installed
    {
        public static string Version
        {
            get
            {
                using (var key = Registry.LocalMachine.OpenSubKey(Paths.UninstallKey))
                    return key?.GetValue("DisplayVersion") as string;
            }
        }

        public static bool Exists => Version != null || File.Exists(Paths.AgentExe) || TaskExists();

        public static bool TaskExists() => Run("schtasks.exe", $"/Query /TN \"{Paths.TaskName}\"").Item1 == 0;

        public static (int, string) Run(string file, string args)
        {
            var info = new ProcessStartInfo(file, args)
            {
                UseShellExecute = false,
                CreateNoWindow = true,
                RedirectStandardOutput = true,
                RedirectStandardError = true,
            };
            using (var p = Process.Start(info))
            {
                var output = p.StandardOutput.ReadToEnd() + p.StandardError.ReadToEnd();
                p.WaitForExit();
                return (p.ExitCode, output);
            }
        }
    }

    /// <summary>The install and uninstall steps. Each throws with a readable message on failure.</summary>
    static class Agent
    {
        /// <summary>Stop the running agent, new or old style. Returns false when none was installed.</summary>
        public static bool Stop()
        {
            bool existed = Installed.TaskExists();
            if (existed) Installed.Run("schtasks.exe", $"/End /TN \"{Paths.TaskName}\"");
            foreach (var p in Process.GetProcessesByName("devicehub-agent")) Kill(p);
            // The PowerShell-based install ran python.exe from ProgramData\DeviceHub.
            foreach (var p in Process.GetProcessesByName("python"))
            {
                string path = null;
                try { path = p.MainModule?.FileName; } catch { }
                if (path != null && path.StartsWith(Paths.DataDir, StringComparison.OrdinalIgnoreCase)) Kill(p);
            }
            return existed;
        }

        static void Kill(Process p)
        {
            try { p.Kill(); p.WaitForExit(5000); } catch { }
        }

        /// <summary>Run the embedded Inno Setup engine silently: copies the program files.</summary>
        public static void CopyFiles()
        {
            string engine = Path.Combine(Path.GetTempPath(), $"DeviceHubAgentEngine-{Guid.NewGuid():N}.exe");
            string log = Path.Combine(Path.GetTempPath(), "DeviceHubAgentEngine.log");
            using (var resource = Assembly.GetExecutingAssembly().GetManifestResourceStream("DeviceHubAgentEngine.exe"))
            {
                if (resource == null) throw new InvalidOperationException("安裝程式不完整：缺少程式檔案。請重新下載安裝程式。");
                using (var file = File.Create(engine)) resource.CopyTo(file);
            }
            try
            {
                var (code, _) = Installed.Run(engine, $"/VERYSILENT /SUPPRESSMSGBOXES /NORESTART /LOG=\"{log}\"");
                if (code != 0) throw new InvalidOperationException($"複製程式檔案失敗（代碼 {code}）。詳細記錄：{log}");
            }
            finally
            {
                try { File.Delete(engine); } catch { }
            }
            // "Apps" -> Uninstall opens this app's own uninstall screen instead of the engine's.
            using (var key = Registry.LocalMachine.OpenSubKey(Paths.UninstallKey, writable: true))
            {
                string setup = Path.Combine(Paths.AppDir, "DeviceHubSetup.exe");
                key?.SetValue("UninstallString", $"\"{setup}\" --uninstall");
                key?.SetValue("DisplayIcon", setup);
            }
        }

        /// <summary>Scheduled task: runs as SYSTEM at boot, re-triggered every 5 minutes as a watchdog.</summary>
        public static void CreateTask()
        {
            string xml = $@"<?xml version=""1.0"" encoding=""UTF-16""?>
<Task version=""1.4"" xmlns=""http://schemas.microsoft.com/windows/2004/02/mit/task"">
  <RegistrationInfo>
    <Description>DeviceHub agent: reports heartbeat and metrics to the DeviceHub server.</Description>
  </RegistrationInfo>
  <Triggers>
    <BootTrigger><Enabled>true</Enabled></BootTrigger>
    <TimeTrigger>
      <Repetition><Interval>PT5M</Interval><StopAtDurationEnd>false</StopAtDurationEnd></Repetition>
      <StartBoundary>{DateTime.Now.AddMinutes(1):yyyy-MM-ddTHH:mm:ss}</StartBoundary>
      <Enabled>true</Enabled>
    </TimeTrigger>
  </Triggers>
  <Principals>
    <Principal id=""Author""><UserId>S-1-5-18</UserId><RunLevel>HighestAvailable</RunLevel></Principal>
  </Principals>
  <Settings>
    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>
    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>
    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
    <StartWhenAvailable>true</StartWhenAvailable>
    <ExecutionTimeLimit>PT0S</ExecutionTimeLimit>
    <RestartOnFailure><Interval>PT1M</Interval><Count>999</Count></RestartOnFailure>
    <Enabled>true</Enabled>
  </Settings>
  <Actions Context=""Author"">
    <Exec>
      <Command>""{Paths.AgentExe}""</Command>
      <Arguments>--env-file ""{Paths.EnvFile}"" --log-file ""{Paths.LogFile}""</Arguments>
      <WorkingDirectory>{Paths.AppDir}</WorkingDirectory>
    </Exec>
  </Actions>
</Task>";
            string file = Path.Combine(Path.GetTempPath(), "devicehub-agent-task.xml");
            File.WriteAllText(file, xml, Encoding.Unicode);
            try
            {
                var (code, output) = Installed.Run("schtasks.exe", $"/Create /TN \"{Paths.TaskName}\" /XML \"{file}\" /F");
                if (code != 0) throw new InvalidOperationException("建立開機排程工作失敗：" + output.Trim());
            }
            finally
            {
                try { File.Delete(file); } catch { }
            }
        }

        public static void Start()
        {
            var (code, output) = Installed.Run("schtasks.exe", $"/Run /TN \"{Paths.TaskName}\"");
            if (code != 0) throw new InvalidOperationException("無法啟動 Agent：" + output.Trim());
        }

        /// <summary>Wait until the server has a heartbeat newer than `since`. Returns false on timeout.</summary>
        public static async Task<bool> WaitForHeartbeatAsync(AgentSettings settings, DateTime since, TimeSpan timeout)
        {
            var deadline = DateTime.Now + timeout;
            while (DateTime.Now < deadline)
            {
                await Task.Delay(2000);
                var (device, _) = await Server.WhoAmIAsync(settings.Url, settings.Token);
                if (device?.SecondsSinceSeen != null &&
                    DateTime.Now.AddSeconds(-device.SecondsSinceSeen.Value) >= since.AddSeconds(-1))
                    return true;
            }
            return false;
        }

        public static string LogTail(int lines)
        {
            try
            {
                using (var stream = new FileStream(Paths.LogFile, FileMode.Open, FileAccess.Read, FileShare.ReadWrite | FileShare.Delete))
                using (var reader = new StreamReader(stream, Encoding.UTF8))
                {
                    var all = reader.ReadToEnd().Replace("\r", "").Split('\n').Where(l => l.Length > 0).ToArray();
                    return string.Join("\n", all.Skip(Math.Max(0, all.Length - lines)));
                }
            }
            catch
            {
                return "（還沒有記錄檔）";
            }
        }

        public static void RemoveTask()
        {
            if (Installed.TaskExists()) Installed.Run("schtasks.exe", $"/Delete /TN \"{Paths.TaskName}\" /F");
        }

        public static void RemoveFiles()
        {
            if (!File.Exists(Paths.Uninstaller)) return;
            var (code, _) = Installed.Run(Paths.Uninstaller, "/VERYSILENT /SUPPRESSMSGBOXES /NORESTART");
            if (code != 0) throw new InvalidOperationException($"移除程式檔案失敗（代碼 {code}）。");
            // The engine's uninstaller deletes itself after a moment; wait so the folder goes too.
            for (int i = 0; i < 20 && File.Exists(Paths.AgentExe); i++) System.Threading.Thread.Sleep(250);
        }

        public static void RemoveData()
        {
            if (Directory.Exists(Paths.DataDir)) Directory.Delete(Paths.DataDir, recursive: true);
        }
    }
}
