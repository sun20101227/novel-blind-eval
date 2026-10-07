# 浏览器测试环境

仓库的 DOM 契约测试不依赖浏览器、Playwright 或 Puppeteer，适合在最小 Python/Node 环境中作为必跑检查：

```sh
node --test tests/observability-browser-contract.test.cjs
node --check tests/observability-browser-contract.test.cjs
```

这条路径会覆盖自动写作任务监控、下载监控和盲测页面的关键 DOM、状态动作与转义钩子。没有浏览器模块时不要因为可选 UI 回归失败而跳过这组检查。

## 本地可选 Playwright 回归

Playwright 只应安装到临时目录，不要修改仓库的 `package.json`、锁文件或生产依赖。下面的命令默认不下载浏览器；需要运行回归时再显式安装 Chromium。

Linux/macOS：

```sh
browser_tools="${TMPDIR:-/tmp}/novel-blind-eval-browser-tools"
mkdir -p "$browser_tools"
PLAYWRIGHT_SKIP_BROWSER_DOWNLOAD=1 npm install --prefix "$browser_tools" --no-save playwright
npx --prefix "$browser_tools" playwright install chromium
NODE_PATH="$browser_tools/node_modules" PLAYWRIGHT_CHANNEL=chromium node tests/downloads_ui.cjs
```

Windows PowerShell：

```powershell
$browserTools = Join-Path $env:TEMP "novel-blind-eval-browser-tools"
New-Item -ItemType Directory -Force $browserTools | Out-Null
$env:PLAYWRIGHT_SKIP_BROWSER_DOWNLOAD = "1"
npm install --prefix $browserTools --no-save playwright
& (Join-Path $browserTools "node_modules\.bin\playwright.cmd") install chromium
$env:NODE_PATH = Join-Path $browserTools "node_modules"
$env:PLAYWRIGHT_CHANNEL = "chromium"
node tests/downloads_ui.cjs
```

如果机器已有 Chrome，也可以不安装 Chromium，改用 `PLAYWRIGHT_CHANNEL=chrome`（PowerShell 中设置 `$env:PLAYWRIGHT_CHANNEL = "chrome"`）。浏览器回归使用模拟 API，不连接生产服务；它会覆盖下载提交、授权门禁、取消/重试、预览、显式导入和移动宽度布局。

## 可选 Puppeteer 环境

当前仓库的浏览器回归脚本使用 Playwright。需要为其他脚本准备 Puppeteer 时，同样放到临时目录并关闭安装脚本的自动下载：

```sh
browser_tools="${TMPDIR:-/tmp}/novel-blind-eval-browser-tools"
mkdir -p "$browser_tools"
PUPPETEER_SKIP_DOWNLOAD=1 npm install --prefix "$browser_tools" --no-save puppeteer
NODE_PATH="$browser_tools/node_modules" node path/to/your-puppeteer-check.cjs
```

是否安装浏览器由操作者决定；不要把 Puppeteer 或浏览器二进制提交到仓库。

## CI 行为

`.github/workflows/browser-contract.yml` 始终运行无浏览器的 DOM 契约测试，并检测 runner 是否已经提供 Playwright 或 Puppeteer 模块：

- 没有可选模块时，CI 输出 `optional browser runtime: unavailable`，浏览器回归标记为跳过，工作流仍以 DOM 契约结果判定。
- 检测到 Playwright 模块时才运行 `tests/downloads_ui.cjs`；CI 不会替仓库安装 npm 生产依赖或下载浏览器。
- 检测到 Puppeteer 但没有 Playwright 时只记录环境信息，因为当前仓库没有 Puppeteer 版本的同一回归脚本。

需要真实浏览器验收时，在运行器镜像或任务环境中预装对应模块和浏览器，再重新运行该 workflow；普通提交不应为了这组可选检查改变生产依赖。
