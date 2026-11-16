// Non-UI parts of the setup app: talking to the DeviceHub server, and
// installing / uninstalling the agent on this computer.

using System;
using System.ComponentModel;
using System.Diagnostics;
using System.Globalization;
using System.IO;
using System.Linq;
using System.Net;
using System.Net.Http;
using System.Net.Http.Headers;
using System.Reflection;
using System.Runtime.InteropServices;
using System.Security.AccessControl;
using System.Security.Principal;
using System.Text;
using System.Threading.Tasks;
using System.Runtime.Serialization;
using System.Runtime.Serialization.Json;
using Microsoft.Win32;
using Microsoft.Win32.SafeHandles;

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
        // The server answered 401 or 403: the token itself is no good (not a passing network problem).
        public bool TokenRejected;
        public bool Ok => ServerOk && Device != null;
    }

    /// <summary>Outcome of POST /api/agent/revoke.</summary>
    enum RevokeOutcome
    {
        // 204: the server revoked the token.
        Revoked,
        // 401 from DeviceHub: unknown, already revoked or expired; nothing left to revoke.
        AlreadyInvalid,
        // No connection, timeout, or any other answer: the token may still be valid.
        Failed,
    }

    static class Server
    {
        static readonly HttpClient Http;
        // For the revoke: a redirect is not followed. .NET Framework would repeat a redirected
        // POST as a GET without the Authorization header, and the 401 that comes back would look
        // like "already revoked". A redirect counts as "could not revoke" instead.
        static readonly HttpClient NoRedirect;

        static Server()
        {
            // .NET Framework may still default to TLS 1.0.
            ServicePointManager.SecurityProtocol |= SecurityProtocolType.Tls12;
            Http = new HttpClient { Timeout = TimeSpan.FromSeconds(10) };
            NoRedirect = new HttpClient(new HttpClientHandler { AllowAutoRedirect = false }) { Timeout = TimeSpan.FromSeconds(10) };
        }

        /// <summary>
        /// A typed or pasted server address as scheme://host[:port]: surrounding spaces, a path
        /// (e.g. /settings copied from the address bar), query and fragment are dropped, and
        /// https:// is assumed when no scheme was typed. Text that is no http(s) URL with a host
        /// comes back trimmed (with https:// added if it had no scheme), for CheckAsync to reject.
        /// </summary>
        public static string Normalize(string url)
        {
            string text = (url ?? "").Trim();
            if (text.Length == 0) return text;
            if (text.IndexOf("://", StringComparison.Ordinal) < 0) text = "https://" + text;
            if (!Uri.TryCreate(text, UriKind.Absolute, out var uri) ||
                (uri.Scheme != Uri.UriSchemeHttps && uri.Scheme != Uri.UriSchemeHttp) || uri.Host.Length == 0)
                return text;
            // Authority is host[:port] (default port left out, user name and password dropped).
            return uri.Scheme + "://" + uri.Authority;
        }

        /// <summary>Whether the address (as Normalize would make it) is plain http: the token would travel unencrypted.</summary>
        public static bool IsPlainHttp(string url) =>
            Normalize(url).StartsWith("http://", StringComparison.OrdinalIgnoreCase);

        /// <summary>
        /// The base the requests are made against. Only the trailing slash is removed: a URL saved
        /// by an earlier version is used as it is, exactly like the agent uses it.
        /// </summary>
        static string Base(string url) => (url ?? "").Trim().TrimEnd('/');

        public static async Task<CheckResult> CheckAsync(string url, string token)
        {
            var result = new CheckResult();
            url = Base(url);
            if (!Uri.TryCreate(url, UriKind.Absolute, out var uri) ||
                (uri.Scheme != "https" && uri.Scheme != "http") || uri.Host.Length == 0)
            {
                result.ServerProblem = "網址格式不正確，例如 https://pi5.xxxx.ts.net";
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
            var (device, problem, rejected) = await WhoAmIAsync(url, token).ConfigureAwait(false);
            result.Device = device;
            result.TokenProblem = problem;
            result.TokenRejected = rejected;
            return result;
        }

        /// <summary>The device a token belongs to; or why not, and whether the server rejected the token (401/403).</summary>
        public static async Task<(DeviceInfo, string, bool)> WhoAmIAsync(string url, string token)
        {
            try
            {
                var request = new HttpRequestMessage(HttpMethod.Get, Base(url) + "/api/agent/whoami");
                request.Headers.Authorization = new AuthenticationHeaderValue("Bearer", token);
                var response = await Http.SendAsync(request).ConfigureAwait(false);
                if (response.StatusCode == HttpStatusCode.Unauthorized)
                    return (null, "伺服器不接受這個 Token：可能貼錯了，或已經在「設定」頁撤銷。請重新發行一個再貼上。", true);
                if (response.StatusCode == HttpStatusCode.Forbidden)
                    return (null, "這個 Token 所屬的設備已在「設定」頁停用。", true);
                if (!response.IsSuccessStatusCode)
                    return (null, $"伺服器回應錯誤（HTTP {((int)response.StatusCode).ToString(CultureInfo.InvariantCulture)}）。", false);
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
                }, null, false);
            }
            catch (Exception ex)
            {
                return (null, $"無法確認 Token（{Root(ex).Message.TrimEnd('.', '。')}）。", false);
            }
        }

        /// <summary>
        /// Ask the server to revoke this token (POST /api/agent/revoke, server/app/api/agent.py),
        /// against the URL exactly as the agent uses it. Never throws. Returns the outcome, why it
        /// failed (ready to show, or null), and whether the server answered at all.
        /// </summary>
        public static async Task<(RevokeOutcome, string, bool)> RevokeAsync(string url, string token)
        {
            url = Base(url);
            if (!Uri.TryCreate(url, UriKind.Absolute, out var uri) ||
                (uri.Scheme != "https" && uri.Scheme != "http") || uri.Host.Length == 0)
                return (RevokeOutcome.Failed, "設定裡的伺服器網址格式不正確", false);
            try
            {
                var request = new HttpRequestMessage(HttpMethod.Post, url + "/api/agent/revoke");
                request.Headers.Authorization = new AuthenticationHeaderValue("Bearer", token);
                using (var response = await NoRedirect.SendAsync(request).ConfigureAwait(false))
                {
                    if (response.StatusCode == HttpStatusCode.NoContent)
                        return (RevokeOutcome.Revoked, null, true);
                    string code = ((int)response.StatusCode).ToString(CultureInfo.InvariantCulture);
                    if (response.StatusCode == HttpStatusCode.Unauthorized)
                    {
                        // Only DeviceHub's own answer means the token is no longer valid; a 401
                        // from something in between (a proxy asking for a login) says nothing about it.
                        string body = await response.Content.ReadAsStringAsync().ConfigureAwait(false);
                        if (body.Contains("invalid agent token"))
                            return (RevokeOutcome.AlreadyInvalid, null, true);
                    }
                    return (RevokeOutcome.Failed, $"伺服器回應 HTTP {code}", true);
                }
            }
            catch (TaskCanceledException)
            {
                return (RevokeOutcome.Failed, "伺服器 10 秒內沒有回應", false);
            }
            catch (FormatException)
            {
                // The Authorization header refused the saved token (e.g. a space inside it).
                return (RevokeOutcome.Failed, "設定裡的 Token 格式不正確", false);
            }
            catch (Exception ex)
            {
                return (RevokeOutcome.Failed, $"連不到伺服器：{Root(ex).Message.TrimEnd('.', '。')}", false);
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
        // Set by Load when the saved interval could not be used as it was: what was changed and why.
        public string IntervalNote;

        // The agent refuses to start below 5 s (agents/windows/devicehub_agent/config.py,
        // interval_s >= 5). Above 60 s the device would look offline between heartbeats
        // (the server's agent timeout is 90 s, server/app/config.py).
        public const double MinIntervalS = 5;
        public const double MaxIntervalS = 60;

        public double IntervalSeconds =>
            double.TryParse(Interval, NumberStyles.Float, CultureInfo.InvariantCulture, out double s) ? s : 15;

        /// <summary>A saved DEVICEHUB_AGENT_INTERVAL_S made safe for the agent; `note` says what changed, or is null.</summary>
        public static string CheckedInterval(string raw, out string note)
        {
            note = null;
            if (!double.TryParse(raw, NumberStyles.Float, CultureInfo.InvariantCulture, out double seconds) ||
                double.IsNaN(seconds) || double.IsInfinity(seconds))
            {
                note = $"原本的回報間隔「{raw}」不是數字，改用預設的 15 秒";
                return "15";
            }
            double kept = Math.Min(MaxIntervalS, Math.Max(MinIntervalS, seconds));
            string text = kept.ToString("0.###", CultureInfo.InvariantCulture);
            if (kept != seconds)
                note = kept > seconds
                    ? $"原本的 {raw} 秒低於 Agent 接受的下限，改為 {text} 秒"
                    : $"原本的 {raw} 秒會讓 Dashboard 在兩次回報之間判成離線，改為 {text} 秒";
            return text;
        }

        /// <summary>
        /// The saved settings, or null. Call only after DataFolder.Problem() returned null:
        /// a file another account could have written must not be trusted.
        /// </summary>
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
                if (line.Length == 0 || line[0] == '#') continue;
                var eq = line.IndexOf('=');
                if (eq < 0) continue;
                var key = line.Substring(0, eq).Trim();
                var value = line.Substring(eq + 1).Trim().Trim('"', '\'');
                if (key == "DEVICEHUB_AGENT_SERVER_URL") settings.Url = value;
                else if (key == "DEVICEHUB_AGENT_TOKEN") settings.Token = value;
                else if (key == "DEVICEHUB_AGENT_INTERVAL_S" && value.Length > 0)
                    settings.Interval = CheckedInterval(value, out settings.IntervalNote);
            }
            return settings;
        }

        /// <summary>
        /// Write agent.env readable by SYSTEM and Administrators only (it holds the token).
        /// The file is created with that access list, never exists with looser permissions, and
        /// replaces whatever was there by name (an old file, or a hard link someone planted,
        /// is unlinked rather than written through).
        /// </summary>
        public void Save()
        {
            DataFolder.Secure();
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
            byte[] bytes = new UTF8Encoding(false).GetBytes(text);

            // Write a new file next to it first, so a failure leaves the old settings intact.
            string temp = Paths.EnvFile + ".new";
            if (File.Exists(temp)) File.Delete(temp);
            using (var stream = new FileStream(temp, FileMode.CreateNew, FileSystemRights.Write, FileShare.None,
                4096, FileOptions.WriteThrough, DataFolder.LockedFileSecurity()))
            {
                stream.Write(bytes, 0, bytes.Length);
            }
            if (File.Exists(Paths.EnvFile)) File.Delete(Paths.EnvFile);
            // A move within the folder keeps the file's own access list.
            File.Move(temp, Paths.EnvFile);
        }
    }

    /// <summary>
    /// C:\ProgramData\DeviceHub holds agent.env (the token) and the agent's log, and the agent
    /// reads it as SYSTEM. ProgramData lets ordinary users create folders and files in it, so
    /// a folder (or anything in it) that another account made first must not be trusted: that
    /// account could read the token or point the agent at another server.
    ///
    /// Same lockdown as deploy/windows/install-agent.ps1 (well-known SIDs, inheritance off,
    /// SYSTEM and Administrators full control), without the read access for Users that the
    /// old Python install needed for its interpreter; nothing here is for ordinary users now.
    /// </summary>
    static class DataFolder
    {
        static readonly SecurityIdentifier SystemSid = new SecurityIdentifier(WellKnownSidType.LocalSystemSid, null);
        static readonly SecurityIdentifier AdminsSid = new SecurityIdentifier(WellKnownSidType.BuiltinAdministratorsSid, null);
        // NT SERVICE\TrustedInstaller (fixed SID; the name is not a well-known SID type in .NET).
        static readonly SecurityIdentifier TrustedInstallerSid =
            new SecurityIdentifier("S-1-5-80-956008885-3418522649-1831038044-1853292631-2271478464");

        // Rights that let someone change a file or folder, its contents or who may access it.
        const FileSystemRights ChangeRights =
            FileSystemRights.WriteData | FileSystemRights.AppendData | FileSystemRights.WriteExtendedAttributes |
            FileSystemRights.WriteAttributes | FileSystemRights.Delete | FileSystemRights.DeleteSubdirectoriesAndFiles |
            FileSystemRights.ChangePermissions | FileSystemRights.TakeOwnership;

        /// <summary>
        /// Owners that only an administrator could have produced. The person running this app
        /// (elevated, so an administrator) is included because Windows can be set to make the
        /// creator, not the Administrators group, the owner of what administrators create.
        /// </summary>
        static bool TrustedOwner(SecurityIdentifier sid) =>
            sid != null && (sid == SystemSid || sid == AdminsSid || sid == TrustedInstallerSid ||
                            sid == WindowsIdentity.GetCurrent().User);

        /// <summary>The folder's access list: SYSTEM and Administrators only, owner Administrators, nothing inherited.</summary>
        static DirectorySecurity LockedFolderSecurity()
        {
            var security = new DirectorySecurity();
            security.SetOwner(AdminsSid);
            security.SetAccessRuleProtection(true, false);
            foreach (var sid in new[] { SystemSid, AdminsSid })
                security.AddAccessRule(new FileSystemAccessRule(sid, FileSystemRights.FullControl,
                    InheritanceFlags.ContainerInherit | InheritanceFlags.ObjectInherit, PropagationFlags.None,
                    AccessControlType.Allow));
            return security;
        }

        /// <summary>The same for a single file.</summary>
        public static FileSecurity LockedFileSecurity()
        {
            var security = new FileSecurity();
            security.SetOwner(AdminsSid);
            security.SetAccessRuleProtection(true, false);
            foreach (var sid in new[] { SystemSid, AdminsSid })
                security.AddAccessRule(new FileSystemAccessRule(sid, FileSystemRights.FullControl, AccessControlType.Allow));
            return security;
        }

        static string Untrusted(string detail) =>
            detail + "\n\n為了安全，安裝程式不會使用這個資料夾，也不會讀取裡面的設定。請先確認是誰建立的，" +
            $"再以系統管理員身分刪除整個「{Paths.DataDir}」資料夾，然後重新執行安裝程式（Token 需要重新貼上）。";

        /// <summary>
        /// Null when the folder does not exist yet or only SYSTEM / administrators could have
        /// made what is in it; otherwise what is wrong, ready to show. Changes nothing.
        /// Looks at the folder, its direct entries and the entries of logs\ (the places the
        /// setup app and the agent write to); never follows links.
        /// </summary>
        public static string Problem()
        {
            try
            {
                if (File.Exists(Paths.DataDir))
                    return Untrusted($"「{Paths.DataDir}」應該是資料夾，現在卻是一個檔案。");
                if (!Directory.Exists(Paths.DataDir)) return null;
                string problem = Check(Paths.DataDir, out bool _);
                if (problem != null) return problem;
                foreach (string entry in Directory.EnumerateFileSystemEntries(Paths.DataDir))
                {
                    problem = Check(entry, out bool isDir);
                    if (problem != null) return problem;
                    if (isDir && string.Equals(entry, Paths.LogDir, StringComparison.OrdinalIgnoreCase))
                    {
                        foreach (string log in Directory.EnumerateFileSystemEntries(entry))
                        {
                            problem = Check(log, out bool _);
                            if (problem != null) return problem;
                        }
                    }
                }
                return null;
            }
            catch (Exception ex) when (ex is IOException || ex is UnauthorizedAccessException ||
                                       ex is Win32Exception || ex is InvalidOperationException)
            {
                return Untrusted($"無法檢查「{Paths.DataDir}」的權限（{ex.Message.TrimEnd('.', '。')}）。");
            }
        }

        /// <summary>One entry: not a link, a single name (files), a trusted owner; agent.env also not changeable by others.</summary>
        static string Check(string path, out bool isDir)
        {
            var (attributes, links) = Native.Inspect(path);
            isDir = (attributes & FileAttributes.Directory) != 0;
            if ((attributes & FileAttributes.ReparsePoint) != 0)
                return Untrusted($"「{path}」是一個連結（junction 或 symbolic link），不是一般的{(isDir ? "資料夾" : "檔案")}。");
            if (!isDir && links > 1)
                return Untrusted($"「{path}」是另一個檔案的硬連結。");

            FileSystemSecurity security = isDir
                ? (FileSystemSecurity)Directory.GetAccessControl(path, AccessControlSections.Owner | AccessControlSections.Access)
                : File.GetAccessControl(path, AccessControlSections.Owner | AccessControlSections.Access);
            var owner = security.GetOwner(typeof(SecurityIdentifier)) as SecurityIdentifier;
            if (!TrustedOwner(owner))
                return Untrusted($"「{path}」的擁有者是 {Name(owner)}，不是 SYSTEM 或系統管理員，可能是其他帳號搶先建立的。");

            if (string.Equals(path, Paths.EnvFile, StringComparison.OrdinalIgnoreCase))
            {
                foreach (FileSystemAccessRule rule in security.GetAccessRules(true, true, typeof(SecurityIdentifier)))
                {
                    if (rule.AccessControlType == AccessControlType.Allow && (rule.FileSystemRights & ChangeRights) != 0 &&
                        !TrustedOwner(rule.IdentityReference as SecurityIdentifier))
                        return Untrusted($"「{path}」允許 {Name(rule.IdentityReference as SecurityIdentifier)} 修改。");
                }
            }
            return null;
        }

        static string Name(SecurityIdentifier sid)
        {
            if (sid == null) return "（未知）";
            try { return sid.Translate(typeof(NTAccount)).Value; }
            catch (Exception) { return sid.Value; }
        }

        /// <summary>
        /// Create the folder locked down, or lock down the existing one, before anything is
        /// written into it. Throws with a readable message when it cannot be trusted (see Problem).
        /// </summary>
        public static void Secure()
        {
            string problem = Problem();
            if (problem != null) throw new InvalidOperationException(problem);

            // A new folder gets the locked access list as it is created, so there is no moment
            // where other accounts can add to it.
            if (!Directory.Exists(Paths.DataDir))
                Directory.CreateDirectory(Paths.DataDir, LockedFolderSecurity());
            // If another account created it in between, CreateDirectory silently did nothing:
            // check the owner again before changing anything.
            problem = Problem();
            if (problem != null) throw new InvalidOperationException(problem);

            // Owner Administrators, inheritance off, SYSTEM + Administrators only. Windows
            // re-applies the inheritable entries to everything below that inherits.
            Directory.SetAccessControl(Paths.DataDir, LockedFolderSecurity());

            // From here on only administrators and SYSTEM can add anything. Check once more what
            // was there before the lock (something could have been added during the first check).
            problem = Problem();
            if (problem != null) throw new InvalidOperationException(problem);

            foreach (string entry in Directory.EnumerateFileSystemEntries(Paths.DataDir))
            {
                bool isDir = Directory.Exists(entry);
                Replace(entry, isDir);
                if (isDir && string.Equals(entry, Paths.LogDir, StringComparison.OrdinalIgnoreCase))
                    foreach (string log in Directory.EnumerateFileSystemEntries(entry))
                        Replace(log, Directory.Exists(log));
            }
            // A new logs\ inherits SYSTEM + Administrators only from the folder.
            Directory.CreateDirectory(Paths.LogDir);
        }

        /// <summary>
        /// Give an entry the locked access list unless it already inherits it unchanged (owner
        /// SYSTEM or Administrators, inheritance on, no entries of its own). Entries with their
        /// own access list (e.g. agent.env) get the same SYSTEM + Administrators list explicitly.
        /// </summary>
        static void Replace(string path, bool isDir)
        {
            FileSystemSecurity current = isDir
                ? (FileSystemSecurity)Directory.GetAccessControl(path, AccessControlSections.Owner | AccessControlSections.Access)
                : File.GetAccessControl(path, AccessControlSections.Owner | AccessControlSections.Access);
            var owner = current.GetOwner(typeof(SecurityIdentifier)) as SecurityIdentifier;
            bool inheritsOnly = (owner == AdminsSid || owner == SystemSid) && !current.AreAccessRulesProtected &&
                                current.GetAccessRules(true, false, typeof(SecurityIdentifier)).Count == 0;
            if (inheritsOnly) return;
            if (isDir) Directory.SetAccessControl(path, LockedFolderSecurity());
            else File.SetAccessControl(path, LockedFileSecurity());
        }
    }

    /// <summary>File facts that .NET Framework only reports after following links.</summary>
    static class Native
    {
        const uint FILE_READ_ATTRIBUTES = 0x80;
        const uint FILE_FLAG_BACKUP_SEMANTICS = 0x02000000;  // needed to open folders
        const uint FILE_FLAG_OPEN_REPARSE_POINT = 0x00200000;  // the link itself, not its target

        [StructLayout(LayoutKind.Sequential)]
        struct ByHandleFileInformation
        {
            public uint FileAttributes;
            public System.Runtime.InteropServices.ComTypes.FILETIME CreationTime, LastAccessTime, LastWriteTime;
            public uint VolumeSerialNumber, FileSizeHigh, FileSizeLow, NumberOfLinks, FileIndexHigh, FileIndexLow;
        }

        [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
        static extern SafeFileHandle CreateFileW(string name, uint access, FileShare share, IntPtr security,
            FileMode mode, uint flags, IntPtr template);

        [DllImport("kernel32.dll", SetLastError = true)]
        static extern bool GetFileInformationByHandle(SafeFileHandle handle, out ByHandleFileInformation info);

        /// <summary>Attributes and hard-link count of the entry itself (a link is not followed).</summary>
        public static (FileAttributes, uint) Inspect(string path)
        {
            using (var handle = CreateFileW(path, FILE_READ_ATTRIBUTES, FileShare.ReadWrite | FileShare.Delete, IntPtr.Zero,
                FileMode.Open, FILE_FLAG_BACKUP_SEMANTICS | FILE_FLAG_OPEN_REPARSE_POINT, IntPtr.Zero))
            {
                if (handle.IsInvalid) throw new Win32Exception(Marshal.GetLastWin32Error());
                if (!GetFileInformationByHandle(handle, out var info)) throw new Win32Exception(Marshal.GetLastWin32Error());
                return ((FileAttributes)info.FileAttributes, info.NumberOfLinks);
            }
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
            // Task Scheduler wants an ISO 8601 local time with Gregorian digits. A culture-dependent
            // format would write e.g. the Thai Buddhist year 2569, and the watchdog would never fire.
            string start = DateTime.Now.AddMinutes(1).ToString("yyyy'-'MM'-'dd'T'HH':'mm':'ss", CultureInfo.InvariantCulture);
            string Xml(string value) => System.Security.SecurityElement.Escape(value);
            string xml = $@"<?xml version=""1.0"" encoding=""UTF-16""?>
<Task version=""1.4"" xmlns=""http://schemas.microsoft.com/windows/2004/02/mit/task"">
  <RegistrationInfo>
    <Description>DeviceHub agent: reports heartbeat and metrics to the DeviceHub server.</Description>
  </RegistrationInfo>
  <Triggers>
    <BootTrigger><Enabled>true</Enabled></BootTrigger>
    <TimeTrigger>
      <Repetition><Interval>PT5M</Interval><StopAtDurationEnd>false</StopAtDurationEnd></Repetition>
      <StartBoundary>{start}</StartBoundary>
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
    <!-- The default 7 is below normal; 4-6 are normal priority class and 5 also normal thread
         priority. A light monitoring agent: never above normal. -->
    <Priority>5</Priority>
    <RestartOnFailure><Interval>PT1M</Interval><Count>999</Count></RestartOnFailure>
    <Enabled>true</Enabled>
  </Settings>
  <Actions Context=""Author"">
    <Exec>
      <Command>""{Xml(Paths.AgentExe)}""</Command>
      <Arguments>--env-file ""{Xml(Paths.EnvFile)}"" --log-file ""{Xml(Paths.LogFile)}""</Arguments>
      <WorkingDirectory>{Xml(Paths.AppDir)}</WorkingDirectory>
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

        /// <summary>
        /// Stop the agent and start it again. A running agent may be sitting in a long retry
        /// delay after failures; a new process sends its first heartbeat right away. (A plain
        /// /Run is ignored while the task is running: MultipleInstancesPolicy IgnoreNew.)
        /// </summary>
        public static void Restart()
        {
            Stop();
            Start();
        }

        /// <summary>
        /// How long to wait for the first report: one whole interval and some margin, at least
        /// 30 s, at most 90 s. The agent sends its first heartbeat about 2 s after starting
        /// (agents/windows/devicehub_agent/main.py); the margin covers a slow first connection.
        /// </summary>
        public static TimeSpan FirstReportTimeout(AgentSettings settings) =>
            TimeSpan.FromSeconds(Math.Min(90, Math.Max(30, Math.Ceiling(settings.IntervalSeconds) + 15)));

        /// <summary>
        /// Wait until the server has a heartbeat newer than `since`. Returns the device the token
        /// belongs to (also when it could not be confirmed before installing), or null on timeout.
        /// </summary>
        public static async Task<DeviceInfo> WaitForHeartbeatAsync(AgentSettings settings, DateTime since, TimeSpan timeout)
        {
            var deadline = DateTime.Now + timeout;
            while (DateTime.Now < deadline)
            {
                await Task.Delay(2000);
                var (device, _, _) = await Server.WhoAmIAsync(settings.Url, settings.Token);
                if (device?.SecondsSinceSeen != null &&
                    DateTime.Now.AddSeconds(-device.SecondsSinceSeen.Value) >= since.AddSeconds(-1))
                    return device;
            }
            return null;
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
