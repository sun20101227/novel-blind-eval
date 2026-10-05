using System.Diagnostics;
using System.Net.NetworkInformation;
using System.Net.Sockets;

namespace Renwei.Launcher;

/// <summary>主窗口：网站的状态和地址、常用按钮、网站的输出。关掉窗口，网站也跟着停。</summary>
sealed class MainForm : Form
{
    const int MaxLogChars = 300_000;

    readonly AppPaths paths;
    readonly ServerHost host;
    readonly bool minimized;
    readonly Label state = new() { AutoSize = true, Font = new Font("Microsoft YaHei UI", 12f, FontStyle.Bold), Margin = new Padding(0, 0, 0, 4) };
    readonly Label address = new() { AutoSize = true, Margin = new Padding(0, 0, 0, 6) };
    readonly TextBox log = new()
    {
        Multiline = true, ReadOnly = true, ScrollBars = ScrollBars.Both, WordWrap = false, Dock = DockStyle.Fill,
        Font = new Font("Consolas", 9f), BackColor = SystemColors.Window,
    };
    readonly Button startStop = new() { AutoSize = true };
    bool browserOpened;

    public MainForm(AppPaths paths, bool minimized)
    {
        this.paths = paths;
        this.minimized = minimized;
        host = new ServerHost(paths);
        Text = "人味擂台";
        Font = new Font("Microsoft YaHei UI", 9f);
        Size = new Size(900, 620);
        MinimumSize = new Size(640, 420);
        StartPosition = FormStartPosition.CenterScreen;
        if (minimized)
            WindowState = FormWindowState.Minimized;

        var top = new FlowLayoutPanel { Dock = DockStyle.Top, AutoSize = true, FlowDirection = FlowDirection.TopDown, WrapContents = false, Padding = new Padding(12, 10, 12, 4) };
        top.Controls.Add(state);
        top.Controls.Add(address);
        top.Controls.Add(Row(
            Btn("打开擂台", () => OpenUrl("/")),
            Btn("打开管理页", () => OpenUrl("/admin")),
            Btn("复制管理口令", CopyAdminToken),
            Btn("从 GitHub 更新", () => OpenUrl("/update"))));
        startStop.Click += (_, _) => { if (host.IsAlive) host.Stop(); else host.Start(); };
        top.Controls.Add(Row(
            startStop,
            Btn("重启网站", () => { host.Stop(); host.Start(); }),
            Btn("设置", OpenSettings),
            Btn("打开数据目录", () => OpenFolder(EnvFile.Load(paths.AppDir).DataDir(paths.AppDir))),
            Btn("打开程序目录", () => OpenFolder(paths.AppDir))));
        var hint = new Label
        {
            Dock = DockStyle.Bottom, AutoSize = false, Height = 26, Padding = new Padding(12, 4, 12, 4), ForeColor = SystemColors.GrayText,
            Text = "关掉这个窗口，网站也会停止。" + (paths.Bundled ? "" : $"（开发模式：用的是 {paths.Python}）"),
        };
        var logBox = new Panel { Dock = DockStyle.Fill, Padding = new Padding(12, 0, 12, 0) };
        logBox.Controls.Add(log);
        Controls.Add(logBox);
        Controls.Add(hint);
        Controls.Add(top);

        host.Output += line => Ui(() => AppendLog(line));
        host.Changed += () => Ui(RefreshState);
        RefreshState();
    }

    protected override void OnShown(EventArgs e)
    {
        base.OnShown(e);
        AppendLog($"网站代码：{paths.AppDir}");
        host.Start();
    }

    protected override void OnFormClosing(FormClosingEventArgs e)
    {
        host.Dispose();
        base.OnFormClosing(e);
    }

    static FlowLayoutPanel Row(params Control[] controls)
    {
        var row = new FlowLayoutPanel { AutoSize = true, WrapContents = true, Margin = new Padding(0, 2, 0, 2) };
        row.Controls.AddRange(controls);
        return row;
    }

