// FireFlyCCW Native Windows GUI Launcher (.NET Framework 4.x / C# 5.0)
// Compiled during Windows release build with:
//   csc.exe /nologo /utf8output /codepage:65001 /optimize+ /platform:anycpu /target:winexe
//           /win32icon:firefly_avatar.ico
//           /r:System.dll /r:System.Core.dll /r:System.Drawing.dll /r:System.Windows.Forms.dll
//           /out:FireFlyCCW.exe FireFlyLauncher.cs

using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Drawing;
using System.Drawing.Drawing2D;
using System.IO;
using System.Reflection;
using System.Runtime.InteropServices;
using System.Text;
using System.Text.RegularExpressions;
using System.Threading;
using System.Windows.Forms;

[assembly: AssemblyTitle("FireFlyCCW")]
[assembly: AssemblyDescription("FireFlyCCW Desktop Launcher")]
[assembly: AssemblyProduct("FireFlyCCW")]
[assembly: AssemblyCompany("FireFlyCCW")]

namespace FireFlyCCWLauncher
{
    internal static class NativeMethods
    {
        [DllImport("user32.dll")]
        internal static extern bool SetProcessDPIAware();

        [DllImport("dwmapi.dll", PreserveSig = true)]
        internal static extern int DwmSetWindowAttribute(IntPtr hwnd, int attr, ref int attrValue, int attrSize);

        internal static void TryEnableDarkTitleBar(IntPtr hwnd)
        {
            if (hwnd == IntPtr.Zero) return;
            try
            {
                int useDark = 1;
                // DWMWA_USE_IMMERSIVE_DARK_MODE (20 on Win10 2004+/Win11, 19 on earlier Win10)
                if (DwmSetWindowAttribute(hwnd, 20, ref useDark, sizeof(int)) != 0)
                {
                    DwmSetWindowAttribute(hwnd, 19, ref useDark, sizeof(int));
                }
            }
            catch
            {
                // Ignore on older Windows versions
            }
        }
    }

    internal sealed class LauncherOptions
    {
        public bool ForceRepair;
        public bool SetupOnly;
        public bool NoUi;
        public bool PreviewUi;
        public string PreviewScreenshotPath;
        public List<string> PassthroughArgs = new List<string>();
    }

    internal sealed class MirrorEntry
    {
        public string Url;
        public string Label;

        public MirrorEntry(string url, string label)
        {
            Url = url;
            Label = label;
        }
    }

    internal sealed class LauncherContext
    {
        public string BundleRoot;
        public string AppDir;
        public string DistMode;
        public string DataDirOverride;
        public string LogDir;
        public string LogFile;
        public string ReqFile;
        public string StampFile;
        public string PyVerFile;
        public string PyVersion;
        public string BundledUv;
        public string BundledPython;
        public string BundledPythonStamp;
        public string PendingWheelFile;
        public string WheelFile;
        public string VenvDir;
        public string VenvPython;
        public string VenvStamp;
        public string AvatarPng;
        public string AvatarIco;
        public LauncherOptions Options;

        private readonly object _logLock = new object();

        public static LauncherContext Build(LauncherOptions options)
        {
            string exeDir = AppDomain.CurrentDomain.BaseDirectory;
            if (string.IsNullOrEmpty(exeDir))
            {
                exeDir = Path.GetDirectoryName(Assembly.GetExecutingAssembly().Location);
            }
            string bundleRoot = Path.GetFullPath(exeDir.TrimEnd('\\', '/'));
            string appDir = Path.Combine(bundleRoot, "app");

            string distMode = (Environment.GetEnvironmentVariable("FIREFLY_DIST_MODE") ?? "").Trim();
            if (string.IsNullOrEmpty(distMode))
            {
                string modeFile = Path.Combine(appDir, "dist-mode.txt");
                if (File.Exists(modeFile))
                {
                    try
                    {
                        distMode = (File.ReadAllText(modeFile, Encoding.UTF8) ?? "").Trim();
                    }
                    catch
                    {
                        distMode = "";
                    }
                }
            }
            if (string.IsNullOrEmpty(distMode))
            {
                distMode = "portable";
            }

            string dataDirOverride = (Environment.GetEnvironmentVariable("FIREFLY_DATA_DIR") ?? "").Trim();
            if (string.Equals(distMode, "portable", StringComparison.OrdinalIgnoreCase) && string.IsNullOrEmpty(dataDirOverride))
            {
                dataDirOverride = bundleRoot;
            }

            string logDir;
            if (!string.IsNullOrEmpty(dataDirOverride))
            {
                logDir = Path.Combine(dataDirOverride, ".fireflycw", "logs");
            }
            else
            {
                string appData = (Environment.GetEnvironmentVariable("APPDATA") ?? "").Trim();
                if (string.IsNullOrEmpty(appData))
                {
                    appData = Environment.GetFolderPath(Environment.SpecialFolder.ApplicationData);
                }
                if (string.IsNullOrEmpty(appData))
                {
                    appData = bundleRoot;
                }
                logDir = Path.Combine(appData, "FireFlyCCW", ".fireflycw", "logs");
            }

            string logFile = PrepareLogFile(ref logDir);

            string pyVersion = "3.12";
            string pyVerFile = Path.Combine(appDir, ".python-version");
            if (File.Exists(pyVerFile))
            {
                try
                {
                    string v = (File.ReadAllText(pyVerFile, Encoding.UTF8) ?? "").Trim();
                    if (!string.IsNullOrEmpty(v)) pyVersion = v;
                }
                catch
                {
                    // keep default
                }
            }

            string wheelFile = "";
            if (Directory.Exists(appDir))
            {
                try
                {
                    string[] wheels = Directory.GetFiles(appDir, "fireflyccw-*.whl");
                    Array.Sort(wheels, StringComparer.OrdinalIgnoreCase);
                    if (wheels.Length > 0)
                    {
                        wheelFile = wheels[wheels.Length - 1];
                    }
                }
                catch
                {
                    wheelFile = "";
                }
            }

            string venvDir = Path.Combine(bundleRoot, ".venv");
            LauncherContext ctx = new LauncherContext();
            ctx.BundleRoot = bundleRoot;
            ctx.AppDir = appDir;
            ctx.DistMode = distMode;
            ctx.DataDirOverride = dataDirOverride;
            ctx.LogDir = logDir;
            ctx.LogFile = logFile;
            ctx.ReqFile = Path.Combine(appDir, "requirements.lock.txt");
            ctx.StampFile = Path.Combine(appDir, "package-stamp.txt");
            ctx.PyVerFile = pyVerFile;
            ctx.PyVersion = pyVersion;
            ctx.BundledUv = Path.Combine(appDir, "bin", "uv.exe");
            ctx.BundledPython = Path.Combine(appDir, "python", "python.exe");
            ctx.BundledPythonStamp = Path.Combine(appDir, "python", ".fireflyccw-env-stamp");
            ctx.PendingWheelFile = Path.Combine(appDir, "pending-wheel.txt");
            ctx.WheelFile = wheelFile;
            ctx.VenvDir = venvDir;
            ctx.VenvPython = Path.Combine(venvDir, "Scripts", "python.exe");
            ctx.VenvStamp = Path.Combine(venvDir, ".fireflyccw-env-stamp");
            ctx.AvatarPng = Path.Combine(appDir, "firefly_avatar.png");
            ctx.AvatarIco = Path.Combine(appDir, "firefly_avatar.ico");
            ctx.Options = options;
            return ctx;
        }

        private static string PrepareLogFile(ref string logDir)
        {
            try
            {
                Directory.CreateDirectory(logDir);
                string candidate = Path.Combine(logDir, "launcher.log");
                File.WriteAllText(candidate, "", new UTF8Encoding(false));
                return candidate;
            }
            catch
            {
                string fallbackDir = Path.Combine(Path.GetTempPath(), "fireflyccw-logs");
                try
                {
                    Directory.CreateDirectory(fallbackDir);
                    string fallback = Path.Combine(fallbackDir, "launcher.log");
                    File.WriteAllText(fallback, "", new UTF8Encoding(false));
                    logDir = fallbackDir;
                    return fallback;
                }
                catch
                {
                    logDir = Path.GetTempPath();
                    return Path.Combine(logDir, "fireflyccw-launcher.log");
                }
            }
        }

        public void Log(string line)
        {
            if (line == null) return;
            lock (_logLock)
            {
                try
                {
                    File.AppendAllText(LogFile, line + Environment.NewLine, new UTF8Encoding(false));
                }
                catch
                {
                    // Ignore logging I/O error
                }
            }
        }
    }

    internal sealed class ProgressUpdate
    {
        public int Percent;
        public string Stage;
        public string Detail;
        public bool Indeterminate;
        public bool IsError;

        public ProgressUpdate(int percent, string stage, string detail, bool indeterminate, bool isError)
        {
            Percent = percent;
            Stage = stage;
            Detail = detail;
            Indeterminate = indeterminate;
            IsError = isError;
        }
    }

    internal sealed class SetupEngine
    {
        private readonly LauncherContext _ctx;
        private readonly Action<ProgressUpdate> _onProgress;
        private readonly Action<string> _onLogLine;
        private readonly object _procLock = new object();
        private Process _activeProcess;
        private volatile bool _cancelled;

