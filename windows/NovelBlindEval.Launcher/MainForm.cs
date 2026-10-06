using System.Diagnostics;
using Microsoft.Web.WebView2.Core;
using Microsoft.Web.WebView2.WinForms;

namespace NovelBlindEval.Launcher;

/// <summary>One desktop window: embedded reading, administration, settings and logs.</summary>
sealed class MainForm : Form
{
    readonly AppPaths paths;
    readonly ServerHost host;
    readonly bool minimized;
    readonly WebView2 view = new() { Dock = DockStyle.Fill, DefaultBackgroundColor = Color.FromArgb(247, 245, 240) };
    readonly Label state = new() { Dock = DockStyle.Top, Height = 32, Padding = new Padding(16, 6, 0, 0), Text = "正在准备工作台…" };
    readonly TextBox log = new() { Multiline = true, ReadOnly = true, Dock = DockStyle.Bottom, Height = 160,
        ScrollBars = ScrollBars.Vertical, Font = new Font("Consolas", 9), Visible = false };
    readonly Panel content = new() { Dock = DockStyle.Fill };
    bool ready, closing, initializing, wasRunning;
    string route = "/";

    public MainForm(AppPaths paths, bool minimized)
    {
        this.paths = paths;
        this.minimized = minimized;
        host = new ServerHost(paths);
        Text = "novel-blind-eval";
        Font = new Font("Microsoft YaHei UI", 9);
        BackColor = Color.FromArgb(247, 245, 240);
        Size = new Size(1280, 860);
        MinimumSize = new Size(760, 560);
        StartPosition = FormStartPosition.CenterScreen;
        if (minimized) WindowState = FormWindowState.Minimized;
        var bar = new ToolStrip { GripStyle = ToolStripGripStyle.Hidden, BackColor = BackColor, Padding = new Padding(10, 5, 10, 5), Dock = DockStyle.Top };
        void Button(string label, Action action)
        {
            var button = new ToolStripButton(label) { DisplayStyle = ToolStripItemDisplayStyle.Text, Margin = new Padding(3, 0, 3, 0) };
            button.Click += (_, _) => action();
            bar.Items.Add(button);
        }
        Button("返回", () => { ShowWorkspace(); if (ready && view.CanGoBack) view.GoBack(); });
        Button("阅读", () => Navigate("/"));
        Button("管理", () => Navigate("/admin"));
        Button("刷新", () => { ShowWorkspace(); if (ready) view.Reload(); else _ = InitializeView(); });
        bar.Items.Add(new ToolStripSeparator());
        Button("本机设置", OpenSettings);
        Button("运行日志", () => log.Visible = !log.Visible);
        Button("重启服务", () => { host.Stop(); host.Start(); });
        content.Controls.Add(view);
        Controls.Add(content);
        Controls.Add(log);
        Controls.Add(state);
        Controls.Add(bar);
        host.Output += line => Ui(() => {
            if (log.TextLength > 300_000) log.Text = log.Text[^150_000..];
            log.AppendText(line + Environment.NewLine);
        });
        host.Changed += () => Ui(RefreshState);
    }

    protected override bool ShowWithoutActivation => minimized;

    protected override async void OnShown(EventArgs e)
    {
        base.OnShown(e);
        host.Start();
        await InitializeView();
    }

