namespace NovelBlindEval.Launcher;

static class Program
{
    [STAThread]
    static void Main(string[] args)
    {
        ApplicationConfiguration.Initialize();
        AppPaths paths;
        try
        {
            paths = AppPaths.Locate();
        }
        catch (InvalidOperationException e)
        {
            MessageBox.Show(e.Message, "novel-blind-eval：启动不了", MessageBoxButtons.OK, MessageBoxIcon.Error);
            return;
        }
        using var single = new Mutex(true, @"Local\NovelBlindEval." + paths.InstallationId, out var first);
        if (!first) return; // One window per installation, without opening another message window.
        Application.Run(new MainForm(paths, args.Contains("--minimized")));
    }
}