        private static readonly Regex ResolvedRe = new Regex(@"Resolved\s+(\d+)\s+packages?", RegexOptions.IgnoreCase);
        private static readonly Regex DownloadedRe = new Regex(@"Downloaded\s+(\d+)\s+packages?", RegexOptions.IgnoreCase);
        private static readonly Regex PreparedRe = new Regex(@"Prepared\s+(\d+)\s+packages?", RegexOptions.IgnoreCase);
        private static readonly Regex InstalledRe = new Regex(@"Installed\s+(\d+)\s+packages?", RegexOptions.IgnoreCase);
        private static readonly Regex DownloadingPkgRe = new Regex(@"Downloading\s+([^\s(]+)", RegexOptions.IgnoreCase);
        private static readonly Regex PlusPkgRe = new Regex(@"^\s*\+\s+([^\s=<>]+)");

        public string ResolvedPython { get; private set; }
        public string LastErrorMessage { get; private set; }
        public int ExitCode { get; private set; }

        public SetupEngine(LauncherContext ctx, Action<ProgressUpdate> onProgress, Action<string> onLogLine)
        {
            _ctx = ctx;
            _onProgress = onProgress;
            _onLogLine = onLogLine;
            ExitCode = 1;
        }

        public void Cancel()
        {
            _cancelled = true;
            Process proc;
            lock (_procLock)
            {
                proc = _activeProcess;
            }
            if (proc != null)
            {
                KillProcessTree(proc);
            }
        }

        public bool IsCancelled
        {
            get { return _cancelled; }
        }

        private void EmitProgress(int percent, string stage, string detail, bool indeterminate, bool isError)
        {
            if (percent < 0) percent = 0;
            if (percent > 100) percent = 100;
            if (_onProgress != null)
            {
                _onProgress(new ProgressUpdate(percent, stage, detail, indeterminate, isError));
            }
        }

        private void EmitLog(string line)
        {
            if (string.IsNullOrEmpty(line)) return;
            _ctx.Log(line);
            if (_onLogLine != null)
            {
                _onLogLine(line);
            }
        }

        public bool HasPayload()
        {
            return !string.IsNullOrEmpty(_ctx.WheelFile)
                && File.Exists(_ctx.WheelFile)
                && File.Exists(_ctx.ReqFile)
                && File.Exists(_ctx.StampFile);
        }

        public bool HasPendingWheel()
        {
            return File.Exists(_ctx.PendingWheelFile);
        }

        public bool TryResolveReadyPython(out string pythonExe)
        {
            pythonExe = null;
            if (_ctx.Options.ForceRepair) return false;
            if (HasPendingWheel()) return false;

            if (File.Exists(_ctx.BundledPython)
                && File.Exists(_ctx.BundledPythonStamp)
                && StampsMatch(_ctx.BundledPythonStamp, _ctx.StampFile)
                && ProbePython(_ctx.BundledPython, "import fireflyccw"))
            {
                pythonExe = _ctx.BundledPython;
                return true;
            }

            if (File.Exists(_ctx.VenvPython)
                && File.Exists(_ctx.VenvStamp)
                && StampsMatch(_ctx.VenvStamp, _ctx.StampFile)
                && ProbePython(_ctx.VenvPython, "import sys"))
            {
                pythonExe = _ctx.VenvPython;
                return true;
            }

            return false;
        }

        public bool NeedsUi()
        {
            if (_ctx.Options.NoUi) return false;
            if (_ctx.Options.PreviewUi) return true;
            if (_ctx.Options.ForceRepair) return true;
            if (!HasPayload()) return true;
            if (HasPendingWheel()) return true;
            string ready;
            return !TryResolveReadyPython(out ready);
        }

        public bool EnsureEnvironmentReady()
        {
            _cancelled = false;
            LastErrorMessage = "";
            ExitCode = 1;

            _ctx.Log("=== FireFlyCCW Native Windows GUI Launcher ===");
            _ctx.Log("Time: " + DateTime.Now.ToString("yyyy-MM-dd HH:mm:ss"));
            _ctx.Log("Mode: " + _ctx.DistMode);
            _ctx.Log("BundleRoot: " + _ctx.BundleRoot);
            _ctx.Log("DataDirOverride: " + (_ctx.DataDirOverride ?? ""));
            _ctx.Log("OS: " + Environment.OSVersion.VersionString);

            if (!HasPayload())
            {
                Fail("程序目录中的运行文件不完整，请重新完整解压或重新安装 FireFlyCCW。", 1);
                return false;
            }

            // Fast path when not repairing and no pending update
            if (!_ctx.Options.ForceRepair && !HasPendingWheel())
            {
                string readyPy;
                if (TryResolveReadyPython(out readyPy))
                {
                    if (string.Equals(readyPy, _ctx.BundledPython, StringComparison.OrdinalIgnoreCase))
                    {
                        EmitLog("[FireFlyCCW] Using preinstalled bundled Python environment.");
                    }
                    else
                    {
                        EmitLog("[FireFlyCCW] Using existing virtual environment.");
                    }
                    ResolvedPython = readyPy;
                    ExitCode = 0;
                    EmitProgress(100, "运行环境已就绪", "正在启动 FireFlyCCW…", false, false);
                    return true;
                }
            }

            // Apply deferred offline hot-update wheel if present
            if (!_ctx.Options.ForceRepair && HasPendingWheel())
            {
                if (TryApplyPendingWheel())
                {
                    ExitCode = 0;
                    EmitProgress(100, "版本更新已完成", "正在启动 FireFlyCCW…", false, false);
                    return true;
                }
                if (_cancelled) return false;

                // After pending wheel fallback, re-check if preinstalled or venv is still valid
                string fallbackReady;
                if (TryResolveReadyPython(out fallbackReady))
                {
                    ResolvedPython = fallbackReady;
                    ExitCode = 0;
                    EmitProgress(100, "运行环境已就绪", "正在启动 FireFlyCCW…", false, false);
                    return true;
                }
            }

            // Full environment setup / repair
            EmitProgress(4, "正在检查运行组件…", "检测内置 uv 与 Python " + _ctx.PyVersion + " 运行时", true, false);
            string uvBin = FindUv();
            if (string.IsNullOrEmpty(uvBin))
            {
                if (!string.IsNullOrEmpty(Environment.GetEnvironmentVariable("FIREFLY_NO_AUTO_INSTALL")))
                {
                    Fail("未找到内置 uv 组件（已禁用自动安装），请重新安装 FireFlyCCW。", 1);
                    return false;
                }

                EmitProgress(6, "正在下载安装工具 uv…", "首次运行需要联网下载 uv 组件，请稍候…", true, false);
                EmitLog("[FireFlyCCW] uv not found; installing via https://astral.sh/uv/install.ps1");
                if (!InstallUvWithPowerShell())
                {
                    if (_cancelled) return false;
                    Fail("自动安装 uv 失败，请检查网络连接或代理设置后重试。", 1);
                    return false;
                }
                uvBin = FindUv();
                if (string.IsNullOrEmpty(uvBin))
                {
                    Fail("自动安装 uv 后仍未检测到可执行文件，请检查网络或安全软件拦截。", 1);
                    return false;
                }
            }

            EmitLog("Using uv: " + uvBin);
            RunCommand(uvBin, new string[] { "--version" }, null, null);
            if (_cancelled) return false;

            // Stage 2: Create/update .venv
            EmitProgress(12, "正在创建独立 Python " + _ctx.PyVersion + " 运行环境…", "不会影响你电脑上已有的 Python 环境", true, false);
            string venvFlag = _ctx.Options.ForceRepair ? "--clear" : "--allow-existing";
            Dictionary<string, string> uvEnv = BuildUvEnvironment();
            int venvRc;
            if (File.Exists(_ctx.BundledPython))
            {
                EmitLog("[FireFlyCCW] Using bundled standalone Python: " + _ctx.BundledPython);
                venvRc = RunCommand(
                    uvBin,
                    new string[] { "venv", "--python", _ctx.BundledPython, "--no-python-downloads", venvFlag, _ctx.VenvDir },
                    uvEnv,
                    null
                );
            }
            else
            {
                if (!uvEnv.ContainsKey("UV_PYTHON_DOWNLOADS"))
                {
                    uvEnv["UV_PYTHON_DOWNLOADS"] = "automatic";
                }
                EmitLog("[FireFlyCCW] Creating/updating virtual environment via uv-managed Python");
                venvRc = RunCommand(
                    uvBin,
                    new string[] { "venv", "--python", _ctx.PyVersion, venvFlag, _ctx.VenvDir },
                    uvEnv,
                    null
                );
            }
            if (_cancelled) return false;
            if (venvRc != 0)
            {
                Fail("创建 Python 运行环境失败（退出码 " + venvRc + "），请检查磁盘空间、杀毒软件或网络连接后重试。", venvRc);
                return false;
            }

            // Stage 3: Install locked dependencies via custom index or CN mirrors
            EmitProgress(18, "正在下载运行依赖…", "首次启动一般耗时 15–60 秒，请保持窗口打开", false, false);
            bool depsOk = InstallDependencies(uvBin, uvEnv);
            if (_cancelled) return false;
            if (!depsOk)
            {
                Fail("从所有镜像源下载运行依赖均失败，请检查网络连接（或关闭异常代理）后点击重试。", ExitCode == 0 ? 1 : ExitCode);
                return false;
            }

            // Stage 4: Install FireFlyCCW wheel
            EmitProgress(90, "正在安装 FireFlyCCW 主程序…", Path.GetFileName(_ctx.WheelFile), true, false);
            EmitLog("[FireFlyCCW] Installing application wheel: " + _ctx.WheelFile);
            int wheelRc = RunCommand(
                uvBin,
                new string[] { "pip", "install", "--python", _ctx.VenvPython, "--no-deps", "--force-reinstall", _ctx.WheelFile },
                uvEnv,
                null
            );
            if (_cancelled) return false;
            if (wheelRc != 0)
            {
                Fail("安装 FireFlyCCW 主程序包失败（退出码 " + wheelRc + "），请点击重试或查看日志。", wheelRc);
                return false;
            }

            // Write env stamp
            EmitProgress(96, "正在完成初始化配置…", "保存环境校验标记", false, false);
            try
            {
                File.Copy(_ctx.StampFile, _ctx.VenvStamp, true);
                if (_ctx.Options.ForceRepair && File.Exists(_ctx.BundledPythonStamp))
                {
                    File.Delete(_ctx.BundledPythonStamp);
                }
            }
            catch (Exception ex)
            {
                EmitLog("[FireFlyCCW] Warning: stamp copy failed: " + ex.Message);
            }

            ResolvedPython = _ctx.VenvPython;
            ExitCode = 0;
            EmitLog("[FireFlyCCW] Environment setup completed successfully.");
            EmitProgress(100, "运行环境准备完成！", "正在唤醒流萤桌面端…", false, false);
            return true;
        }

