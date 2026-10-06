using System.Diagnostics;
using System.Text;

namespace NovelBlindEval.Launcher;

enum ServerState { Stopped, Starting, Running, Failed }

/// <summary>
/// 管着网站进程（python run.py）：启动、停止、收集输出。
/// 网页端「从 GitHub 更新」装好新版本后，网站以退出码 3 结束，这里自动把它重新启动。
/// 事件在后台线程触发，界面要自己切回 UI 线程。
/// </summary>
sealed class ServerHost(AppPaths paths) : IDisposable
{
    public const int RestartExitCode = 3;

    readonly HttpClient http = new() { Timeout = TimeSpan.FromSeconds(2) };
    readonly object gate = new();
    Process? proc;
    bool stopping;
    int generation;

    public event Action<string>? Output;
    public event Action? Changed;
    public ServerState State { get; private set; } = ServerState.Stopped;
    public int Port { get; private set; } = 8000;
    public int? LastExitCode { get; private set; }
    public bool IsAlive { get { lock (gate) return proc is { HasExited: false }; } }

    public void Start()
    {
        lock (gate)
        {
            if (proc is { HasExited: false })
                return;
            var env = EnvFile.Load(paths.AppDir);
            Port = int.TryParse(env.Get("PORT", "8000"), out var port) ? port : 8000;
            var psi = new ProcessStartInfo(paths.Python)
            {
                WorkingDirectory = paths.AppDir,
                UseShellExecute = false,
                CreateNoWindow = true,
                RedirectStandardOutput = true,
                RedirectStandardError = true,
                StandardOutputEncoding = Encoding.UTF8,
                StandardErrorEncoding = Encoding.UTF8,
            };
            foreach (var a in paths.PythonArgs)
                psi.ArgumentList.Add(a);
            // 嵌入式 Python 有 ._pth 文件，会忽略 PYTHON 开头的环境变量，所以 UTF-8 和不缓冲输出都用命令行参数
            foreach (var a in new[] { "-X", "utf8", "-u", "-B", env.Get("STORAGE_BACKEND", "drive") == "local" ? "run.py" : "launcher.py" })
                psi.ArgumentList.Add(a);
            psi.Environment["NOVEL_BLIND_EVAL_SUPERVISED"] = "1";      // 告诉网站：更新完退出会被重新拉起来

            var p = new Process { StartInfo = psi, EnableRaisingEvents = true };
            p.OutputDataReceived += (_, e) => { if (e.Data != null) Output?.Invoke(e.Data); };
            p.ErrorDataReceived += (_, e) => { if (e.Data != null) Output?.Invoke(e.Data); };
            p.Exited += (_, _) => OnExited(p);
            stopping = false;
            proc = p;
            try
            {
                p.Start();
            }
            catch (System.ComponentModel.Win32Exception e)
            {
                proc = null;
                Output?.Invoke($"启动不了 Python（{paths.Python}）：{e.Message}");
                SetState(ServerState.Failed);
                return;
            }
            p.BeginOutputReadLine();
            p.BeginErrorReadLine();
            SetState(ServerState.Starting);
            _ = WaitReadyAsync(p, ++generation);
        }
    }

    async Task WaitReadyAsync(Process p, int gen)
    {
        for (var i = 0; i < 240 && !p.HasExited && gen == generation; i++)
        {
            try
            {
                using var r = await http.GetAsync($"http://127.0.0.1:{Port}/api/config");
                if (r.IsSuccessStatusCode)
                {
                    if (gen == generation && !p.HasExited)
                        SetState(ServerState.Running);
                    return;
                }
            }
            catch (HttpRequestException)
            {
            }
            catch (TaskCanceledException)
            {
            }
            await Task.Delay(500);
        }
    }

    void OnExited(Process p)
    {
        p.WaitForExit();                                     // 等输出都读完，日志顺序才对
        int code;
        bool restart;
        lock (gate)
        {
            if (p != proc)
                return;
            try { code = p.ExitCode; } catch (InvalidOperationException) { code = -1; }
            LastExitCode = code;
            restart = !stopping && code == RestartExitCode;
            if (!restart)
            {
                Output?.Invoke(stopping ? "—— 网站已停止 ——" : $"—— 网站停了（退出码 {code}）——");
                SetState(stopping ? ServerState.Stopped : ServerState.Failed);
                return;
            }
        }
        Output?.Invoke("—— 网站已经更新，正在重新启动 ——");
        Start();
    }

    public void Stop()
    {
        Process? p;
        lock (gate)
        {
            p = proc;
            stopping = true;
        }
        if (p == null || p.HasExited)
        {
            SetState(ServerState.Stopped);
            return;
        }
        try
        {
            p.Kill(entireProcessTree: true);
            p.WaitForExit(5000);
        }
        catch (InvalidOperationException)
        {
        }
        catch (System.ComponentModel.Win32Exception)
        {
        }
    }

    void SetState(ServerState s)
    {
        State = s;
        Changed?.Invoke();
    }

    public void Dispose()
    {
        Stop();
        http.Dispose();
    }
}
