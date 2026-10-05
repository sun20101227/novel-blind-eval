namespace Renwei.Launcher;

static class Program
{
    [STAThread]
    static void Main(string[] args)
    {
        ApplicationConfiguration.Initialize();
        using var single = new Mutex(true, @"Local\RenweiArena.Launcher", out var first);
        if (!first)
        {
            MessageBox.Show("人味擂台已经开着了，看一下任务栏。", "人味擂台", MessageBoxButtons.OK, MessageBoxIcon.Information);
            return;
        }
        AppPaths paths;
        try
        {
            paths = AppPaths.Locate();
        }
        catch (InvalidOperationException e)
        {
            MessageBox.Show(e.Message, "人味擂台：启动不了", MessageBoxButtons.OK, MessageBoxIcon.Error);
            return;
        }
        Application.Run(new MainForm(paths, args.Contains("--minimized")));
    }
}
