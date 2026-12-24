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

## 打开看板

- **完整应用**：在 Pi Roam 按 ⌘K → 切换应用 →「股票分析」。研究问题可复制到聊天。
- **会话侧栏**：在 Pi Roam 1.11 的 Coding 应用中，点击聊天标签栏的「+」→「股票分析」，在对话旁查看自选股。侧栏可跳转到完整应用。独立 Session 视图不显示此菜单。
- **发起研究**：侧栏把问题插入对应会话及对话的输入框，确认后再手动发送。没有唯一匹配的输入框时改为复制，不会发送消息或写入其他对话。

两个入口仅所有者可访问，共用服务端自选股。默认自选股位于 `~/.pi/stock-analysis/watchlist.json`，可通过服务端 STOCK_WATCHLIST_FILE 指定。模型由 Roam 单独配置。

首次打开时会清除旧版在 Roam 浏览器端缓存的快照和偏好，不影响服务端自选股。Roam 仅在当前看板内保留行情快照、分组、提醒和显示偏好。关闭后重新打开会从服务端读取自选股，不会恢复上次的本地设置。

本机写入进程异常退出后，下次编辑会清理已退出进程的锁标记，再重新获取锁。无法确认持有进程状态时会保留标记。旧版空锁和清理中断留下的空锁沿用 30 秒过期规则，期间编辑可能提示文件已锁定，超过 30 秒后再次编辑会尝试移除仍为空的目录。空锁无法识别持有者，请勿与仅使用空锁的旧版同时写入同一文件。若写入持续提示文件已锁定，请先停止所有使用该文件的进程，确认没有写入后再移走自选股文件旁残留的 `.lock` 目录。客户端在写入期间断开时，重新打开看板核对最终列表。

自选股中同时存在 `399006` 和 `sz399006` 这类同号组合时，保存会使用 v2 格式（`instruments` 数组）。旧版无法读取或编辑该文件。共享文件时请同步升级仪表盘和 Python 工具。移除最后一组冲突中的任一代码后，保存自动恢复 v1（`symbols` 数组）。既有 `.index-pair.bak` 副本保留，但不再更新。
