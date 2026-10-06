using System.Text;
using System.Text.RegularExpressions;

namespace NovelBlindEval.Launcher;

/// <summary>
/// 读写网站的 .env：只改要改的那几行，注释和其他配置原样留着。
/// 规则和 novel_blind_eval/config.py 一样：同一个名字写了几遍，以第一遍为准；值两边的引号去掉。
/// </summary>
sealed class EnvFile
{
    readonly string path;
    readonly List<string> lines;

    EnvFile(string path, List<string> lines)
    {
        this.path = path;
        this.lines = lines;
    }

    public static EnvFile Load(string appDir)
    {
        var path = Path.Combine(appDir, ".env");
        if (File.Exists(path))
            return new EnvFile(path, File.ReadAllLines(path, Encoding.UTF8).ToList());
        // 第一次运行：照着 .env.example 建一个。本机版默认只给自己用（不弹防火墙提示，局域网里的别人也打不开）
        var example = Path.Combine(appDir, ".env.example");
        var env = new EnvFile(path, File.Exists(example) ? File.ReadAllLines(example, Encoding.UTF8).ToList() : []);
        env.Set("HOST", "127.0.0.1");
        env.Set("PUBLIC_URL", "http://127.0.0.1:8000");
        env.Save();
        return env;
    }

    static Regex Key(string key) => new($@"^\s*{Regex.Escape(key)}\s*=");

    public string Get(string key, string fallback = "")
    {
        var line = lines.FirstOrDefault(l => Key(key).IsMatch(l));
        if (line == null)
            return fallback;
        var value = line[(line.IndexOf('=') + 1)..].Trim().Trim('"').Trim('\'');
        return value.Length == 0 ? fallback : value;
    }

    public void Set(string key, string value)
    {
        var i = lines.FindIndex(l => Key(key).IsMatch(l));
        var line = $"{key}={value.Replace("\r", "").Replace("\n", "")}";
        if (i >= 0)
            lines[i] = line;
        else
            lines.Add(line);
    }

    public void Save() => File.WriteAllLines(path, lines, new UTF8Encoding(false));

    /// <summary>数据目录：.env 里的 DATA_DIR，相对路径按网站代码的目录算（和 config.py 一样）。</summary>
    public string DataDir(string appDir)
    {
        var d = Get("DATA_DIR", "data");
        return Path.IsPathRooted(d) ? d : Path.GetFullPath(Path.Combine(appDir, d));
    }
}
