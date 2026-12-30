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
│       ├── policy.py        # 管理员校验、通知隔离与全局发送时段
│       ├── views.py         # 配置表单与推送记录
│       ├── notice.py        # 通知内容构建
│       ├── richtext.py      # 通知富文本清理、表格排版与纯文本回退
│       ├── dashboard.py     # 首页推送概览和手机小组件指标
│       └── README.md        # 插件使用说明
├── examples/meowmsg/        # 企业微信和 MeoW 双格式通知模板
├── icons/                   # 插件图标
└── scripts/
    ├── new_plugin.py        # 创建 V3 插件并登记到市场
    └── check_versions.py    # 索引和版本一致性自检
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

在仓库根目录运行以下命令，将示例中的 ID、展示名和简介换成新插件的信息。

```bash
python scripts/new_plugin.py MediaReport --name "媒体周报" --description "汇总本周入库的影视作品" --labels "媒体库"
```

命令会创建 `plugins.v3/mediareport/__init__.py`，并在 `package.v3.json` 中追加独立的 `MediaReport` 条目。新插件从 `1.0.0` 开始，带启用开关，默认使用 MoviePilot 图标。`--labels` 可省略，默认标签为“实用工具”。

在生成的目录里实现功能。自定义图标可放入 `icons/`，并同步修改类的 `plugin_icon` 和索引的 `icon`。额外 Python 依赖写在插件目录的 `pyproject.toml` 的 `[project].dependencies` 中。

开发完成后运行 `python scripts/check_versions.py`，把新插件目录、市场索引和相关资源一起提交并推送到 `main`。已添加此源的用户刷新插件市场后，即可按展示名搜索。

## 版本规则

- 索引 `version`、插件类 `plugin_version`、`history` 首项必须是同一个版本号。
- `history` 按语义版本从新到旧排列，新版本加在最前面。
- 更新插件后必须同时提升版本号，否则 MoviePilot 不会提示更新。

## 本地自检

```bash
python scripts/check_versions.py
```

脚本会检查 V3 源码目录和索引条目是否一一对应、主类名是否匹配、三处版本是否一致、`history` 是否倒序，以及本地图标是否存在。

插件测试使用 MoviePilot V3 的开发环境。假设已配置好的宿主源码位于同级目录 `MoviePilot`，在本仓库根目录运行以下 PowerShell 命令。

```powershell
$env:PYTHONPATH = (Resolve-Path ..\MoviePilot).Path
& ..\MoviePilot\.venv\Scripts\python.exe -m pytest -q tests
```

V3 测试通过宿主的 `prepare_v3_backend` 加载本仓插件，使用临时 SQLite 数据库并拦截外网请求。只检查仓库工具可单独运行 `python -m pytest tests/tools`。

## 安装方式说明

索引条目未声明 `"release": true` 时，MoviePilot 直接从仓库 `main` 分支读取源码文件安装，无需发布 Release；插件多变、更新频繁时这种方式维护成本最低。若以后想改成 GitHub Release 压缩包分发，可为条目加 `"release": true`，并补充自动打 tag / 打包 zip 的 Actions 工作流。

## 相关链接

- [MeoW 消息通知使用说明](plugins.v3/meowmsg/README.md)
- [企业微信和 MeoW 双格式通知模板，已在 MoviePilot v3.3.4、v3.4.1 验证](examples/meowmsg/notification-templates.json)
- [单独复制下载、入库和订阅富文本模板](plugins.v3/meowmsg/README.md#四套模板)
- [MoviePilot V3 插件开发指南](https://github.com/jxxghp/MoviePilot-Plugins/blob/main/docs/Plugin_Development.md)
- [MoviePilot 官方插件市场](https://github.com/jxxghp/MoviePilot-Plugins)
