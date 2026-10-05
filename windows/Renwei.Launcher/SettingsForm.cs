namespace Renwei.Launcher;

/// <summary>常用设置：直接改网站的 .env（只改这几行，其他配置和注释都留着）。更多配置见 .env 里的说明。</summary>
sealed class SettingsForm : Form
{
    readonly EnvFile env;
    readonly NumericUpDown port = new() { Minimum = 1024, Maximum = 65535, Width = 120 };
    readonly CheckBox lan = new() { Text = "局域网里的其他电脑、手机也能打开（Windows 防火墙会问一次，选“允许”）", AutoSize = true };
    readonly TextBox dataDir = new() { Width = 420 };
    readonly TextBox access = new() { Width = 420 };
    readonly TextBox admin = new() { Width = 420 };
    readonly TextBox llmUrl = new() { Width = 420 };
    readonly TextBox llmKey = new() { Width = 420, UseSystemPasswordChar = true };
    readonly TextBox llmModel = new() { Width = 420 };

    public SettingsForm(AppPaths paths)
    {
        env = EnvFile.Load(paths.AppDir);
        Text = "设置";
        Font = new Font("Microsoft YaHei UI", 9f);
        FormBorderStyle = FormBorderStyle.FixedDialog;
        MaximizeBox = MinimizeBox = false;
        StartPosition = FormStartPosition.CenterParent;
        AutoSize = true;
        AutoSizeMode = AutoSizeMode.GrowAndShrink;

        port.Value = int.TryParse(env.Get("PORT", "8000"), out var p) && p is >= 1024 and <= 65535 ? p : 8000;
        lan.Checked = env.Get("HOST", "0.0.0.0") is not ("127.0.0.1" or "localhost");
        dataDir.Text = env.Get("DATA_DIR", "data");
        access.Text = env.Get("ACCESS_TOKEN");
        admin.Text = env.Get("ADMIN_TOKEN");
        llmUrl.Text = env.Get("LLM_BASE_URL");
        llmKey.Text = env.Get("LLM_API_KEY");
        llmModel.Text = env.Get("LLM_MODEL");

        var browse = new Button { Text = "选择……", AutoSize = true };
        browse.Click += (_, _) =>
        {
            using var d = new FolderBrowserDialog { Description = "数据目录：数据库、备份、导出都放在这里", UseDescriptionForTitle = true };
            if (d.ShowDialog(this) == DialogResult.OK)
                dataDir.Text = d.SelectedPath;
        };

        var grid = new TableLayoutPanel { AutoSize = true, ColumnCount = 2, Padding = new Padding(14, 12, 14, 4) };
        void Add(string label, Control c, string? note = null)
        {
            grid.Controls.Add(new Label { Text = label, AutoSize = true, Anchor = AnchorStyles.Left, Margin = new Padding(0, 7, 10, 0) });
            var cell = new FlowLayoutPanel { AutoSize = true, FlowDirection = FlowDirection.TopDown, WrapContents = false, Margin = new Padding(0, 3, 0, 3) };
            cell.Controls.Add(c);
            if (note != null)
                cell.Controls.Add(new Label { Text = note, AutoSize = true, ForeColor = SystemColors.GrayText, MaximumSize = new Size(440, 0) });
            grid.Controls.Add(cell);
        }
        Add("端口", port);
        Add("", lan);
        var dirRow = new FlowLayoutPanel { AutoSize = true, WrapContents = false, Margin = Padding.Empty };
        dirRow.Controls.Add(dataDir);
        dirRow.Controls.Add(browse);
        Add("数据目录", dirRow, "相对路径按网站代码的目录算。改了以后，原来的数据不会自动搬过去。");
        Add("读者口令", access, "填了以后，读者要先输入这个口令才能读（放了没有公开授权的小说时一定要填）。");
        Add("管理口令", admin, "空着会自动生成一个，在主窗口点“复制管理口令”。");
        Add("大模型接口地址", llmUrl, "兼容 OpenAI 格式的接口，比如 https://api.deepseek.com/v1");
        Add("API Key", llmKey);
        Add("模型名", llmModel);

        var ok = new Button { Text = "保存", AutoSize = true, DialogResult = DialogResult.OK };
        var cancel = new Button { Text = "取消", AutoSize = true, DialogResult = DialogResult.Cancel };
        ok.Click += (_, _) => Save();
        var buttons = new FlowLayoutPanel { AutoSize = true, FlowDirection = FlowDirection.RightToLeft, Dock = DockStyle.Bottom, Padding = new Padding(14, 6, 14, 12) };
        buttons.Controls.Add(cancel);
        buttons.Controls.Add(ok);
        buttons.Controls.Add(new Label { Text = "保存后网站会重新启动。", AutoSize = true, ForeColor = SystemColors.GrayText, Margin = new Padding(0, 8, 12, 0) });

        var all = new FlowLayoutPanel { AutoSize = true, FlowDirection = FlowDirection.TopDown, WrapContents = false };
        all.Controls.Add(grid);
        all.Controls.Add(buttons);
        Controls.Add(all);
        AcceptButton = ok;
        CancelButton = cancel;
    }

    void Save()
    {
        env.Set("PORT", ((int)port.Value).ToString());
        env.Set("HOST", lan.Checked ? "0.0.0.0" : "127.0.0.1");
        env.Set("DATA_DIR", dataDir.Text.Trim().Replace('\\', '/'));
        env.Set("ACCESS_TOKEN", access.Text.Trim());
        env.Set("ADMIN_TOKEN", admin.Text.Trim());
        env.Set("LLM_BASE_URL", llmUrl.Text.Trim());
        env.Set("LLM_API_KEY", llmKey.Text.Trim());
        env.Set("LLM_MODEL", llmModel.Text.Trim());
        env.Save();
    }
}
