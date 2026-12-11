# OpenClaw 接入指南

本文介绍如何将 `stock-analysis-plugin` 作为 [OpenClaw](https://github.com/openclaw/openclaw) Plugin 使用。

## 前置条件

- Node.js >= 24.16.0 < 25（或 >= 26.1.0；OpenClaw 官方要求）
- Python >= 3.10
- OpenClaw Gateway 已安装并可正常运行
- 如需通过 ClawHub 安装：`npm i -g clawhub` 并完成 `clawhub login`

## 安装方式

### 方式一：通过 npm 安装（推荐）

```bash
openclaw plugins install npm:openclaw-stock-analysis
openclaw plugins inspect stock-analysis --runtime --json   # 记下 installPath
cd <installPath> && node scripts/setup-python.mjs
```

不带前缀的包名默认从 ClawHub 解析，不会回落到 npm，所以要写 `npm:`。同一份包也以 `@weaxs/openclaw-stock-analysis` 发布。

OpenClaw 安装 npm 插件时带 `--ignore-scripts`，不会执行 `postinstall`，需要手动运行一次 `scripts/setup-python.mjs`：

1. 查找系统中的 Python（需 >= 3.10）
2. 在安装目录下的 `node_modules/.stock-analysis-python/.venv` 创建虚拟环境
3. 安装 `tools/requirements.txt` 中的 Python 依赖

找不到受管环境时，独立安装的插件通常会回退到系统 Python（macOS/Linux 为 `python3`，Windows 为 `python`），缺少依赖的工具会报错。

### 方式二：通过 ClawHub 安装

```bash
openclaw plugins install clawhub:@weaxs/openclaw-stock-analysis
```

ClawHub 上只有 scoped 名。ClawHub 发布目前不稳定，可能落后于 npm 版本。安装或升级后同样按方式一运行 `scripts/setup-python.mjs`。

### 方式三：源码 / 内置 plugin

如果你在 OpenClaw 的 monorepo 内开发：

```bash
git clone git@github.com:Weaxs/stock-analysis-plugin.git extensions/stock-analysis
cd extensions/stock-analysis
npm install
```

在 OpenClaw 配置的 `plugins.load.paths` 数组中追加 `extensions/stock-analysis/openclaw` 的绝对路径，然后重启 Gateway。插件入口在子目录 `openclaw/`；仅扫描 `extensions/stock-analysis` 不会发现它。

## 验证加载

```bash
openclaw plugins inspect stock-analysis --runtime --json
```

应该看到 77 个 tool 全部出现在 `tools` 列表里。也可以直接在 OpenClaw 对话中调用：

```
帮我查一下贵州茅台的实时行情
```

OpenClaw 应会调用 `get_quote` 工具并返回行情数据。

## 可选配置

不配置任何 API Key 也能使用。数据源、搜索、舆情和 SEC 相关的环境变量与 Pi/Hermes 共用，见 [README · 可选配置](../README.md#可选配置)，在 OpenClaw Gateway 启动时注入即可。

## 常见问题

### `openclaw plugins inspect` 报 plugin not found

检查两点：

1. `openclaw.plugin.json` 的 `id` 字段是否就是你 `inspect` 时传的名字（本插件是 `stock-analysis`）
2. 包名（`openclaw-stock-analysis`）跟 plugin id 是两回事；`inspect` 用的是 plugin id

### Python 依赖安装失败

**源码检出**：安装 Python 3.10+ 并解决报错后，从本仓库根目录（不是 `openclaw/`）运行 `node scripts/setup-python.mjs`。它会使用根目录下的 `tools/requirements.txt`，并把环境建在仓库根目录的 `.venv`。

**已安装的 npm / ClawHub / 压缩包**：先用 `openclaw plugins inspect stock-analysis --runtime --json` 找到 `installPath`，进入该目录。优先重跑 `node scripts/setup-python.mjs`。仅当需要手动恢复时，先确认用于创建环境的解释器是 Python 3.10 或以上（检查 `python3 --version` 或 `python --version`，版本过低就换用已安装的新版本解释器），再使用下面的托管路径，不要在安装目录根下新建 `.venv`。

macOS / Linux：

```bash
python3 -m venv node_modules/.stock-analysis-python/.venv
node_modules/.stock-analysis-python/.venv/bin/python3 -m pip install -r tools/requirements.txt
```

Windows（PowerShell）：

```powershell
python -m venv node_modules\.stock-analysis-python\.venv
.\node_modules\.stock-analysis-python\.venv\Scripts\python.exe -m pip install -r .\tools\requirements.txt
```

### `pluginApi` 版本不兼容

如果 Gateway 报 `pluginApi` 版本不满足，对比 Gateway 自身版本和插件 `package.json` 的 `openclaw.compat.pluginApi`。本插件 pin 在 `>=2026.3.24-beta.2`——如果你的 Gateway 比这老，要么升级 Gateway，要么 fork 后下调 pin。

### 工具调用超时

部分工具（如 `screen_stocks` 全市场筛选）可能需要较长时间。如遇超时，可尝试缩小筛选范围（减少 `top` 参数）或检查网络连接。Gateway 默认的 tool timeout 也可能需要调整，参考 OpenClaw 的 `tools.timeout` 配置。

### 升级插件

```bash
openclaw plugins update stock-analysis
cd <installPath> && node scripts/setup-python.mjs
```

升级会替换插件目录，之后重新运行一次 `setup-python.mjs`。

## npm 包内容

通过 npm / ClawHub 安装时，包内仅包含 OpenClaw plugin 所需文件：

```
openclaw-stock-analysis/
├── index.ts                # plugin 源码入口
├── dist/                   # esbuild 打包产物
├── openclaw.plugin.json    # contracts manifest
├── package.json            # 含 openclaw 块
├── tools/                  # Python CLI 工具
├── skills/                 # SKILL.md
├── schemas/ templates/     # 结构定义与报告模板
├── strategies/             # 策略示例
├── scripts/                # postinstall 与子进程辅助脚本
└── README.md
```

> Pi（`pi/`）、Hermes（`hermes/`）和 MCP（`mcp_host/`）的适配器不包含在 OpenClaw 包中。