    static Button Btn(string text, Action onClick)
    {
        var b = new Button { Text = text, AutoSize = true, Padding = new Padding(6, 2, 6, 2) };
        b.Click += (_, _) => onClick();
        return b;
    }

    void Ui(Action a)
    {
        if (IsDisposed || Disposing)
            return;
        try
        {
            if (InvokeRequired)
                BeginInvoke(a);
            else
                a();
        }
        catch (InvalidOperationException)
        {
            // 窗口正在关
        }
    }

    void RefreshState()
    {
        var url = $"http://127.0.0.1:{host.Port}/";
        (state.Text, state.ForeColor) = host.State switch
        {
            ServerState.Running => ("● 网站正在运行", Color.SeaGreen),
            ServerState.Starting => ("○ 正在启动……", Color.DarkGoldenrod),
            ServerState.Failed => ($"● 网站停了（退出码 {host.LastExitCode}），看下面的输出", Color.Firebrick),
            _ => ("○ 网站已停止", SystemColors.GrayText),
        };
        address.Text = host.State == ServerState.Running ? $"本机打开：{url}" + LanText() : $"地址：{url}";
        startStop.Text = host.IsAlive ? "停止网站" : "启动网站";
        if (host.State == ServerState.Running && !browserOpened)
        {
            browserOpened = true;                            // 只在第一次启动好时打开浏览器；更新后的重启不再打开
            if (!minimized)
                OpenUrl("/");
        }
    }

    string LanText()
    {
        var bind = EnvFile.Load(paths.AppDir).Get("HOST", "0.0.0.0");
        if (bind is "127.0.0.1" or "localhost")
            return "　（只有这台电脑能打开；想让局域网里的人也能读，在“设置”里打开）";
        var ips = NetworkInterface.GetAllNetworkInterfaces()
            .Where(n => n.OperationalStatus == OperationalStatus.Up && n.NetworkInterfaceType != NetworkInterfaceType.Loopback)
            .SelectMany(n => n.GetIPProperties().UnicastAddresses)
            .Where(a => a.Address.AddressFamily == AddressFamily.InterNetwork)
            .Select(a => $"http://{a.Address}:{host.Port}/")
            .Take(2)
            .ToList();
        return ips.Count > 0 ? "　局域网里的人打开：" + string.Join("  ", ips) : "";
    }

    void AppendLog(string line)
    {
        if (log.TextLength > MaxLogChars)
            log.Text = log.Text[^(MaxLogChars / 2)..];
        log.AppendText(line + Environment.NewLine);
    }

    void OpenUrl(string path)
    {
        if (host.State != ServerState.Running)
        {
            MessageBox.Show(this, "网站还没启动好。", Text, MessageBoxButtons.OK, MessageBoxIcon.Information);
            return;
        }
        Process.Start(new ProcessStartInfo($"http://127.0.0.1:{host.Port}{path}") { UseShellExecute = true });
    }

    static void OpenFolder(string dir)
    {
        Directory.CreateDirectory(dir);
        Process.Start(new ProcessStartInfo(dir) { UseShellExecute = true });
    }

    void CopyAdminToken()
    {
        var env = EnvFile.Load(paths.AppDir);
        var token = env.Get("ADMIN_TOKEN");
        var file = Path.Combine(env.DataDir(paths.AppDir), ".admin_token");
        if (token.Length == 0 && File.Exists(file))
            token = File.ReadAllText(file).Trim();
        if (token.Length == 0)
        {
            MessageBox.Show(this, "还没有管理口令：先启动一次网站，会自动生成一个。", Text);
            return;
        }
        Clipboard.SetText(token);
        MessageBox.Show(this, "管理口令已经复制。打开管理页，粘贴进去就能登录。", Text, MessageBoxButtons.OK, MessageBoxIcon.Information);
    }

    void OpenSettings()
    {
        using var f = new SettingsForm(paths);
        if (f.ShowDialog(this) == DialogResult.OK && host.IsAlive)
        {
            AppendLog("—— 设置改了，重启网站 ——");
            host.Stop();
            host.Start();
        }
        RefreshState();
    }
}