        private bool TryApplyPendingWheel()
        {
            EmitProgress(20, "正在应用版本热更新…", "离线更新主程序包，请稍候", true, false);
            string pendingName = "";
            try
            {
                string[] lines = File.ReadAllLines(_ctx.PendingWheelFile, Encoding.UTF8);
                if (lines.Length > 0) pendingName = lines[0].Trim();
            }
            catch
            {
                pendingName = "";
            }

            if (string.IsNullOrEmpty(pendingName)
                || pendingName.IndexOf('\\') >= 0
                || pendingName.IndexOf('/') >= 0
                || pendingName.IndexOf("..", StringComparison.Ordinal) >= 0)
            {
                TryDeleteFile(_ctx.PendingWheelFile);
                return false;
            }

            string wheelPath = Path.Combine(_ctx.AppDir, pendingName);
            if (!File.Exists(wheelPath))
            {
                TryDeleteFile(_ctx.PendingWheelFile);
                return false;
            }

            string targetPy = null;
            string targetStamp = null;
            if (File.Exists(_ctx.BundledPython) && File.Exists(_ctx.BundledPythonStamp))
            {
                targetPy = _ctx.BundledPython;
                targetStamp = _ctx.BundledPythonStamp;
            }
            else if (File.Exists(_ctx.VenvPython))
            {
                targetPy = _ctx.VenvPython;
                targetStamp = _ctx.VenvStamp;
            }
            else
            {
                TryDeleteFile(_ctx.PendingWheelFile);
                return false;
            }

            string uvBin = FindUv();
            if (string.IsNullOrEmpty(uvBin))
            {
                EmitLog("[FireFlyCCW] Pending offline wheel apply skipped: uv not found.");
                TryDeleteFile(_ctx.PendingWheelFile);
                return false;
            }

            string pendingCache = Path.Combine(_ctx.AppDir, ".uv-pending-cache");
            EmitProgress(55, "正在应用版本热更新…", pendingName, true, false);
            int rc = RunCommand(
                uvBin,
                new string[]
                {
                    "pip", "install",
                    "--python", targetPy,
                    "--break-system-packages",
                    "--offline",
                    "--link-mode=copy",
                    "--cache-dir", pendingCache,
                    "--no-deps",
                    "--reinstall",
                    wheelPath
                },
                BuildUvEnvironment(),
                null
            );

            try
            {
                if (Directory.Exists(pendingCache))
                {
                    Directory.Delete(pendingCache, true);
                }
            }
            catch
            {
                // ignore temp cache cleanup failure
            }

            if (rc != 0)
            {
                EmitLog("[FireFlyCCW] Pending offline wheel apply failed; falling back to environment check.");
                TryDeleteFile(_ctx.PendingWheelFile);
                return false;
            }

            try
            {
                File.Copy(_ctx.StampFile, targetStamp, true);
            }
            catch
            {
                // ignore
            }
            TryDeleteFile(_ctx.PendingWheelFile);
            ResolvedPython = targetPy;
            EmitLog("[FireFlyCCW] Applied pending offline wheel update successfully.");
            return true;
        }

        private bool InstallDependencies(string uvBin, Dictionary<string, string> uvEnv)
        {
            string uvDefaultIndex = (Environment.GetEnvironmentVariable("UV_DEFAULT_INDEX") ?? "").Trim();
            string uvIndexUrl = (Environment.GetEnvironmentVariable("UV_INDEX_URL") ?? "").Trim();
            string pipIndexUrl = (Environment.GetEnvironmentVariable("PIP_INDEX_URL") ?? "").Trim();

            if (!string.IsNullOrEmpty(uvDefaultIndex) || !string.IsNullOrEmpty(uvIndexUrl))
            {
                EmitLog("[FireFlyCCW] Installing locked runtime dependencies using user-configured UV index");
                int rc = RunUvPipInstall(uvBin, uvEnv, null, "自定义镜像源");
                ExitCode = rc;
                return rc == 0;
            }

            if (!string.IsNullOrEmpty(pipIndexUrl))
            {
                EmitLog("[FireFlyCCW] Installing locked runtime dependencies using PIP_INDEX_URL: " + pipIndexUrl);
                int rc = RunUvPipInstall(uvBin, uvEnv, pipIndexUrl, DescribeMirror(pipIndexUrl));
                ExitCode = rc;
                return rc == 0;
            }

            List<MirrorEntry> mirrors = GetMirrorList();
            int lastRc = 1;
            for (int i = 0; i < mirrors.Count; i++)
            {
                if (_cancelled) return false;
                MirrorEntry mirror = mirrors[i];
                string stagePrefix = string.Format("正在从{0}下载运行依赖…", mirror.Label);
                EmitProgress(20, stagePrefix, "正在解析依赖清单（" + (i + 1) + "/" + mirrors.Count + "）", false, false);
                EmitLog("[FireFlyCCW] Trying PyPI mirror: " + mirror.Url);
                int rc = RunUvPipInstall(uvBin, uvEnv, mirror.Url, mirror.Label);
                if (rc == 0)
                {
                    ExitCode = 0;
                    return true;
                }
                lastRc = rc;
                if (i + 1 < mirrors.Count && !_cancelled)
                {
                    EmitLog("[FireFlyCCW] Mirror failed with exit code " + rc + "; trying next mirror...");
                    EmitProgress(
                        20,
                        mirror.Label + "连接失败，正在切换至" + mirrors[i + 1].Label + "…",
                        "自动国内镜像容灾重试中",
                        true,
                        false
                    );
                }
            }
            ExitCode = lastRc;
            return false;
        }

        private int RunUvPipInstall(string uvBin, Dictionary<string, string> uvEnv, string indexUrl, string mirrorLabel)
        {
            List<string> args = new List<string>();
            args.Add("pip");
            args.Add("install");
            args.Add("--python");
            args.Add(_ctx.VenvPython);
            args.Add("--requirement");
            args.Add(_ctx.ReqFile);
            string qtExclude = Path.Combine(_ctx.AppDir, "qt", "exclude.txt");
            if (File.Exists(qtExclude))
            {
                args.Add("--excludes");
                args.Add(qtExclude);
            }
            if (!string.IsNullOrEmpty(indexUrl))
            {
                args.Add("--default-index");
                args.Add(indexUrl);
            }

            int expectedCount = CountRequirementsLines(_ctx.ReqFile);
            int totalPackages = expectedCount > 0 ? expectedCount : 80;
            int downloadedCount = 0;
            int installedPlusCount = 0;
            int currentPercent = 20;
            string currentStage = "正在从" + mirrorLabel + "下载运行依赖…";

            Action<string> lineHandler = delegate(string line)
            {
                if (string.IsNullOrEmpty(line)) return;
                Match mResolved = ResolvedRe.Match(line);
                if (mResolved.Success)
                {
                    int n;
                    if (int.TryParse(mResolved.Groups[1].Value, out n) && n > 0)
                    {
                        totalPackages = n;
                    }
                    if (currentPercent < 28) currentPercent = 28;
                    EmitProgress(currentPercent, currentStage, string.Format("已解析 {0} 个组件，正在下载…", totalPackages), false, false);
                    return;
                }

                Match mDownloading = DownloadingPkgRe.Match(line);
                if (mDownloading.Success)
                {
                    downloadedCount++;
                    int calc = 28 + (int)(44.0 * Math.Min(downloadedCount, totalPackages) / Math.Max(1, totalPackages));
                    if (calc > currentPercent) currentPercent = Math.Min(74, calc);
                    EmitProgress(currentPercent, currentStage, "正在下载 " + mDownloading.Groups[1].Value, false, false);
                    return;
                }

                Match mDownloaded = DownloadedRe.Match(line);
                if (mDownloaded.Success)
                {
                    if (currentPercent < 76) currentPercent = 76;
                    EmitProgress(currentPercent, "正在解压并安装运行组件…", "已下载 " + mDownloaded.Groups[1].Value + " 个组件", false, false);
                    return;
                }

                Match mPrepared = PreparedRe.Match(line);
                if (mPrepared.Success)
                {
                    if (currentPercent < 78) currentPercent = 78;
                    EmitProgress(currentPercent, "正在解压并安装运行组件…", "已准备 " + mPrepared.Groups[1].Value + " 个组件", false, false);
                    return;
                }

                Match mInstalled = InstalledRe.Match(line);
                if (mInstalled.Success)
                {
                    if (currentPercent < 87) currentPercent = 87;
                    EmitProgress(currentPercent, "依赖组件安装完成", "已安装 " + mInstalled.Groups[1].Value + " 个组件", false, false);
                    return;
                }

                Match mPlus = PlusPkgRe.Match(line);
                if (mPlus.Success)
                {
                    installedPlusCount++;
                    int calc = 78 + (int)(10.0 * Math.Min(installedPlusCount, totalPackages) / Math.Max(1, totalPackages));
                    if (calc > currentPercent) currentPercent = Math.Min(88, calc);
                    EmitProgress(
                        currentPercent,
                        "正在安装运行组件…",
                        string.Format("已安装 {0} ({1}/{2})", mPlus.Groups[1].Value, Math.Min(installedPlusCount, totalPackages), totalPackages),
                        false,
                        false
                    );
                }
            };

            return RunCommand(uvBin, args.ToArray(), uvEnv, lineHandler);
        }

