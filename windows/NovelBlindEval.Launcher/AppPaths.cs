namespace NovelBlindEval.Launcher;

/// <summary>
/// 网站代码在哪、用哪个 Python。
/// 打包好的 Windows 版：novel-blind-eval.exe 旁边是 app\（网站代码）和 python\（嵌入式 Python），不用另装 Python。
/// 开发时直接运行编译出来的 exe：往上找 run.py，用电脑上装的 Python。
/// </summary>
sealed record AppPaths(string AppDir, string Python, IReadOnlyList<string> PythonArgs, bool Bundled)
{
    public string InstallationId => Convert.ToHexString(System.Security.Cryptography.SHA256.HashData(
        System.Text.Encoding.UTF8.GetBytes(Path.GetFullPath(AppDir).ToUpperInvariant())))[..16];
    public static AppPaths Locate()
    {
        var exeDir = AppContext.BaseDirectory;
        var app = Path.Combine(exeDir, "app");
        var python = Path.Combine(exeDir, "python", "python.exe");
        if (File.Exists(Path.Combine(app, "run.py")) && File.Exists(python))
            return new AppPaths(app, python, [], true);

        for (var d = new DirectoryInfo(exeDir); d != null; d = d.Parent)
        {
            if (!File.Exists(Path.Combine(d.FullName, "run.py")) || !Directory.Exists(Path.Combine(d.FullName, "novel_blind_eval")))
                continue;
            var (exe, args) = FindPython() ?? throw new InvalidOperationException(
                "没找到 Python 3。请用打包好的 Windows 版（自带 Python），或者先安装 Python：https://www.python.org/");
            return new AppPaths(d.FullName, exe, args, false);
        }
        throw new InvalidOperationException(
            $"在 {exeDir} 旁边找不到网站代码（app\\run.py）。请把下载的压缩包整个解压出来再运行，不要只拷贝 novel-blind-eval.exe。");
    }

    static (string Exe, string[] Args)? FindPython()
    {
        var dirs = (Environment.GetEnvironmentVariable("PATH") ?? "").Split(Path.PathSeparator, StringSplitOptions.RemoveEmptyEntries);
        foreach (var (name, args) in new[] { ("python.exe", Array.Empty<string>()), ("py.exe", new[] { "-3" }) })
        {
            foreach (var dir in dirs)
            {
                // 应用商店的占位 python.exe 一运行就打开商店，跳过
                if (dir.Contains("WindowsApps", StringComparison.OrdinalIgnoreCase))
                    continue;
                try
                {
                    var f = Path.Combine(dir.Trim().Trim('"'), name);
                    if (File.Exists(f))
                        return (f, args);
                }
                catch (ArgumentException)
                {
                }
            }
        }
        return null;
    }
}
