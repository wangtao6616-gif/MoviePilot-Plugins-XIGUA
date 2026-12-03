# MoviePilot 插件源：MeoW 消息通知

个人维护的 MoviePilot V3 插件市场源，只包含 `MeoWMsg`（MeoW 消息通知）一个插件。

- 插件目录：`plugins.v3/meowmsg/`
- 市场索引：`package.v3.json`（插件 ID `MeoWMsg`）
- 图标：`icons/MeoW_A.png`

## 添加到 MoviePilot

在「设置 → 系统 → 插件市场仓库地址」把下面这一行填进去（多个地址用英文逗号分隔，建议保留官方源）：

```text
https://github.com/jxxghp/MoviePilot-Plugins,https://github.com/wangtao6616-gif/MoviePilot-Plugins-MeoW/
```

保存后打开插件市场，搜索「MeoW消息通知」即可安装。插件市场只读取本仓库 `main` 分支。

等价的环境变量写法：

```bash
PLUGIN_MARKET=https://github.com/jxxghp/MoviePilot-Plugins,https://github.com/wangtao6616-gif/MoviePilot-Plugins-MeoW/
```

## 更新方式

修改 `plugins.v3/meowmsg/` 源码后，同步提升 `package.v3.json` 里的 `version` 并把新版本写进 `history` 顶部，推送 `main` 分支即可，MoviePilot 会按新版本提示更新。

## 相关链接

- [插件使用说明](plugins.v3/meowmsg/README.md)
- [MoviePilot V3 插件开发指南](https://github.com/jxxghp/MoviePilot-Plugins/blob/main/docs/Plugin_Development.md)
- [官方插件市场](https://github.com/jxxghp/MoviePilot-Plugins)
