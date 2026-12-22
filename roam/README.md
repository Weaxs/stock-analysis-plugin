# 股票分析

在已完成根目录 Python 和 npm 安装的本地 checkout 运行 `node roam/build.mjs`，再用 `pi-roam plugin install "$PWD/roam/dist"` 安装。更新后重新构建并执行 `pi-roam apply`。构建产物引用当前 checkout 的绝对路径和 Python 环境，请勿分发或移动。

在 Pi Roam 按 ⌘K → 切换应用 → 「股票分析」。仅所有者可访问。默认自选股位于 `~/.pi/stock-analysis/watchlist.json`，可通过服务端 STOCK_WATCHLIST_FILE 指定。研究问题可复制到聊天。模型由 Roam 单独配置。