    async Task InitializeView()
    {
        if (initializing || ready || closing) return;
        initializing = true;
        try
        {
            try { CoreWebView2Environment.GetAvailableBrowserVersionString(); }
            catch (WebView2RuntimeNotFoundException) { await InstallRuntime(); }
            if (closing) return;
            var profile = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "NovelBlindEval", paths.InstallationId, "WebView2");
            var environment = await CoreWebView2Environment.CreateAsync(null, profile);
            await view.EnsureCoreWebView2Async(environment);
            if (closing) return;
            view.CoreWebView2.Settings.IsStatusBarEnabled = false;
            view.CoreWebView2.Settings.AreDefaultContextMenusEnabled = false;
            view.CoreWebView2.NewWindowRequested += (_, e) => {
                e.Handled = true;
                if (IsWebAddress(e.Uri)) view.CoreWebView2.Navigate(e.Uri);
            };
            view.CoreWebView2.NavigationStarting += (_, e) => {
                if (!IsWebAddress(e.Uri)) { e.Cancel = true; return; }
                var uri = new Uri(e.Uri);
                if (uri.Host == "127.0.0.1" && uri.Port == host.Port) route = uri.PathAndQuery;
            };
            view.CoreWebView2.NavigationCompleted += (_, e) => {
                if (!e.IsSuccess && !closing) state.Text = "页面暂时无法加载。服务恢复后会自动重试，也可以点击刷新。";
            };
            ready = true;
            wasRunning = false;
            RefreshState();
        }
        catch (Exception e) when (!closing)
        {
            state.Text = "界面启动失败：" + e.Message + "。请检查网络后点击刷新重试。";
            log.AppendText(e + Environment.NewLine);
            log.Visible = true;
        }
        finally { initializing = false; }
    }

    static bool IsWebAddress(string value) => Uri.TryCreate(value, UriKind.Absolute, out var uri)
        && (uri.Scheme == "https" || (uri.Scheme == "http" && uri.IsLoopback));

    async Task InstallRuntime()
    {
        state.Text = "首次启动：正在安装 Microsoft WebView2 运行环境…";
        var installer = Path.Combine(AppContext.BaseDirectory, "MicrosoftEdgeWebview2Setup.exe");
        if (!File.Exists(installer))
        {
            var cache = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "NovelBlindEval");
            Directory.CreateDirectory(cache);
            installer = Path.Combine(cache, "MicrosoftEdgeWebview2Setup.exe");
            using var http = new HttpClient { Timeout = TimeSpan.FromMinutes(3) };
            var bytes = await http.GetByteArrayAsync("https://go.microsoft.com/fwlink/p/?LinkId=2124703");
            await File.WriteAllBytesAsync(installer, bytes);
        }
        var verify = new ProcessStartInfo("powershell.exe") { UseShellExecute = false, CreateNoWindow = true };
        verify.Environment["NOVEL_BLIND_EVAL_RUNTIME_INSTALLER"] = installer;
        foreach (var arg in new[] { "-NoProfile", "-NonInteractive", "-Command", "$s=Get-AuthenticodeSignature -LiteralPath $env:NOVEL_BLIND_EVAL_RUNTIME_INSTALLER; if($s.Status -ne 'Valid' -or $s.SignerCertificate.Subject -notmatch 'O=Microsoft Corporation'){exit 1}" }) verify.ArgumentList.Add(arg);
        using (var check = Process.Start(verify) ?? throw new InvalidOperationException("无法校验运行环境安装包"))
        {
            await check.WaitForExitAsync();
            if (check.ExitCode != 0) throw new InvalidOperationException("WebView2 安装包签名校验失败");
        }
        var start = new ProcessStartInfo(installer) { UseShellExecute = false, CreateNoWindow = true };
        start.ArgumentList.Add("/silent"); start.ArgumentList.Add("/install");
        using var install = Process.Start(start) ?? throw new InvalidOperationException("无法安装 WebView2");
        await install.WaitForExitAsync();
        if (install.ExitCode != 0) throw new InvalidOperationException($"WebView2 安装失败（{install.ExitCode}）");
    }

    void RefreshState()
    {
        if (closing) return;
        state.Text = host.State switch {
            ServerState.Running => ready ? "就绪 · 所有操作都在当前窗口中完成" : "服务已启动，正在准备界面…",
            ServerState.Starting => "正在启动服务…",
            ServerState.Failed => "服务启动失败，可查看运行日志或修改本机设置后重启。",
            _ => "服务已停止，点击重启服务继续。",
        };
        if (ready && host.State == ServerState.Running && !wasRunning) Navigate(route);
        wasRunning = host.State == ServerState.Running;
    }

    void Navigate(string path)
    {
        route = path;
        ShowWorkspace();
        if (ready && host.State == ServerState.Running) view.CoreWebView2.Navigate($"http://127.0.0.1:{host.Port}{path}");
    }

    void ShowWorkspace()
    {
        foreach (var settings in content.Controls.OfType<SettingsForm>().ToArray()) settings.Dispose();
        view.Visible = true;
    }

    void OpenSettings()
    {
        ShowWorkspace();
        view.Visible = false;
        var settings = new SettingsForm(paths) { Dock = DockStyle.Fill };
        settings.Saved += () => { ShowWorkspace(); host.Stop(); host.Start(); };
        settings.Cancelled += ShowWorkspace;
        content.Controls.Add(settings);
        settings.BringToFront();
    }

    void Ui(Action action)
    {
        if (closing || IsDisposed || Disposing) return;
        try { if (InvokeRequired) BeginInvoke(action); else action(); }
        catch (InvalidOperationException) { }
    }

    protected override void OnFormClosing(FormClosingEventArgs e)
    {
        closing = true;
        host.Dispose();
        view.Dispose();
        base.OnFormClosing(e);
    }
}