        private List<MirrorEntry> GetMirrorList()
        {
            List<MirrorEntry> list = new List<MirrorEntry>();
            string custom = (Environment.GetEnvironmentVariable("FIREFLY_PYPI_MIRRORS") ?? "").Trim();
            if (!string.IsNullOrEmpty(custom))
            {
                string[] parts = custom.Split(new char[] { ' ', '\t', ';', ',' }, StringSplitOptions.RemoveEmptyEntries);
                for (int i = 0; i < parts.Length; i++)
                {
                    list.Add(new MirrorEntry(parts[i], DescribeMirror(parts[i])));
                }
                return list;
            }

            list.Add(new MirrorEntry("https://pypi.tuna.tsinghua.edu.cn/simple", "清华大学镜像源"));
            list.Add(new MirrorEntry("https://mirrors.aliyun.com/pypi/simple/", "阿里云镜像源"));
            list.Add(new MirrorEntry("https://mirrors.cloud.tencent.com/pypi/simple", "腾讯云镜像源"));
            list.Add(new MirrorEntry("https://pypi.org/simple", "PyPI 官方源"));
            return list;
        }

        private static string DescribeMirror(string url)
        {
            string lower = (url ?? "").ToLowerInvariant();
            if (lower.Contains("tsinghua")) return "清华大学镜像源";
            if (lower.Contains("aliyun")) return "阿里云镜像源";
            if (lower.Contains("tencent")) return "腾讯云镜像源";
            if (lower.Contains("pypi.org")) return "PyPI 官方源";
            return "镜像源";
        }

        private static int CountRequirementsLines(string reqPath)
        {
            try
            {
                int count = 0;
                string[] lines = File.ReadAllLines(reqPath, Encoding.UTF8);
                for (int i = 0; i < lines.Length; i++)
                {
                    string s = lines[i].Trim();
                    if (!string.IsNullOrEmpty(s) && !s.StartsWith("#") && !s.StartsWith("-"))
                    {
                        count++;
                    }
                }
                return count;
            }
            catch
            {
                return 0;
            }
        }

        private Dictionary<string, string> BuildUvEnvironment()
        {
            Dictionary<string, string> env = new Dictionary<string, string>(StringComparer.OrdinalIgnoreCase);
            if (string.IsNullOrEmpty(Environment.GetEnvironmentVariable("UV_HTTP_TIMEOUT")))
            {
                env["UV_HTTP_TIMEOUT"] = "60";
            }
            env["PYTHONUTF8"] = "1";
            env["PYTHONIOENCODING"] = "utf-8";
            env["NO_COLOR"] = "1";
            env["CLICOLOR"] = "0";
            if (!string.IsNullOrEmpty(_ctx.DataDirOverride))
            {
                env["FIREFLY_DATA_DIR"] = _ctx.DataDirOverride;
            }
            return env;
        }

        private bool InstallUvWithPowerShell()
        {
            string ps = FindOnPath("powershell.exe");
            if (string.IsNullOrEmpty(ps))
            {
                string sysPs = Path.Combine(
                    Environment.GetFolderPath(Environment.SpecialFolder.System),
                    @"WindowsPowerShell\v1.0\powershell.exe"
                );
                if (File.Exists(sysPs)) ps = sysPs;
            }
            if (string.IsNullOrEmpty(ps)) return false;

            int rc = RunCommand(
                ps,
                new string[] { "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", "irm https://astral.sh/uv/install.ps1 | iex" },
                null,
                null
            );
            EmitLog("[FireFlyCCW] uv installer exited with code " + rc + ".");
            return rc == 0;
        }

        private string FindUv()
        {
            if (File.Exists(_ctx.BundledUv)) return _ctx.BundledUv;

            string onPath = FindOnPath("uv.exe");
            if (!string.IsNullOrEmpty(onPath)) return onPath;
            onPath = FindOnPath("uv.cmd");
            if (!string.IsNullOrEmpty(onPath)) return onPath;

            string userProfile = Environment.GetFolderPath(Environment.SpecialFolder.UserProfile);
            if (string.IsNullOrEmpty(userProfile)) userProfile = Environment.GetEnvironmentVariable("USERPROFILE") ?? "";
            string localAppData = Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData);
            if (string.IsNullOrEmpty(localAppData)) localAppData = Environment.GetEnvironmentVariable("LOCALAPPDATA") ?? "";

            string[] candidates = new string[]
            {
                Path.Combine(userProfile, ".local", "bin", "uv.exe"),
                Path.Combine(userProfile, ".cargo", "bin", "uv.exe"),
                Path.Combine(localAppData, "Programs", "uv", "uv.exe")
            };
            for (int i = 0; i < candidates.Length; i++)
            {
                if (File.Exists(candidates[i])) return candidates[i];
            }
            return null;
        }

        private static string FindOnPath(string fileName)
        {
            string pathEnv = Environment.GetEnvironmentVariable("PATH") ?? "";
            string[] dirs = pathEnv.Split(new char[] { ';' }, StringSplitOptions.RemoveEmptyEntries);
            for (int i = 0; i < dirs.Length; i++)
            {
                string dir = dirs[i].Trim().Trim('"');
                if (string.IsNullOrEmpty(dir)) continue;
                try
                {
                    string full = Path.Combine(dir, fileName);
                    if (File.Exists(full)) return full;
                }
                catch
                {
                    // ignore invalid PATH segments
                }
            }
            return null;
        }

        private static bool StampsMatch(string stampA, string stampB)
        {
            try
            {
                byte[] a = File.ReadAllBytes(stampA);
                byte[] b = File.ReadAllBytes(stampB);
                if (a.Length != b.Length) return false;
                for (int i = 0; i < a.Length; i++)
                {
                    if (a[i] != b[i]) return false;
                }
                return true;
            }
            catch
            {
                return false;
            }
        }

        private bool ProbePython(string pythonExe, string code)
        {
            try
            {
                ProcessStartInfo psi = new ProcessStartInfo();
                psi.FileName = pythonExe;
                psi.Arguments = "-c " + QuoteArg(code);
                psi.WorkingDirectory = _ctx.BundleRoot;
                psi.UseShellExecute = false;
                psi.CreateNoWindow = true;
                psi.RedirectStandardOutput = true;
                psi.RedirectStandardError = true;
                using (Process p = Process.Start(psi))
                {
                    if (p == null) return false;
                    if (!p.WaitForExit(10000))
                    {
                        KillProcessTree(p);
                        return false;
                    }
                    return p.ExitCode == 0;
                }
            }
            catch
            {
                return false;
            }
        }

        private int RunCommand(string executable, string[] args, Dictionary<string, string> extraEnv, Action<string> onOutputLine)
        {
            ProcessStartInfo psi = new ProcessStartInfo();
            string ext = (Path.GetExtension(executable) ?? "").ToLowerInvariant();
            if (ext == ".cmd" || ext == ".bat")
            {
                psi.FileName = Environment.GetEnvironmentVariable("COMSPEC") ?? "cmd.exe";
                psi.Arguments = "/c \"\"" + executable + "\" " + JoinArgs(args) + "\"";
            }
            else
            {
                psi.FileName = executable;
                psi.Arguments = JoinArgs(args);
            }
            psi.WorkingDirectory = _ctx.BundleRoot;
            psi.UseShellExecute = false;
            psi.CreateNoWindow = true;
            psi.RedirectStandardOutput = true;
            psi.RedirectStandardError = true;
            psi.StandardOutputEncoding = Encoding.UTF8;
            psi.StandardErrorEncoding = Encoding.UTF8;

            if (extraEnv != null)
            {
                foreach (KeyValuePair<string, string> kv in extraEnv)
                {
                    psi.EnvironmentVariables[kv.Key] = kv.Value;
                }
            }

            try
            {
                using (Process proc = new Process())
                {
                    proc.StartInfo = psi;
                    proc.OutputDataReceived += delegate(object sender, DataReceivedEventArgs e)
                    {
                        if (e.Data == null) return;
                        EmitLog(e.Data);
                        if (onOutputLine != null) onOutputLine(e.Data);
                    };
                    proc.ErrorDataReceived += delegate(object sender, DataReceivedEventArgs e)
                    {
                        if (e.Data == null) return;
                        EmitLog(e.Data);
                        if (onOutputLine != null) onOutputLine(e.Data);
                    };

                    lock (_procLock)
                    {
                        if (_cancelled) return 1;
                        _activeProcess = proc;
                    }

                    proc.Start();
                    proc.BeginOutputReadLine();
                    proc.BeginErrorReadLine();
                    proc.WaitForExit();
                    proc.WaitForExit(); // flush async output handlers

                    lock (_procLock)
                    {
                        _activeProcess = null;
                    }
                    return proc.ExitCode;
                }
            }
            catch (Exception ex)
            {
                lock (_procLock)
                {
                    _activeProcess = null;
                }
                EmitLog("[FireFlyCCW] Command execution error: " + ex.Message);
                return 1;
            }
        }

