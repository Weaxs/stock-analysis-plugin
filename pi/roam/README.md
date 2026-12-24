# 股票分析

在 Pi Roam 查看六个市场的指数和涨跌分布，搜索股票并管理自选股。

## 与 Pi CLI 共用安装

Pi CLI 和 Roam 看板随同一个 npm 包发布。在运行 Roam 服务的机器上执行以下命令。已通过 Pi 安装包含看板的版本时，直接执行第二行即可。

```sh
pi install npm:stock-analysis-plugin
pi-roam plugin install "$HOME/.pi/agent/npm/node_modules/stock-analysis-plugin"
```

第二行使用 Pi 默认的全局安装目录。使用 `@weaxs/stock-analysis-plugin` 或自定义目录时，改用 `pi list` 显示的包路径。Roam 直接安装 npm 来源会跳过 Python 初始化，因此这里链接 Pi 已安装的目录。升级后执行 `pi-roam apply`。如果显示 `needs install`，移除来源后重新链接。卸载 Pi 包前先在 Roam 移除该来源。

切换来源前，用 `pi-roam plugin list` 查看旧来源，再用 `pi-roam plugin remove "<旧来源的绝对路径>"` 移除它，避免重复注册 `weaxs.stock`。

## 从源码开发

完成仓库根目录的 Python 和 npm 环境安装后，在根目录执行以下命令。

```sh
node pi/roam/build.mjs
pi-roam plugin install "$PWD/pi/roam/dist"
```

更新源码后重新构建并执行 `pi-roam apply`。看板按相对路径加载包根目录下的 Python 工具，请保留 `pi/roam/dist` 的目录层级。

在 Pi Roam 按 ⌘K → 切换应用 → 「股票分析」。仅所有者可访问。默认自选股位于 `~/.pi/stock-analysis/watchlist.json`，可通过服务端 STOCK_WATCHLIST_FILE 指定。研究问题可复制到聊天。模型由 Roam 单独配置。

首次打开时会清除旧版在 Roam 浏览器端缓存的快照和偏好，不影响服务端自选股。Roam 仅在当前看板内保留行情快照、分组、提醒和显示偏好。关闭后重新打开会从服务端读取自选股，不会恢复上次的本地设置。

本机写入进程异常退出后，下次编辑会直接替换已退出进程的锁标记。无法确认持有进程状态时会保留标记。旧版空锁沿用 30 秒过期规则，期间编辑可能提示文件已锁定，超过 30 秒后再次编辑会尝试移除仍为空的目录。空锁无法识别持有者，请勿与仅使用空锁的旧版同时写入同一文件。若写入持续提示文件已锁定，请先停止所有使用该文件的进程，确认没有写入后再移走自选股文件旁残留的 `.lock` 目录。客户端在写入期间断开时，重新打开看板核对最终列表。

新版同时保存 `399006` 与 `sz399006` 这类同号组合时，会在自选股文件旁保留一份 `<文件名>.index-pair.bak`，每次保存含同号组合的列表时更新。旧版仪表盘写入同一文件会合并同号代码，使用共享文件时请同步升级 dsh 与 Pi Roam。若已发生合并，先停止旧版写入，对照副本在新版补回缺失代码，避免覆盖后来添加的自选股。副本不会自动恢复或删除。
