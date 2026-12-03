# MoviePilot 插件市场源（XIGUA）

个人维护的 MoviePilot 插件市场源，按 MoviePilot 官方目录与索引约定组织，可承载多个插件。

## 目录结构

```text
.
├── package.v3.json          # V3 插件市场索引（当前使用）
├── package.v2.json          # V2 历史索引（暂空，保留占位）
├── package.json             # 更早历史索引（暂空，保留占位）
├── plugins.v3/              # V3 插件源码，一个插件一个目录
│   └── meowmsg/             # MeoW 消息通知
│       ├── __init__.py      # 插件主类，目录名 = 类名小写
│       ├── notice.py        # 通知内容构建
│       └── README.md        # 插件使用说明
├── icons/                   # 插件图标
└── scripts/check_versions.py # 版本一致性自检
```

## 添加到 MoviePilot

在「设置 → 系统 → 插件市场仓库地址」追加本仓库（多个地址用英文逗号分隔，建议保留官方源）：

```text
https://github.com/jxxghp/MoviePilot-Plugins,https://github.com/wangtao6616-gif/MoviePilot-Plugins-XIGUA/
```

保存后在插件市场搜索对应插件名安装。插件市场只读取本仓库 `main` 分支。

等价的环境变量写法：

```bash
PLUGIN_MARKET=https://github.com/jxxghp/MoviePilot-Plugins,https://github.com/wangtao6616-gif/MoviePilot-Plugins-XIGUA/
```

## 新增一个 V3 插件

1. 新建 `plugins.v3/<类名小写>/`，主类写在 `__init__.py`，并声明 `plugin_name`、`plugin_desc`、`plugin_icon`、`plugin_version`、`plugin_author`、`author_url`、`plugin_config_prefix`。
2. 在 `package.v3.json` 增加以插件 ID（类名）为键的条目，字段至少包含 `name`、`description`、`labels`、`version`、`icon`、`author`、`level`、`system_version`、`history`。
3. 图标放进 `icons/`；索引里的 `icon` 写文件名（相对 `icons/`）或完整 HTTP(S) 地址。
4. 有额外 Python 依赖时，在插件目录放 `pyproject.toml`，依赖写入 `[project].dependencies`。
5. 运行 `python scripts/check_versions.py`，通过后提交并推送 `main`。

## 版本规则

- 索引 `version`、插件类 `plugin_version`、`history` 首项必须是同一个版本号。
- `history` 按语义版本从新到旧排列，新版本加在最前面。
- 更新插件后必须同时提升版本号，否则 MoviePilot 不会提示更新。

## 本地自检

```bash
python scripts/check_versions.py
```

会检查：索引条目是否有对应插件目录、版本三处是否一致、`history` 是否倒序、图标文件是否存在。

## 安装方式说明

索引条目未声明 `"release": true` 时，MoviePilot 直接从仓库 `main` 分支读取源码文件安装，无需发布 Release；插件多变、更新频繁时这种方式维护成本最低。若以后想改成 GitHub Release 压缩包分发，可为条目加 `"release": true`，并补充自动打 tag / 打包 zip 的 Actions 工作流。

## 相关链接

- [MeoW 消息通知使用说明](plugins.v3/meowmsg/README.md)
- [MoviePilot V3 插件开发指南](https://github.com/jxxghp/MoviePilot-Plugins/blob/main/docs/Plugin_Development.md)
- [MoviePilot 官方插件市场](https://github.com/jxxghp/MoviePilot-Plugins)
