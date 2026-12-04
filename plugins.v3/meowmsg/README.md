# MeoW 消息通知

MoviePilot V3 通知插件：把宿主的通知、媒体海报与工作流消息推送到 MeoW App，支持智能双布局图文卡片、推送历史、仪表板与 AI 智能体联动。

作者：[XIGUA](https://github.com/wangtao6616-gif)

## 仓库地址变更（v2.8.1）

MeoW 后续版本通过 `MoviePilot-Plugins-XIGUA` 发布。如果 MoviePilot 的插件市场仓库列表里还有 `wangtao6616-gif/MoviePilot-Plugins-MeoW`，请将这一项替换为下方地址，保存后刷新市场。已使用新地址的用户可直接更新。

```text
https://github.com/wangtao6616-gif/MoviePilot-Plugins-XIGUA
```

## 安装

- 插件市场：在 MoviePilot 插件市场搜索「MeoW消息通知」安装。
- 手动安装：把整个 `meowmsg` 目录放入宿主的 `app/plugins/` 后重载插件。

## 配置项

| 配置 | 默认值 | 说明 |
| --- | --- | --- |
| 启用插件 | 关闭 | 开启后才处理通知事件 |
| 同时转发定向通知 | 关闭 | 转发指定其他渠道/用户的普通通知，私聊消息仍留原渠道 |
| 保存后发送图文测试 | 关闭 | 保存后立即推送一条测试卡片并自动复位 |
| MeoW 服务器地址 | `https://api.chuckfang.com` | 自建服务可换成自己的地址 |
| MeoW 昵称 | 空 | MeoW App 绑定的昵称，不支持包含斜杠 |
| 接收的通知类型 | 全部 | 多选；留空表示接收全部 |
| 消息排版模式 | 智能适配 | 可选：智能适配（图文卡片 / 纯文原生）、强制 HTML 卡片、始终纯文本 |
| 海报图文布局 | 智能双布局 | 自动将竖图放左侧、横图放上方，也可指定统一布局 |
| 多图优先展示 | 海报优先 | 可选：海报优先、剧照/原图优先；主副图可在卡片内一键互换 |
| 卡片宽度校准（vp） | `260` | 常规手机默认值，折叠屏或大屏可微调 |
| 详情正文字号（px） | `11` | 图文卡片按校准宽度显示 9–20 px，可按 1 px 微调。极简保图卡片也使用此字号。锁屏和原生纯文本跟随设备设置 |
| HTML 固定高度（px） | `0` | 填 `0` 时根据字号、海报比例和换行自动计算。正数指定固定高度 |
| 通知图标 URL（可选） | MoviePilot 图标 | 留空使用 MoviePilot 官方 PNG 图标 |

## 核心特性

- **智能双布局**：发送前探测图片真实宽高比（只读文件头，带超时与内存缓存），竖版海报走「左图右文」，横版剧照走「上图下文」，纯长文本通知走 MeoW 原生纯文本。
- 竖版短消息会等比缩放海报，并将正文垂直居中。演员名单、长链接等内容排过海报底部后会使用整行宽度。
- **锁屏净化**：去除 HTML 文档头等冗余标记，锁屏横幅只展示干净中文摘要与图标，进入 App 后渲染全端自适应卡片。
- **原位切图**：通知同时携带海报与剧照时，点击配图即可在卡片内原位切换，不跳转外部页面。
- 插件按 MeoW 使用的 UTF-16 代码单元预估正文长度。服务端返回 413 时，依次尝试极简保图卡片和纯文本摘要。
- **V3 联动**：配置页、带版式标注的推送历史详情页、仪表板与移动端小组件、工作流动作、AI 智能体工具与插件 API 均已接入。
- **推送记录清理（二次确认）**：详情页点「清空记录」只登记请求，需在 60 秒内点「确认删除」才会永久清空，删除后不可恢复；累计成功/失败统计保留，也可调用 `POST /history/clear`、`POST /history/clear/confirm`、`POST /history/clear/cancel` 接口操作。

## 插件 API

| 方法 | 路径 | 权限 | 用途 |
| --- | --- | --- | --- |
| GET | `/api/v1/plugin/MeoWMsg/history` | bear | 查询运行状态、推送统计与最近 30 条推送记录 |
| POST | `/api/v1/plugin/MeoWMsg/history/clear` | bear | 登记清空请求，等待二次确认 |
| POST | `/api/v1/plugin/MeoWMsg/history/clear/confirm` | bear | 确认清空：永久删除推送记录，不可恢复 |
| POST | `/api/v1/plugin/MeoWMsg/history/clear/cancel` | bear | 取消尚未确认的清空请求 |
| POST | `/api/v1/plugin/MeoWMsg/send` | bear | 使用当前配置发送一条图文或纯文本通知 |

## 相关链接

- [MoviePilot V3 插件开发指南](https://github.com/jxxghp/MoviePilot-Plugins/blob/main/docs/Plugin_Development.md)
- [MeoW 推送 API](https://www.chuckfang.com/MeoW/api_doc.html#methods)