        public int LaunchDesktop(bool waitForExit)
        {
            if (string.IsNullOrEmpty(ResolvedPython) || !File.Exists(ResolvedPython))
            {
                Fail("未找到可用的 Python 解释器，请尝试运行环境修复。", 1);
                return 1;
            }

            string targetExe = ResolvedPython;
            if (!waitForExit)
            {
                string pythonw = Path.Combine(Path.GetDirectoryName(ResolvedPython) ?? "", "pythonw.exe");
                if (File.Exists(pythonw))
                {
                    targetExe = pythonw;
                }
            }

            List<string> args = new List<string>();
            args.Add("-m");
            args.Add("fireflyccw.cli");
            args.Add("desktop");
            for (int i = 0; i < _ctx.Options.PassthroughArgs.Count; i++)
            {
                args.Add(_ctx.Options.PassthroughArgs[i]);
            }

            EmitLog("[FireFlyCCW] Launching fireflyccw.cli desktop via " + targetExe);

            ProcessStartInfo psi = new ProcessStartInfo();
            psi.FileName = targetExe;
            psi.Arguments = JoinArgs(args.ToArray());
            psi.WorkingDirectory = _ctx.BundleRoot;
            psi.UseShellExecute = false;
            psi.CreateNoWindow = true;
            psi.EnvironmentVariables["PYTHONUTF8"] = "1";
            psi.EnvironmentVariables["PYTHONIOENCODING"] = "utf-8";
            if (!string.IsNullOrEmpty(_ctx.DataDirOverride))
            {
                psi.EnvironmentVariables["FIREFLY_DATA_DIR"] = _ctx.DataDirOverride;
            }

            if (waitForExit)
            {
                psi.RedirectStandardOutput = true;
                psi.RedirectStandardError = true;
                psi.StandardOutputEncoding = Encoding.UTF8;
                psi.StandardErrorEncoding = Encoding.UTF8;
            }

            try
            {
                Process proc = new Process();
                proc.StartInfo = psi;
                if (waitForExit)
                {
                    proc.OutputDataReceived += delegate(object s, DataReceivedEventArgs e)
                    {
                        if (e.Data != null) EmitLog(e.Data);
                    };
                    proc.ErrorDataReceived += delegate(object s, DataReceivedEventArgs e)
                    {
                        if (e.Data != null) EmitLog(e.Data);
                    };
                }

                proc.Start();
                if (waitForExit)
                {
                    proc.BeginOutputReadLine();
                    proc.BeginErrorReadLine();
                    proc.WaitForExit();
                    proc.WaitForExit();
                    int code = proc.ExitCode;
                    EmitLog("[FireFlyCCW] Process exited with code " + code + ".");
                    proc.Dispose();
                    return code;
                }

                // Wait briefly to catch immediate launch failures without holding a handle forever
                if (proc.WaitForExit(1800))
                {
                    int earlyCode = proc.ExitCode;
                    proc.Dispose();
                    if (earlyCode != 0)
                    {
                        EmitLog("[FireFlyCCW] Desktop exited immediately with code " + earlyCode + ".");
                        Fail("桌面端启动失败（退出码 " + earlyCode + "），请打开日志目录查看 desktop-error.log。", earlyCode);
                        return earlyCode;
                    }
                    return 0;
                }

                proc.Dispose();
                return 0;
            }
            catch (Exception ex)
            {
                EmitLog("[FireFlyCCW] Failed to start desktop process: " + ex.Message);
                Fail("无法启动桌面端进程：" + ex.Message, 1);
                return 1;
            }
        }

        private void Fail(string message, int code)
        {
            LastErrorMessage = message;
            ExitCode = code == 0 ? 1 : code;
            EmitLog("[FireFlyCCW] ERROR: " + message);
            EmitProgress(100, "准备环境时遇到问题", message, false, true);
        }

        private static void TryDeleteFile(string path)
        {
            try
            {
                if (File.Exists(path)) File.Delete(path);
            }
            catch
            {
                // ignore
            }
        }

        private static void KillProcessTree(Process proc)
        {
            try
            {
                if (proc.HasExited) return;
                int pid = proc.Id;
                try
                {
                    ProcessStartInfo tk = new ProcessStartInfo("taskkill", "/T /F /PID " + pid);
                    tk.UseShellExecute = false;
                    tk.CreateNoWindow = true;
                    using (Process killer = Process.Start(tk))
                    {
                        if (killer != null) killer.WaitForExit(3000);
                    }
                }
                catch
                {
                    // fallback
                }
                if (!proc.HasExited)
                {
                    proc.Kill();
                }
            }
            catch
            {
                // ignore
            }
        }

        internal static string JoinArgs(string[] args)
        {
            if (args == null || args.Length == 0) return "";
            StringBuilder sb = new StringBuilder();
            for (int i = 0; i < args.Length; i++)
            {
                if (i > 0) sb.Append(' ');
                sb.Append(QuoteArg(args[i]));
            }
            return sb.ToString();
        }

