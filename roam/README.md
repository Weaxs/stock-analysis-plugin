# 股票分析

在已完成根目录 Python 和 npm 安装的本地 checkout 运行 `node roam/build.mjs`，再用 `pi-roam plugin install "$PWD/roam/dist"` 安装。更新后重新构建并执行 `pi-roam apply`。构建产物引用当前 checkout 的绝对路径和 Python 环境，请勿分发或移动。

在 Pi Roam 按 ⌘K → 切换应用 → 「股票分析」。仅所有者可访问。默认自选股位于 `~/.pi/stock-analysis/watchlist.json`，可通过服务端 STOCK_WATCHLIST_FILE 指定。研究问题可复制到聊天。模型由 Roam 单独配置。

首次打开时会清除旧版在 Roam 浏览器端缓存的快照和偏好，不影响服务端自选股。Roam 仅在当前看板内保留行情快照、分组、提醒和显示偏好。关闭后重新打开会从服务端读取自选股，不会恢复上次的本地设置。

若写入持续提示文件已锁定，请先停止所有使用该文件的进程，确认没有写入后再移走自选股文件旁残留的 `.lock` 目录。客户端在写入期间断开时，重新打开看板核对最终列表。