        internal static string QuoteArg(string arg)
        {
            if (arg == null) return "\"\"";
            if (arg.Length > 0 && arg.IndexOfAny(new char[] { ' ', '\t', '\n', '\v', '"' }) < 0)
            {
                return arg;
            }
            StringBuilder sb = new StringBuilder();
            sb.Append('"');
            int backslashes = 0;
            for (int i = 0; i < arg.Length; i++)
            {
                char c = arg[i];
                if (c == '\\')
                {
                    backslashes++;
                }
                else if (c == '"')
                {
                    sb.Append('\\', backslashes * 2 + 1);
                    sb.Append('"');
                    backslashes = 0;
                }
                else
                {
                    if (backslashes > 0)
                    {
                        sb.Append('\\', backslashes);
                        backslashes = 0;
                    }
                    sb.Append(c);
                }
            }
            if (backslashes > 0)
            {
                sb.Append('\\', backslashes * 2);
            }
            sb.Append('"');
            return sb.ToString();
        }
    }

    internal sealed class FireflyProgressBar : Control
    {
        private float _value;
        private float _shimmerOffset;
        private bool _indeterminate;
        private bool _isError;

        public float Value
        {
            get { return _value; }
            set
            {
                float clamped = Math.Max(0f, Math.Min(100f, value));
                if (Math.Abs(_value - clamped) > 0.05f)
                {
                    _value = clamped;
                    Invalidate();
                }
            }
        }

        public bool Indeterminate
        {
            get { return _indeterminate; }
            set
            {
                if (_indeterminate != value)
                {
                    _indeterminate = value;
                    Invalidate();
                }
            }
        }

        public bool IsError
        {
            get { return _isError; }
            set
            {
                if (_isError != value)
                {
                    _isError = value;
                    Invalidate();
                }
            }
        }

        public FireflyProgressBar()
        {
            SetStyle(
                ControlStyles.AllPaintingInWmPaint
                | ControlStyles.OptimizedDoubleBuffer
                | ControlStyles.ResizeRedraw
                | ControlStyles.UserPaint,
                true
            );
            Height = 12;
        }

        public void AdvanceAnimation()
        {
            _shimmerOffset += 0.035f;
            if (_shimmerOffset > 1.35f) _shimmerOffset = -0.35f;
            Invalidate();
        }

        protected override void OnPaint(PaintEventArgs e)
        {
            Graphics g = e.Graphics;
            g.SmoothingMode = SmoothingMode.AntiAlias;
            g.Clear(BackColor);

            RectangleF track = new RectangleF(0.5f, 0.5f, Math.Max(4f, Width - 1f), Math.Max(4f, Height - 1f));
            float radius = track.Height / 2f;

            using (GraphicsPath trackPath = CreateRoundedRect(track, radius))
            using (SolidBrush trackBrush = new SolidBrush(Color.FromArgb(24, 39, 54)))
            using (Pen borderPen = new Pen(Color.FromArgb(39, 63, 82), 1f))
            {
                g.FillPath(trackBrush, trackPath);
                g.DrawPath(borderPen, trackPath);

                Region oldClip = g.Clip;
                g.SetClip(trackPath, CombineMode.Intersect);

                if (_isError)
                {
                    using (SolidBrush errBrush = new SolidBrush(Color.FromArgb(238, 107, 110)))
                    {
                        g.FillRectangle(errBrush, track);
                    }
                }
                else if (_indeterminate && _value < 12f)
                {
                    float segW = track.Width * 0.34f;
                    float segX = (_shimmerOffset * (track.Width + segW)) - segW;
                    RectangleF segRect = new RectangleF(segX, track.Y, segW, track.Height);
                    using (LinearGradientBrush segBrush = new LinearGradientBrush(
                        segRect,
                        Color.FromArgb(30, 61, 232, 176),
                        Color.FromArgb(255, 100, 244, 200),
                        LinearGradientMode.Horizontal))
                    {
                        ColorBlend cb = new ColorBlend();
                        cb.Colors = new Color[]
                        {
                            Color.FromArgb(0, 61, 232, 176),
                            Color.FromArgb(235, 61, 232, 176),
                            Color.FromArgb(255, 128, 248, 212),
                            Color.FromArgb(0, 61, 232, 176)
                        };
                        cb.Positions = new float[] { 0f, 0.35f, 0.65f, 1f };
                        segBrush.InterpolationColors = cb;
                        g.FillRectangle(segBrush, segRect);
                    }
                }
                else
                {
                    float fillW = Math.Max(track.Height, track.Width * (_value / 100f));
                    if (_value > 0.1f)
                    {
                        RectangleF fillRect = new RectangleF(track.X, track.Y, Math.Min(track.Width, fillW), track.Height);
                        using (GraphicsPath fillPath = CreateRoundedRect(fillRect, radius))
                        using (LinearGradientBrush fillBrush = new LinearGradientBrush(
                            new RectangleF(0, 0, Math.Max(2f, track.Width), track.Height),
                            Color.FromArgb(46, 204, 158),
                            Color.FromArgb(108, 245, 206),
                            LinearGradientMode.Horizontal))
                        {
                            g.FillPath(fillBrush, fillPath);

                            // Subtle moving sheen while actively working (< 100%)
                            if (_value < 99.5f)
                            {
                                float sheenW = Math.Max(42f, track.Width * 0.22f);
                                float sheenX = (_shimmerOffset * (fillRect.Width + sheenW)) - sheenW;
                                RectangleF sheenRect = new RectangleF(sheenX, fillRect.Y, sheenW, fillRect.Height);
                                Region fillClipPrev = g.Clip;
                                g.SetClip(fillPath, CombineMode.Intersect);
                                using (LinearGradientBrush sheenBrush = new LinearGradientBrush(
                                    sheenRect,
                                    Color.FromArgb(0, 255, 255, 255),
                                    Color.FromArgb(0, 255, 255, 255),
                                    LinearGradientMode.Horizontal))
                                {
                                    ColorBlend cb = new ColorBlend();
                                    cb.Colors = new Color[]
                                    {
                                        Color.FromArgb(0, 255, 255, 255),
                                        Color.FromArgb(95, 255, 255, 255),
                                        Color.FromArgb(0, 255, 255, 255)
                                    };
                                    cb.Positions = new float[] { 0f, 0.5f, 1f };
                                    sheenBrush.InterpolationColors = cb;
                                    g.FillRectangle(sheenBrush, sheenRect);
                                }
                                g.Clip = fillClipPrev;
                            }
                        }
                    }
                }

                g.Clip = oldClip;
            }
        }

        private static GraphicsPath CreateRoundedRect(RectangleF bounds, float radius)
        {
            float d = Math.Min(radius * 2f, Math.Min(bounds.Width, bounds.Height));
            GraphicsPath path = new GraphicsPath();
            if (d <= 0.5f)
            {
                path.AddRectangle(bounds);
                return path;
            }
            path.AddArc(bounds.X, bounds.Y, d, d, 180, 90);
            path.AddArc(bounds.Right - d, bounds.Y, d, d, 270, 90);
            path.AddArc(bounds.Right - d, bounds.Bottom - d, d, d, 0, 90);
            path.AddArc(bounds.X, bounds.Bottom - d, d, d, 90, 90);
            path.CloseFigure();
            return path;
        }
    }

    internal sealed class CircularAvatarBox : Control
    {
        private Image _image;

        public CircularAvatarBox(Image image)
        {
            _image = image;
            SetStyle(
                ControlStyles.AllPaintingInWmPaint
                | ControlStyles.OptimizedDoubleBuffer
                | ControlStyles.ResizeRedraw
                | ControlStyles.UserPaint,
                true
            );
        }

        protected override void OnPaint(PaintEventArgs e)
        {
            Graphics g = e.Graphics;
            g.SmoothingMode = SmoothingMode.AntiAlias;
            g.InterpolationMode = InterpolationMode.HighQualityBicubic;
            g.Clear(BackColor);

            RectangleF outer = new RectangleF(1.5f, 1.5f, Width - 3f, Height - 3f);
            RectangleF inner = new RectangleF(3.5f, 3.5f, Width - 7f, Height - 7f);

            using (GraphicsPath clip = new GraphicsPath())
            {
                clip.AddEllipse(inner);
                Region old = g.Clip;
                g.SetClip(clip, CombineMode.Intersect);
                if (_image != null)
                {
                    g.DrawImage(_image, inner);
                }
                else
                {
                    using (SolidBrush bg = new SolidBrush(Color.FromArgb(26, 46, 62)))
                    {
                        g.FillEllipse(bg, inner);
                    }
                }
                g.Clip = old;
            }

            using (Pen ring = new Pen(Color.FromArgb(61, 232, 176), 2f))
            {
                g.DrawEllipse(ring, outer);
            }
        }

        protected override void Dispose(bool disposing)
        {
            if (disposing && _image != null)
            {
                _image.Dispose();
                _image = null;
            }
            base.Dispose(disposing);
        }
    }

    internal sealed class SetupProgressForm : Form
    {
        private readonly LauncherContext _ctx;
        private readonly SetupEngine _engine;
        private readonly bool _previewOnly;

        private readonly Label _titleLabel;
        private readonly Label _subtitleLabel;
        private readonly Label _stageLabel;
        private readonly Label _percentLabel;
        private readonly FireflyProgressBar _progressBar;
        private readonly Label _detailLabel;
        private readonly Label _elapsedLabel;
        private readonly Button _toggleLogBtn;
        private readonly Button _retryBtn;
        private readonly Button _openLogBtn;
        private readonly Button _cancelBtn;
        private readonly TextBox _logBox;
        private readonly System.Windows.Forms.Timer _animTimer;

        private int _collapsedClientHeight;
        private int _expandedClientHeight;
        private bool _logExpanded;
        private bool _running;
        private bool _completedSuccess;
        private float _targetPercent;
        private float _displayPercent;
        private DateTime _startedAt;

        public int FinalExitCode { get; private set; }

        public SetupProgressForm(LauncherContext ctx, bool previewOnly)
        {
            _ctx = ctx;
            _previewOnly = previewOnly;
            FinalExitCode = 1;

            _engine = new SetupEngine(ctx, OnEngineProgress, OnEngineLogLine);

            // Colors matching FireFlyCCW dark theme
            Color bgMain = Color.FromArgb(13, 21, 32);
            Color bgPanel = Color.FromArgb(18, 29, 43);
            Color textPrimary = Color.FromArgb(234, 244, 244);
            Color textSecondary = Color.FromArgb(143, 168, 184);
            Color accentMint = Color.FromArgb(61, 232, 176);

            AutoScaleMode = AutoScaleMode.Dpi;
            AutoScaleDimensions = new SizeF(96F, 96F);
            Text = "FireFlyCCW";
            FormBorderStyle = FormBorderStyle.FixedSingle;
            MaximizeBox = false;
            MinimizeBox = true;
            StartPosition = FormStartPosition.CenterScreen;
            BackColor = bgMain;
            ForeColor = textPrimary;
            Font = CreateUiFont(9.5f, FontStyle.Regular);
            DoubleBuffered = true;

            TryLoadWindowIcon();

            _collapsedClientHeight = 248;
            _expandedClientHeight = 412;
            ClientSize = new Size(520, _collapsedClientHeight);

            // Header avatar
            Image avatarImg = TryLoadAvatarImage();
            CircularAvatarBox avatar = new CircularAvatarBox(avatarImg);
            avatar.BackColor = bgMain;
            avatar.Bounds = new Rectangle(24, 22, 52, 52);
            Controls.Add(avatar);

            _titleLabel = new Label();
            _titleLabel.Text = ctx.Options.ForceRepair ? "FireFlyCCW 正在修复运行环境" : "FireFlyCCW 正在准备运行环境";
            _titleLabel.Font = CreateUiFont(13f, FontStyle.Bold);
            _titleLabel.ForeColor = textPrimary;
            _titleLabel.AutoSize = true;
            _titleLabel.Location = new Point(88, 24);
            Controls.Add(_titleLabel);

            _subtitleLabel = new Label();
            _subtitleLabel.Text = "首次启动会自动配置依赖组件，完成后将自动打开流萤桌面端";
            _subtitleLabel.Font = CreateUiFont(9f, FontStyle.Regular);
            _subtitleLabel.ForeColor = textSecondary;
            _subtitleLabel.AutoSize = false;
            _subtitleLabel.Bounds = new Rectangle(88, 52, 408, 20);
            Controls.Add(_subtitleLabel);

            // Progress area card
            Panel card = new Panel();
            card.BackColor = bgPanel;
            card.Bounds = new Rectangle(24, 92, 472, 98);
            card.Paint += delegate(object s, PaintEventArgs e)
            {
                using (Pen p = new Pen(Color.FromArgb(34, 56, 74), 1f))
                {
                    e.Graphics.DrawRectangle(p, 0, 0, card.Width - 1, card.Height - 1);
                }
            };
            Controls.Add(card);

            _stageLabel = new Label();
            _stageLabel.Text = "正在初始化…";
            _stageLabel.Font = CreateUiFont(10f, FontStyle.Bold);
            _stageLabel.ForeColor = textPrimary;
            _stageLabel.AutoSize = false;
            _stageLabel.AutoEllipsis = true;
            _stageLabel.Bounds = new Rectangle(16, 14, 376, 22);
            card.Controls.Add(_stageLabel);

            _percentLabel = new Label();
            _percentLabel.Text = "0%";
            _percentLabel.Font = CreateUiFont(10f, FontStyle.Bold);
            _percentLabel.ForeColor = accentMint;
            _percentLabel.TextAlign = ContentAlignment.MiddleRight;
            _percentLabel.AutoSize = false;
            _percentLabel.Bounds = new Rectangle(396, 14, 60, 22);
            card.Controls.Add(_percentLabel);

            _progressBar = new FireflyProgressBar();
            _progressBar.BackColor = bgPanel;
            _progressBar.Bounds = new Rectangle(16, 44, 440, 12);
            card.Controls.Add(_progressBar);

            _detailLabel = new Label();
            _detailLabel.Text = "正在准备内置 Python 与国内镜像源…";
            _detailLabel.Font = CreateUiFont(8.75f, FontStyle.Regular);
            _detailLabel.ForeColor = textSecondary;
            _detailLabel.AutoSize = false;
            _detailLabel.AutoEllipsis = true;
            _detailLabel.Bounds = new Rectangle(16, 66, 356, 20);
            card.Controls.Add(_detailLabel);

            _elapsedLabel = new Label();
            _elapsedLabel.Text = "0 秒";
            _elapsedLabel.Font = CreateUiFont(8.5f, FontStyle.Regular);
            _elapsedLabel.ForeColor = Color.FromArgb(112, 138, 156);
            _elapsedLabel.TextAlign = ContentAlignment.MiddleRight;
            _elapsedLabel.AutoSize = false;
            _elapsedLabel.Bounds = new Rectangle(376, 66, 80, 20);
            card.Controls.Add(_elapsedLabel);

            // Footer buttons
            _toggleLogBtn = CreateFlatButton("查看详细日志 ▾", Color.FromArgb(20, 32, 46), textSecondary, Color.FromArgb(40, 62, 80));
            _toggleLogBtn.Bounds = new Rectangle(24, 204, 122, 30);
            _toggleLogBtn.Click += delegate(object s, EventArgs e) { SetLogExpanded(!_logExpanded); };
            Controls.Add(_toggleLogBtn);

            _openLogBtn = CreateFlatButton("打开日志目录", Color.FromArgb(24, 39, 54), textPrimary, Color.FromArgb(52, 82, 102));
            _openLogBtn.Bounds = new Rectangle(216, 204, 104, 30);
            _openLogBtn.Visible = false;
            _openLogBtn.Click += delegate(object s, EventArgs e) { OpenLogFolder(); };
            Controls.Add(_openLogBtn);

            _retryBtn = CreateFlatButton("重试", accentMint, Color.FromArgb(9, 24, 20), accentMint);
            _retryBtn.Font = CreateUiFont(9.5f, FontStyle.Bold);
            _retryBtn.Bounds = new Rectangle(328, 204, 78, 30);
            _retryBtn.Visible = false;
            _retryBtn.Click += delegate(object s, EventArgs e) { StartSetupWorker(); };
            Controls.Add(_retryBtn);

            _cancelBtn = CreateFlatButton("取消", Color.FromArgb(24, 39, 54), textPrimary, Color.FromArgb(52, 82, 102));
            _cancelBtn.Bounds = new Rectangle(414, 204, 82, 30);
            _cancelBtn.Click += OnCancelClicked;
            Controls.Add(_cancelBtn);

            // Collapsible log viewer
            _logBox = new TextBox();
            _logBox.Multiline = true;
            _logBox.ReadOnly = true;
            _logBox.ScrollBars = ScrollBars.Vertical;
            _logBox.BackColor = Color.FromArgb(9, 15, 23);
            _logBox.ForeColor = Color.FromArgb(164, 192, 206);
            _logBox.BorderStyle = BorderStyle.FixedSingle;
            _logBox.Font = new Font("Consolas", 8.5f, FontStyle.Regular);
            _logBox.Bounds = new Rectangle(24, 248, 472, 148);
            _logBox.Visible = false;
            Controls.Add(_logBox);

            _animTimer = new System.Windows.Forms.Timer();
            _animTimer.Interval = 45;
            _animTimer.Tick += OnAnimTick;

            Shown += delegate(object s, EventArgs e)
            {
                _collapsedClientHeight = ClientSize.Height;
                _expandedClientHeight = Math.Max(_collapsedClientHeight + 120, _logBox.Bottom + _toggleLogBtn.Left);
                NativeMethods.TryEnableDarkTitleBar(Handle);
                if (_previewOnly)
                {
                    StartPreviewDemo();
                }
                else
                {
                    StartSetupWorker();
                }
            };

            FormClosing += OnFormClosing;
        }

        private static Font CreateUiFont(float size, FontStyle style)
        {
            try
            {
                return new Font("Microsoft YaHei UI", size, style);
            }
            catch
            {
                return new Font(SystemFonts.MessageBoxFont.FontFamily, size, style);
            }
        }

        private static Button CreateFlatButton(string text, Color bg, Color fg, Color border)
        {
            Button btn = new Button();
            btn.Text = text;
            btn.FlatStyle = FlatStyle.Flat;
            btn.BackColor = bg;
            btn.ForeColor = fg;
            btn.FlatAppearance.BorderColor = border;
            btn.FlatAppearance.BorderSize = 1;
            btn.Cursor = Cursors.Hand;
            btn.TabStop = false;
            return btn;
        }

        private void TryLoadWindowIcon()
        {
            try
            {
                if (File.Exists(_ctx.AvatarIco))
                {
                    Icon = new Icon(_ctx.AvatarIco);
                    return;
                }
                Icon extracted = Icon.ExtractAssociatedIcon(Assembly.GetExecutingAssembly().Location);
                if (extracted != null) Icon = extracted;
            }
            catch
            {
                // ignore icon load failure
            }
        }

        private Image TryLoadAvatarImage()
        {
            try
            {
                if (File.Exists(_ctx.AvatarPng))
                {
                    using (FileStream fs = new FileStream(_ctx.AvatarPng, FileMode.Open, FileAccess.Read, FileShare.ReadWrite))
                    {
                        return Image.FromStream(fs);
                    }
                }
                if (File.Exists(_ctx.AvatarIco))
                {
                    using (Icon ico = new Icon(_ctx.AvatarIco, 64, 64))
                    {
                        return ico.ToBitmap();
                    }
                }
            }
            catch
            {
                // ignore
            }
            return null;
        }

        private void SetLogExpanded(bool expanded)
        {
            _logExpanded = expanded;
            _logBox.Visible = expanded;
            _toggleLogBtn.Text = expanded ? "收起详细日志 ▴" : "查看详细日志 ▾";
            ClientSize = new Size(ClientSize.Width, expanded ? _expandedClientHeight : _collapsedClientHeight);
        }

        private void OpenLogFolder()
        {
            try
            {
                if (!Directory.Exists(_ctx.LogDir))
                {
                    Directory.CreateDirectory(_ctx.LogDir);
                }
                Process.Start("explorer.exe", _ctx.LogDir);
            }
            catch
            {
                // ignore
            }
        }

        private void StartSetupWorker()
        {
            if (_running) return;
            _running = true;
            _completedSuccess = false;
            _startedAt = DateTime.UtcNow;
            _targetPercent = 4f;
            _displayPercent = 2f;
            _progressBar.IsError = false;
            _progressBar.Indeterminate = true;
            _progressBar.Value = 2f;
            _percentLabel.ForeColor = Color.FromArgb(61, 232, 176);
            _retryBtn.Visible = false;
            _openLogBtn.Visible = false;
            _cancelBtn.Text = "取消";
            _cancelBtn.Enabled = true;
            _logBox.Clear();
            _animTimer.Start();

            Thread worker = new Thread(RunSetupBackground);
            worker.IsBackground = true;
            worker.Start();
        }

        private void StartPreviewDemo()
        {
            _running = true;
            _startedAt = DateTime.UtcNow.AddSeconds(-18);
            _progressBar.IsError = false;
            _progressBar.Indeterminate = false;
            _targetPercent = 64f;
            _displayPercent = 64f;
            _progressBar.Value = 64f;
            _stageLabel.Text = "正在从清华大学镜像源下载运行依赖…";
            _percentLabel.Text = "64%";
            _detailLabel.Text = "已解析 83 个组件 · 正在下载 PySide6-Addons";
            _elapsedLabel.Text = "已用时 18 秒";
            _animTimer.Start();

            if (!string.IsNullOrEmpty(_ctx.Options.PreviewScreenshotPath))
            {
                System.Windows.Forms.Timer snapTimer = new System.Windows.Forms.Timer();
                snapTimer.Interval = 350;
                snapTimer.Tick += delegate(object s, EventArgs e)
                {
                    snapTimer.Stop();
                    snapTimer.Dispose();
                    try
                    {
                        using (Bitmap bmp = new Bitmap(Width, Height))
                        {
                            DrawToBitmap(bmp, new Rectangle(0, 0, Width, Height));
                            bmp.Save(_ctx.Options.PreviewScreenshotPath, System.Drawing.Imaging.ImageFormat.Png);
                        }
                    }
                    catch
                    {
                        // ignore
                    }
                    _running = false;
                    FinalExitCode = 0;
                    Close();
                };
                snapTimer.Start();
            }
        }

        private void RunSetupBackground()
        {
            bool ok = _engine.EnsureEnvironmentReady();
            if (ok && !_ctx.Options.SetupOnly && !_engine.IsCancelled)
            {
                int launchCode = _engine.LaunchDesktop(false);
                if (launchCode != 0)
                {
                    ok = false;
                }
            }

            if (IsDisposed) return;
            try
            {
                BeginInvoke((Action)delegate
                {
                    _running = false;
                    if (ok)
                    {
                        _completedSuccess = true;
                        FinalExitCode = 0;
                        _targetPercent = 100f;
                        _displayPercent = 100f;
                        _progressBar.Indeterminate = false;
                        _progressBar.IsError = false;
                        _progressBar.Value = 100f;
                        _percentLabel.Text = "100%";

                        if (_ctx.Options.SetupOnly)
                        {
                            _animTimer.Stop();
                            _stageLabel.Text = "运行环境修复与检查已完成";
                            _detailLabel.Text = "所有组件已就绪，现在可以关闭窗口并正常启动 FireFlyCCW。";
                            _openLogBtn.Visible = true;
                            _cancelBtn.Text = "完成";
                            return;
                        }

                        System.Windows.Forms.Timer closeDelay = new System.Windows.Forms.Timer();
                        closeDelay.Interval = 500;
                        closeDelay.Tick += delegate(object s, EventArgs e)
                        {
                            closeDelay.Stop();
                            closeDelay.Dispose();
                            _animTimer.Stop();
                            Close();
                        };
                        closeDelay.Start();
                    }
                    else
                    {
                        _animTimer.Stop();
                        FinalExitCode = _engine.ExitCode == 0 ? 1 : _engine.ExitCode;
                        if (_engine.IsCancelled)
                        {
                            Close();
                            return;
                        }
                        _progressBar.Indeterminate = false;
                        _progressBar.IsError = true;
                        _progressBar.Value = 100f;
                        _percentLabel.ForeColor = Color.FromArgb(238, 107, 110);
                        _percentLabel.Text = "失败";
                        _stageLabel.Text = "运行环境准备未完成";
                        _detailLabel.Text = string.IsNullOrEmpty(_engine.LastErrorMessage)
                            ? "请检查网络连接后重试，或点击「打开日志目录」排查。"
                            : _engine.LastErrorMessage;
                        _retryBtn.Visible = true;
                        _openLogBtn.Visible = true;
                        _cancelBtn.Text = "关闭";
                        if (!_logExpanded) SetLogExpanded(true);
                    }
                });
            }
            catch
            {
                // Form already closed
            }
        }

        private void OnEngineProgress(ProgressUpdate update)
        {
            if (IsDisposed || !IsHandleCreated) return;
            try
            {
                BeginInvoke((Action)delegate
                {
                    if (update.Percent >= _targetPercent || update.IsError)
                    {
                        _targetPercent = update.Percent;
                    }
                    _progressBar.Indeterminate = update.Indeterminate;
                    _progressBar.IsError = update.IsError;
                    if (!string.IsNullOrEmpty(update.Stage))
                    {
                        _stageLabel.Text = update.Stage;
                    }
                    if (!string.IsNullOrEmpty(update.Detail))
                    {
                        _detailLabel.Text = update.Detail;
                    }
                });
            }
            catch
            {
                // ignore
            }
        }

        private void OnEngineLogLine(string line)
        {
            if (IsDisposed || !IsHandleCreated) return;
            try
            {
                BeginInvoke((Action)delegate
                {
                    if (_logBox.TextLength > 28000)
                    {
                        _logBox.Text = _logBox.Text.Substring(_logBox.TextLength - 14000);
                    }
                    _logBox.AppendText(line + Environment.NewLine);
                });
            }
            catch
            {
                // ignore
            }
        }

        private void OnAnimTick(object sender, EventArgs e)
        {
            _progressBar.AdvanceAnimation();

            if (!_running) return;

            int elapsedSec = (int)Math.Max(0, (DateTime.UtcNow - _startedAt).TotalSeconds);
            _elapsedLabel.Text = "已用时 " + elapsedSec + " 秒";

            // Smoothly ease display percent toward target; gently creep during long wheel downloads
            if (_displayPercent < _targetPercent)
            {
                float step = Math.Max(0.45f, (_targetPercent - _displayPercent) * 0.14f);
                _displayPercent = Math.Min(_targetPercent, _displayPercent + step);
            }
            else if (_targetPercent >= 18f && _targetPercent < 82f && _displayPercent < 82f && !_previewOnly)
            {
                // Asymptotic gentle creep so large downloads never look frozen
                _displayPercent += (82f - _displayPercent) * 0.0022f;
            }

            _progressBar.Value = _displayPercent;
            _percentLabel.Text = ((int)Math.Round(_displayPercent)) + "%";
        }

        private void OnCancelClicked(object sender, EventArgs e)
        {
            if (_previewOnly)
            {
                _running = false;
                FinalExitCode = 0;
                Close();
                return;
            }
            if (_running)
            {
                DialogResult res = MessageBox.Show(
                    this,
                    "正在配置 FireFlyCCW 运行环境，确定要取消吗？",
                    "确认取消",
                    MessageBoxButtons.YesNo,
                    MessageBoxIcon.Question
                );
                if (res != DialogResult.Yes) return;
                _cancelBtn.Enabled = false;
                _stageLabel.Text = "正在取消…";
                _engine.Cancel();
            }
            else
            {
                Close();
            }
        }

        private void OnFormClosing(object sender, FormClosingEventArgs e)
        {
            if (_running && !_completedSuccess && !_previewOnly)
            {
                if (e.CloseReason == CloseReason.UserClosing)
                {
                    DialogResult res = MessageBox.Show(
                        this,
                        "正在配置 FireFlyCCW 运行环境，确定要取消并关闭吗？",
                        "确认关闭",
                        MessageBoxButtons.YesNo,
                        MessageBoxIcon.Question
                    );
                    if (res != DialogResult.Yes)
                    {
                        e.Cancel = true;
                        return;
                    }
                }
                _engine.Cancel();
            }
            _animTimer.Stop();
        }
    }

    internal static class Program
    {
        [STAThread]
        private static int Main(string[] args)
        {
            try
            {
                NativeMethods.SetProcessDPIAware();
            }
            catch
            {
                // ignore on older Windows
            }

            LauncherOptions options = ParseArgs(args);
            LauncherContext ctx = LauncherContext.Build(options);

            // Preview mode for visual QA
            if (options.PreviewUi)
            {
                Application.EnableVisualStyles();
                Application.SetCompatibleTextRenderingDefault(false);
                using (SetupProgressForm preview = new SetupProgressForm(ctx, true))
                {
                    Application.Run(preview);
                }
                return 0;
            }

            // Headless mode (used by CI / automated tests / --no-ui)
            if (options.NoUi)
            {
                SetupEngine headless = new SetupEngine(ctx, null, null);
                if (!headless.EnsureEnvironmentReady())
                {
                    return headless.ExitCode == 0 ? 1 : headless.ExitCode;
                }
                if (options.SetupOnly) return 0;
                return headless.LaunchDesktop(true);
            }

            // Fast path: if environment is already ready, launch desktop directly with zero console or splash flash
            SetupEngine probe = new SetupEngine(ctx, null, null);
            if (!probe.NeedsUi())
            {
                if (!probe.EnsureEnvironmentReady())
                {
                    return ShowErrorFallback(ctx, probe);
                }
                if (options.SetupOnly) return 0;
                int launchRc = probe.LaunchDesktop(false);
                if (launchRc != 0)
                {
                    return ShowErrorFallback(ctx, probe);
                }
                return 0;
            }

            // First-run / repair / pending-update path: show modern GUI progress window
            Application.EnableVisualStyles();
            Application.SetCompatibleTextRenderingDefault(false);
            using (SetupProgressForm form = new SetupProgressForm(ctx, false))
            {
                Application.Run(form);
                return form.FinalExitCode;
            }
        }

        private static int ShowErrorFallback(LauncherContext ctx, SetupEngine engine)
        {
            Application.EnableVisualStyles();
            Application.SetCompatibleTextRenderingDefault(false);
            string msg = string.IsNullOrEmpty(engine.LastErrorMessage)
                ? "FireFlyCCW 启动失败，请查看日志文件。"
                : engine.LastErrorMessage;
            DialogResult res = MessageBox.Show(
                msg + "\n\n日志文件：" + ctx.LogFile + "\n\n是否立即打开日志目录？",
                "FireFlyCCW 启动失败",
                MessageBoxButtons.YesNo,
                MessageBoxIcon.Error
            );
            if (res == DialogResult.Yes)
            {
                try
                {
                    Process.Start("explorer.exe", ctx.LogDir);
                }
                catch
                {
                    // ignore
                }
            }
            return engine.ExitCode == 0 ? 1 : engine.ExitCode;
        }

        private static LauncherOptions ParseArgs(string[] args)
        {
            LauncherOptions opt = new LauncherOptions();
            opt.ForceRepair = !string.IsNullOrEmpty(Environment.GetEnvironmentVariable("FIREFLY_FORCE_REPAIR"));
            opt.SetupOnly = !string.IsNullOrEmpty(Environment.GetEnvironmentVariable("FIREFLY_SETUP_ONLY"));
            opt.NoUi = !string.IsNullOrEmpty(Environment.GetEnvironmentVariable("FIREFLY_NO_UI"));

            if (args != null)
            {
                for (int i = 0; i < args.Length; i++)
                {
                    string a = args[i] ?? "";
                    if (string.Equals(a, "--repair", StringComparison.OrdinalIgnoreCase))
                    {
                        opt.ForceRepair = true;
                        opt.SetupOnly = true;
                    }
                    else if (string.Equals(a, "--setup-only", StringComparison.OrdinalIgnoreCase))
                    {
                        opt.SetupOnly = true;
                    }
                    else if (string.Equals(a, "--no-ui", StringComparison.OrdinalIgnoreCase))
                    {
                        opt.NoUi = true;
                    }
                    else if (string.Equals(a, "--preview-ui", StringComparison.OrdinalIgnoreCase))
                    {
                        opt.PreviewUi = true;
                    }
                    else if (string.Equals(a, "--preview-screenshot", StringComparison.OrdinalIgnoreCase) && i + 1 < args.Length)
                    {
                        opt.PreviewUi = true;
                        opt.PreviewScreenshotPath = args[++i];
                    }
                    else
                    {
                        opt.PassthroughArgs.Add(a);
                    }
                }
            }
            return opt;
        }
    }
}
