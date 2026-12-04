"""将 MoviePilot V3 的通知推送到 MeoW。"""

import asyncio
from collections.abc import Mapping
from datetime import datetime
from threading import Lock
from typing import Any, Optional, Type
from urllib.parse import quote, urlsplit
from uuid import uuid4

from pydantic import BaseModel, Field

from app.schemas import Response
from app.schemas.types import EventType, MessageType
from app.schemas.workflow import ActionContext
from app.sdk import scheduler
from app.sdk.config import settings
from app.sdk.events import Event, eventmanager
from app.sdk.logging import logger
from app.sdk.network import RequestUtils
from app.sdk.plugin import _PluginBase

from .dashboard import build_overview_dashboard, build_overview_metrics
from .notice import (
    DEFAULT_BODY_FONT_SIZE,
    DEFAULT_CARD_WIDTH,
    MAX_BODY_FONT_SIZE,
    MIN_BODY_FONT_SIZE,
    MP_ICON,
    Notice,
    as_mapping,
    build_notice,
    clean,
    normalize_body_font_size,
    web_url,
)

DEFAULT_SERVER = "https://api.chuckfang.com"
PLUGIN_REPO_URL = "https://github.com/wangtao6616-gif/MoviePilot-Plugins-XIGUA"
OVERVIEW_KEY = "overview"
OVERVIEW_NAME = "MeoW 推送概览"
OVERVIEW_TITLE = "MeoW 消息通知"
HISTORY_LIMIT = 30
EMPTY_STATS = {"success": 0, "failed": 0, "last_time": "-"}
# 清空确认有效期（秒）：第一步点「清空记录」后需在该时间内再次确认，确认即永久删除
HISTORY_CONFIRM_TTL_SECONDS = 60
HISTORY_CONFIRM_KEY = "history_confirm"


def endpoint(server: str, nickname: str) -> str:
    """昵称只占一个路径段，自建服务可以使用路径前缀。"""
    if not web_url(server) or urlsplit(server).query or urlsplit(server).fragment:
        return ""
    if (not nickname or nickname in (".", "..") or "/" in nickname or "\\" in nickname
            or any(not c.isprintable() for c in nickname)):
        return ""
    return f"{server.rstrip('/')}/{quote(nickname, safe='')}"


def message_type(value: Any) -> tuple[str, str]:
    """兼容 V3 枚举、序列化的值及旧配置中保存的枚举名。"""
    raw = clean(getattr(value, "value", value))
    for item in MessageType:
        if raw in (item.name, item.value):
            return item.name, item.value
    return raw, raw


class MeoWNoticeInput(BaseModel):
    """AI 智能体调用 MeoW 推送的入参定义。"""

    title: str = Field(..., description="通知标题，简明概括内容")
    text: str = Field(..., description="通知正文内容")
    image: Optional[str] = Field(default="", description="可选，公网可访问的图片或海报 URL")
    link: Optional[str] = Field(default="", description="可选，点击通知后的跳转链接或 MoviePilot 相对路由")
    category: Optional[str] = Field(default="智能体", description="可选，MeoW 分类名（最多 10 个字）")


class MeoWSendRequest(BaseModel):
    """插件 API /send 的请求体。"""

    title: str = "MoviePilot"
    text: str = ""
    image: str = ""
    poster: str = ""
    link: str = ""
    category: str = "插件"
    render_mode: str = ""
    layout_mode: str = ""


class MeoWMsg(_PluginBase):
    """将 MoviePilot V3 通知、工作流与 AI 智能体消息推送到 MeoW。"""

    plugin_name = "MeoW消息通知"
    plugin_desc = "适配 MoviePilot V3：实探海报比例智能双布局、锁屏净化、原位切图、详情历史与智能体联动。"
    plugin_icon = "MeoW_A.png"
    plugin_version = "2.9.3"
    plugin_author = "XIGUA"
    author_url = "https://github.com/wangtao6616-gif"
    plugin_config_prefix = "meowmsg_"
    plugin_order = 27
    auth_level = 1

    _enabled = False
    _server = DEFAULT_SERVER
    _nickname = ""
    _endpoint = ""
    _msgtypes = frozenset()
    _include_directed = False
    _render_mode = "auto"
    _layout_mode = "auto"
    _image_priority = "poster"
    _card_width = DEFAULT_CARD_WIDTH
    _body_font_size = DEFAULT_BODY_FONT_SIZE
    _html_height = 0
    _icon_url = MP_ICON
    _test_scheduled = False
    _history_lock = Lock()
    _dashboard_pop_id: str | None = None

    def init_plugin(self, config: dict | None = None) -> None:
        """重新读取当前实例配置，保留旧版配置字段兼容性。"""
        self.stop_service()
        config = config or {}
        self._enabled = bool(config.get("enabled"))
        self._server = clean(config.get("server")) or DEFAULT_SERVER
        self._nickname = clean(config.get("nickname"))
        self._endpoint = endpoint(self._server, self._nickname)

        selected = config.get("msgtypes") or []
        if isinstance(selected, str):
            selected = [selected]
        self._msgtypes = frozenset(message_type(value)[0] for value in selected)
        self._include_directed = bool(config.get("include_directed"))

        mode = clean(config.get("render_mode")) or "auto"
        self._render_mode = mode if mode in ("auto", "html", "text") else "auto"

        layout = clean(config.get("layout_mode")) or "auto"
        self._layout_mode = layout if layout in ("auto", "portrait", "landscape") else "auto"

        prio = clean(config.get("image_priority")) or "poster"
        self._image_priority = prio if prio in ("poster", "image") else "poster"

        try:
            self._card_width = max(180, min(500, int(config.get("card_width") or DEFAULT_CARD_WIDTH)))
        except (TypeError, ValueError):
            self._card_width = DEFAULT_CARD_WIDTH
        self._body_font_size = normalize_body_font_size(config.get("body_font_size"))

        try:
            self._html_height = max(0, int(config.get("html_height") or 0))
        except (TypeError, ValueError):
            self._html_height = 0

        self._icon_url = web_url(config.get("icon_url")) or MP_ICON

        if self._enabled and not self._endpoint:
            logger.warning("MeoW 未就绪，请检查服务器地址和昵称")

        if config.get("onlyonce"):
            if self.update_config({**config, "onlyonce": False}) is False:
                logger.warning("MeoW 测试开关复位失败，请重新保存配置")
                return
            schedule = getattr(scheduler, "add_plugin_once_job", None)
            if schedule and schedule(
                self.__class__.__name__,
                "test",
                self._test_notice,
                "MeoW 图文测试",
                delay_seconds=1,
            ):
                self._test_scheduled = True
            else:
                self._test_notice()

    def _test_notice(self) -> None:
        """验证 MP 图标、锁屏纯文本摘要、智能双布局卡片与点击跳转。"""
        self._test_scheduled = False
        self._deliver(
            {
                "title": "MoviePilot 图文排版测试",
                "rich_content": {
                    "blocks": [
                        {
                            "title": "入库通知示例",
                            "text": (
                                f"详情字号：{self._body_font_size} px\n"
                                "类型：科幻电影\n状态：已整理到媒体库"
                            ),
                        }
                    ]
                },
                "poster": self._icon_url,
                "link": "#/plugins",
            },
            "插件",
        )

    def get_state(self) -> bool:
        """启用且已配置有效接收地址时就绪。"""
        return self._enabled and bool(self._endpoint)

    # ------------------------------------------------------------------
    # 配置表单（Vuetify 标准栅格排版）
    # ------------------------------------------------------------------
    def get_form(self) -> tuple[list, dict]:
        """返回分栏清爽的 Vuetify 配置表单。"""
        return [
            {
                "component": "VForm",
                "content": [
                    {
                        "component": "VRow",
                        "content": [
                            {
                                "component": "VCol",
                                "props": {"cols": 12, "md": 4},
                                "content": [
                                    {
                                        "component": "VSwitch",
                                        "props": {
                                            "model": "enabled",
                                            "label": "启用插件",
                                            "color": "primary",
                                        },
                                    }
                                ],
                            },
                            {
                                "component": "VCol",
                                "props": {"cols": 12, "md": 4},
                                "content": [
                                    {
                                        "component": "VSwitch",
                                        "props": {
                                            "model": "include_directed",
                                            "label": "同时转发定向通知",
                                            "hint": "转发指定其他渠道/用户的普通通知，私聊消息仍留原渠道",
                                            "persistent-hint": True,
                                        },
                                    }
                                ],
                            },
                            {
                                "component": "VCol",
                                "props": {"cols": 12, "md": 4},
                                "content": [
                                    {
                                        "component": "VSwitch",
                                        "props": {
                                            "model": "onlyonce",
                                            "label": "保存后发送图文测试",
                                            "hint": "保存后立即推送测试卡片并自动复位",
                                            "persistent-hint": True,
                                        },
                                    }
                                ],
                            },
                        ],
                    },
                    {
                        "component": "VRow",
                        "content": [
                            {
                                "component": "VCol",
                                "props": {"cols": 12, "md": 6},
                                "content": [
                                    {
                                        "component": "VTextField",
                                        "props": {
                                            "model": "server",
                                            "label": "MeoW 服务器地址",
                                            "placeholder": DEFAULT_SERVER,
                                            "hint": "官方服务默认 https://api.chuckfang.com",
                                            "persistent-hint": True,
                                        },
                                    }
                                ],
                            },
                            {
                                "component": "VCol",
                                "props": {"cols": 12, "md": 6},
                                "content": [
                                    {
                                        "component": "VTextField",
                                        "props": {
                                            "model": "nickname",
                                            "label": "MeoW 昵称",
                                            "placeholder": "填写 MeoW App 绑定昵称",
                                            "hint": "不支持包含斜杠 /",
                                            "persistent-hint": True,
                                        },
                                    }
                                ],
                            },
                        ],
                    },
                    {
                        "component": "VRow",
                        "content": [
                            {
                                "component": "VCol",
                                "props": {"cols": 12},
                                "content": [
                                    {
                                        "component": "VSelect",
                                        "props": {
                                            "model": "msgtypes",
                                            "label": "接收的通知类型（留空接收全部）",
                                            "multiple": True,
                                            "chips": True,
                                            "closable-chips": True,
                                            "clearable": True,
                                            "items": [
                                                {"title": item.value, "value": item.name}
                                                for item in MessageType
                                            ],
                                        },
                                    }
                                ],
                            }
                        ],
                    },
                    {
                        "component": "VRow",
                        "content": [
                            {
                                "component": "VCol",
                                "props": {"cols": 12, "md": 4},
                                "content": [
                                    {
                                        "component": "VSelect",
                                        "props": {
                                            "model": "render_mode",
                                            "label": "消息排版模式",
                                            "items": [
                                                {"title": "智能适配（图文卡片 / 纯文原生）", "value": "auto"},
                                                {"title": "强制 HTML 卡片", "value": "html"},
                                                {"title": "始终纯文本（原生自适应）", "value": "text"},
                                            ],
                                            "hint": "签到等纯长文本走原生，含海报走智能卡片",
                                            "persistent-hint": True,
                                        },
                                    }
                                ],
                            },
                            {
                                "component": "VCol",
                                "props": {"cols": 12, "md": 4},
                                "content": [
                                    {
                                        "component": "VSelect",
                                        "props": {
                                            "model": "layout_mode",
                                            "label": "海报图文布局",
                                            "items": [
                                                {"title": "智能双布局（竖图在左 / 横图在上）", "value": "auto"},
                                                {"title": "统一左图右文（影院紧凑卡片）", "value": "portrait"},
                                                {"title": "统一上图下文（宽幅海报卡片）", "value": "landscape"},
                                            ],
                                            "hint": "自动探测图片真实宽高比选择最佳版式",
                                            "persistent-hint": True,
                                        },
                                    }
                                ],
                            },
                            {
                                "component": "VCol",
                                "props": {"cols": 12, "md": 4},
                                "content": [
                                    {
                                        "component": "VSelect",
                                        "props": {
                                            "model": "image_priority",
                                            "label": "多图优先展示",
                                            "items": [
                                                {"title": "海报优先（副图支持原位切换）", "value": "poster"},
                                                {"title": "剧照/原图优先（副图支持原位切换）", "value": "image"},
                                            ],
                                            "hint": "同时存在海报和剧照时主图与副图一键互换",
                                            "persistent-hint": True,
                                        },
                                    }
                                ],
                            },
                        ],
                    },
                    {
                        "component": "VRow",
                        "content": [
                            {
                                "component": "VCol",
                                "props": {"cols": 12, "md": 6},
                                "content": [
                                    {
                                        "component": "VTextField",
                                        "props": {
                                            "model": "body_font_size",
                                            "label": "详情正文字号（px）",
                                            "type": "number",
                                            "min": MIN_BODY_FONT_SIZE,
                                            "max": MAX_BODY_FONT_SIZE,
                                            "step": 1,
                                            "placeholder": str(DEFAULT_BODY_FONT_SIZE),
                                            "hint": (
                                                f"{MIN_BODY_FONT_SIZE}–{MAX_BODY_FONT_SIZE} px，默认 {DEFAULT_BODY_FONT_SIZE}。"
                                                "应用于 MeoW 图文卡片。"
                                            ),
                                            "persistent-hint": True,
                                        },
                                    }
                                ],
                            },
                            {
                                "component": "VCol",
                                "props": {"cols": 12, "md": 6},
                                "content": [
                                    {
                                        "component": "VTextField",
                                        "props": {
                                            "model": "card_width",
                                            "label": "卡片宽度校准（vp）",
                                            "type": "number",
                                            "placeholder": str(DEFAULT_CARD_WIDTH),
                                            "hint": "默认 260，用于估算自动高度与字号。图文比例随显示宽度变化",
                                            "persistent-hint": True,
                                        },
                                    }
                                ],
                            },
                            {
                                "component": "VCol",
                                "props": {"cols": 12, "md": 6},
                                "content": [
                                    {
                                        "component": "VTextField",
                                        "props": {
                                            "model": "html_height",
                                            "label": "HTML 固定高度（px）",
                                            "type": "number",
                                            "placeholder": "0",
                                            "hint": "填 0 按主图、正文和按钮估算高度，切图时副图等比缩放",
                                            "persistent-hint": True,
                                        },
                                    }
                                ],
                            },
                            {
                                "component": "VCol",
                                "props": {"cols": 12, "md": 6},
                                "content": [
                                    {
                                        "component": "VTextField",
                                        "props": {
                                            "model": "icon_url",
                                            "label": "通知图标 URL（可选）",
                                            "placeholder": MP_ICON,
                                            "hint": "留空默认使用 MoviePilot 官方 PNG 图标",
                                            "persistent-hint": True,
                                        },
                                    }
                                ],
                            },
                        ],
                    },
                    {
                        "component": "VRow",
                        "content": [
                            {
                                "component": "VCol",
                                "props": {"cols": 12},
                                "content": [
                                    {
                                        "component": "VAlert",
                                        "props": {
                                            "type": "info",
                                            "variant": "tonal",
                                            "text": (
                                                "调整字号后，可勾选「保存后发送图文测试」在 MeoW 中查看效果。"
                                                "锁屏摘要和原生纯文本的字号由设备控制。"
                                            ),
                                        },
                                    }
                                ],
                            }
                        ],
                    },
                ],
            }
        ], {
            "enabled": False,
            "server": DEFAULT_SERVER,
            "nickname": "",
            "msgtypes": [],
            "include_directed": False,
            "onlyonce": False,
            "render_mode": "auto",
            "layout_mode": "auto",
            "image_priority": "poster",
            "card_width": DEFAULT_CARD_WIDTH,
            "body_font_size": DEFAULT_BODY_FONT_SIZE,
            "html_height": 0,
            "icon_url": MP_ICON,
        }

    # ------------------------------------------------------------------
    # 插件详情页（推送统计 + 最近 30 条记录）
    # ------------------------------------------------------------------
    def _load_stats(self) -> dict[str, Any]:
        stats = self.get_data("stats")
        if not isinstance(stats, dict):
            return EMPTY_STATS.copy()
        return {
            "success": int(stats.get("success") or 0),
            "failed": int(stats.get("failed") or 0),
            "last_time": str(stats.get("last_time") or "-"),
        }

    def _load_history(self) -> list[dict[str, Any]]:
        history = self.get_data("history")
        return history if isinstance(history, list) else []

    def _load_confirm(self) -> Optional[dict[str, Any]]:
        """读取等待二次确认的清空请求；过期的请求会被立即清理。"""
        pending = self.get_data(HISTORY_CONFIRM_KEY)
        if not isinstance(pending, dict):
            return None
        try:
            created = float(pending.get("ts") or 0)
        except (TypeError, ValueError):
            created = 0
        if not created or datetime.now().timestamp() - created > HISTORY_CONFIRM_TTL_SECONDS:
            self.del_data(HISTORY_CONFIRM_KEY)
            return None
        try:
            count = int(pending.get("count") or 0)
        except (TypeError, ValueError):
            count = 0
        return {"count": count}

    def _record_delivery(self, notice: Notice, ok: bool, detail: str, *, compact: bool = False) -> None:
        with self._history_lock:
            now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            stats = self._load_stats()
            stats["success" if ok else "failed"] += 1
            stats["last_time"] = now
            self.save_data("stats", stats)

            history = self._load_history()
            record = {
                "time": now,
                "category": notice.category or "其它",
                "title": notice.title or "MoviePilot",
                "mode": "摘要纯文本" if compact else notice.mode_label,
                "height": notice.html_height if (notice.html and not compact) else 0,
                "ok": ok,
                "detail": detail,
            }
            self.save_data("history", [record, *history[:HISTORY_LIMIT - 1]])

    def get_page(self) -> list[dict]:
        """返回插件详情页：状态概览卡片 + 最近推送记录表。"""
        with self._history_lock:
            stats = self._load_stats()
            history = self._load_history()
            pending = self._load_confirm()
        layout_map = {"auto": "智能双布局", "portrait": "左图右文", "landscape": "上图下文"}
        ready = self.get_state()

        summary_cards = [
            ("服务状态", "运行中" if ready else "未就绪", "success" if ready else "warning"),
            ("绑定昵称", self._nickname or "未配置", "primary"),
            ("图文版式", layout_map.get(self._layout_mode, "智能双布局"), "info"),
            ("成功 / 失败", f"{stats['success']} / {stats['failed']}", "success" if stats["failed"] == 0 else "error"),
        ]

        card_cols = [
            {
                "component": "VCol",
                "props": {"cols": 6, "md": 3},
                "content": [
                    {
                        "component": "VCard",
                        "props": {"variant": "tonal"},
                        "content": [
                            {
                                "component": "VCardText",
                                "content": [
                                    {
                                        "component": "div",
                                        "props": {"class": "text-caption text-medium-emphasis mb-1"},
                                        "text": label,
                                    },
                                    {
                                        "component": "div",
                                        "props": {"class": f"text-h6 font-weight-bold text-{color}"},
                                        "text": value,
                                    },
                                ],
                            }
                        ],
                    }
                ],
            }
            for label, value, color in summary_cards
        ]

        if pending:
            # 二次确认：只有第一步登记过请求，才会出现永久删除入口
            count = pending["count"]
            prompt = (
                f"确认永久删除 {count} 条推送记录并重置统计？" if count
                else "确认重置成功 / 失败统计？"
            )
            toolbar = {
                "component": "div",
                "props": {"class": "d-flex align-center justify-space-between flex-wrap gap-2 mb-2"},
                "content": [
                    {
                        "component": "span",
                        "props": {"class": "text-caption text-error font-weight-medium"},
                        "text": (
                            f"{prompt}操作后无法恢复，请在 {HISTORY_CONFIRM_TTL_SECONDS} 秒内确认。"
                        ),
                    },
                    {
                        "component": "div",
                        "props": {"class": "d-flex ga-2"},
                        "content": [
                            {
                                "component": "VBtn",
                                "props": {
                                    "size": "small",
                                    "color": "error",
                                    "variant": "flat",
                                    "prepend-icon": "mdi-delete-forever",
                                },
                                "text": "确认删除",
                                "events": {
                                    "click": {
                                        "api": "/plugin/MeoWMsg/history/clear/confirm",
                                        "method": "POST",
                                        "params": {},
                                    }
                                },
                            },
                            {
                                "component": "VBtn",
                                "props": {
                                    "size": "small",
                                    "variant": "text",
                                },
                                "text": "取消",
                                "events": {
                                    "click": {
                                        "api": "/plugin/MeoWMsg/history/clear/cancel",
                                        "method": "POST",
                                        "params": {},
                                    }
                                },
                            },
                        ],
                    },
                ],
            }
        else:
            buttons: list[dict[str, Any]] = []
            if history or stats != EMPTY_STATS:
                buttons.append(
                    {
                        "component": "VBtn",
                        "props": {
                            "size": "small",
                            "color": "error",
                            "variant": "tonal",
                            "prepend-icon": "mdi-delete-sweep",
                        },
                        "text": "清空记录",
                        # 详情页由 PageRender 渲染，只执行节点 events 映射，不执行 props.onclick 字符串
                        "events": {
                            "click": {
                                "api": "/plugin/MeoWMsg/history/clear",
                                "method": "POST",
                                "params": {},
                            }
                        },
                    }
                )
            toolbar = {
                "component": "div",
                "props": {"class": "d-flex align-center justify-space-between flex-wrap gap-2 mb-2"},
                "content": [
                    {
                        "component": "span",
                        "props": {"class": "text-caption text-medium-emphasis"},
                        "text": f"共 {len(history)} 条，最多保留 {HISTORY_LIMIT} 条",
                    },
                    {"component": "div", "props": {"class": "d-flex ga-2"}, "content": buttons},
                ],
            }

        if history:
            rows = []
            for item in history:
                ok = bool(item.get("ok"))
                mode_text = item.get("mode") or "-"
                if item.get("height"):
                    mode_text = f"{mode_text} ({item['height']}vp)"
                rows.append(
                    {
                        "component": "tr",
                        "content": [
                            {"component": "td", "props": {"class": "text-no-wrap"}, "text": item.get("time", "-")},
                            {
                                "component": "td",
                                "content": [
                                    {
                                        "component": "VChip",
                                        "props": {"size": "x-small", "color": "primary", "variant": "tonal"},
                                        "text": item.get("category", "其它"),
                                    }
                                ],
                            },
                            {"component": "td", "text": item.get("title", "-")},
                            {"component": "td", "props": {"class": "text-no-wrap"}, "text": mode_text},
                            {
                                "component": "td",
                                "props": {"class": "text-no-wrap"},
                                "content": [
                                    {
                                        "component": "VChip",
                                        "props": {
                                            "size": "x-small",
                                            "color": "success" if ok else "error",
                                            "variant": "flat",
                                        },
                                        "text": "已送达" if ok else (item.get("detail") or "失败"),
                                    }
                                ],
                            },
                        ],
                    }
                )
            history_body = [
                toolbar,
                {
                    "component": "VTable",
                    "props": {"hover": True, "density": "comfortable"},
                    "content": [
                        {
                            "component": "thead",
                            "content": [
                                {
                                    "component": "tr",
                                    "content": [
                                        {"component": "th", "text": "时间"},
                                        {"component": "th", "text": "分类"},
                                        {"component": "th", "text": "标题"},
                                        {"component": "th", "text": "版式"},
                                        {"component": "th", "text": "状态"},
                                    ],
                                }
                            ],
                        },
                        {"component": "tbody", "content": rows},
                    ],
                }
            ]
        else:
            history_body = [toolbar]
            history_body.append(
                {
                    "component": "VAlert",
                    "props": {
                        "type": "info",
                        "variant": "tonal",
                        "text": "暂无推送记录。可在设置中打开「保存后发送图文测试」验证连通性。",
                    },
                }
            )

        return [
            {
                "component": "VAlert",
                "props": {"type": "info", "variant": "tonal", "class": "mb-4", "title": "MeoW 插件仓库已更名"},
                "content": [
                    {
                        "component": "span",
                        "text": "如果插件市场里还保存着 MoviePilot-Plugins-MeoW，请把这一项替换为下方地址，保存后刷新市场。",
                    },
                    {
                        "component": "a",
                        "props": {
                            "href": PLUGIN_REPO_URL,
                            "target": "_blank",
                            "rel": "noopener noreferrer",
                            "style": "display:block;overflow-wrap:anywhere",
                        },
                        "text": PLUGIN_REPO_URL,
                    },
                ],
            },
            {"component": "VRow", "content": card_cols},
            {
                "component": "VRow",
                "props": {"class": "mt-2"},
                "content": [
                    {
                        "component": "VCol",
                        "props": {"cols": 12},
                        "content": [
                            {
                                "component": "VCard",
                                "props": {"variant": "outlined"},
                                "content": [
                                    {
                                        "component": "VCardTitle",
                                        "props": {"class": "text-subtitle-1"},
                                        "text": f"最近推送记录（最多保留 {HISTORY_LIMIT} 条 · 最近更新 {stats['last_time']}）",
                                    },
                                    {"component": "VCardText", "content": history_body},
                                ],
                            }
                        ],
                    }
                ],
            },
        ]

    # ------------------------------------------------------------------
    # V3 仪表板 & 移动端小组件
    # ------------------------------------------------------------------
    def _load_overview(self) -> tuple[dict[str, Any], list[Mapping[str, Any]]]:
        """在持有历史锁时读取推送概览。"""
        stats = self._load_stats()
        history = [item for item in self._load_history() if isinstance(item, Mapping)][:HISTORY_LIMIT]
        return stats, history

    def get_dashboard_meta(self) -> list[dict[str, str]]:
        if not self.get_state():
            return []
        return [
            {
                "key": OVERVIEW_KEY,
                "name": OVERVIEW_NAME,
                "description": "展示 MeoW 推送指标、分类动态与全量历史弹窗",
                "kind": "custom",
            }
        ]

    def get_dashboard(self, key: str = OVERVIEW_KEY, **kwargs) -> tuple[dict[str, int], dict[str, Any], list[dict]] | None:
        if key not in ("", OVERVIEW_KEY):
            return None
        with self._history_lock:
            stats, history = self._load_overview()
            if self._dashboard_pop_id is None:
                self._dashboard_pop_id = f"meow-pop-{uuid4().hex}"
            pop_id = self._dashboard_pop_id
        server = self._server.rstrip("/")
        server_label = (
            "官方节点" if server == DEFAULT_SERVER else urlsplit(web_url(server)).hostname or "自建节点"
        )
        cols = {"cols": 12, "md": 6}
        attrs = {
            "title": OVERVIEW_TITLE,
            "subtitle": f"成功 {stats['success']} · 失败 {stats['failed']}",
            "border": False,
            "refresh": 30,
        }
        elements = build_overview_dashboard(
            stats,
            history,
            pop_id=pop_id,
            ready=self.get_state(),
            title=attrs["title"],
            icon=self.plugin_icon,
            server_label=server_label,
            nickname=self._nickname,
            render_mode=self._render_mode,
            layout_mode=self._layout_mode,
            card_width=self._card_width,
            body_font_size=self._body_font_size,
            history_limit=HISTORY_LIMIT,
        )
        return cols, attrs, elements

    def get_widgets(self) -> list[dict[str, str]]:
        if not self.get_state():
            return []
        return [{
            "key": OVERVIEW_KEY,
            "name": OVERVIEW_NAME,
            "kind": "metrics",
            "description": "查看推送指标和最近四条通知",
        }]

    def get_widget_data(self, key: str = "") -> dict[str, Any] | None:
        if key not in ("", OVERVIEW_KEY) or not self.get_state():
            return None
        with self._history_lock:
            stats, history = self._load_overview()
        return {
            "title": OVERVIEW_TITLE,
            "subtitle": f"成功 {stats['success']} · 失败 {stats['failed']}",
            "kind": "metrics",
            "metrics": build_overview_metrics(
                stats, history, render_mode=self._render_mode, layout_mode=self._layout_mode,
                body_font_size=self._body_font_size, history_limit=HISTORY_LIMIT,
            ),
            "items": [
                {
                    "id": f"notice-{index}",
                    "title": clean(item.get("title")) or "MoviePilot",
                    "subtitle": clean(item.get("category")) or "其它",
                    "trailing": "已送达" if item.get("ok") else "失败",
                }
                for index, item in enumerate(history[:4])
            ],
        }

    # ------------------------------------------------------------------
    # V3 插件 API
    # ------------------------------------------------------------------
    def get_api(self) -> list[dict[str, Any]]:
        return [
            {
                "path": "/history",
                "endpoint": self.api_history,
                "methods": ["GET"],
                "auth": "bear",
                "summary": "获取 MeoW 推送统计与历史",
                "description": "返回插件运行状态、累计成功/失败计数及最近推送记录",
            },
            {
                "path": "/history/clear",
                "endpoint": self.api_clear_history,
                "methods": ["POST"],
                "auth": "bear",
                "summary": "登记清空推送记录请求",
                "description": "第一步：登记推送记录与统计的清空请求，等待用户在详情页二次确认",
            },
            {
                "path": "/history/clear/confirm",
                "endpoint": self.api_confirm_clear_history,
                "methods": ["POST"],
                "auth": "bear",
                "summary": "确认清空推送记录",
                "description": "第二步：确认后永久删除推送记录并重置成功/失败统计和最近更新时间",
            },
            {
                "path": "/history/clear/cancel",
                "endpoint": self.api_cancel_clear_history,
                "methods": ["POST"],
                "auth": "bear",
                "summary": "取消清空推送记录",
                "description": "取消尚未确认的清空请求，推送记录保持不变",
            },
            {
                "path": "/send",
                "endpoint": self.api_send,
                "methods": ["POST"],
                "auth": "bear",
                "summary": "通过 MeoW 发送通知",
                "description": "使用当前插件配置向 MeoW 推送一条图文或纯文本通知",
            },
        ]

    def api_history(self) -> Response:
        with self._history_lock:
            stats = self._load_stats()
            history = self._load_history()
        return Response(
            success=True,
            data={
                "ready": self.get_state(),
                "render_mode": self._render_mode,
                "layout_mode": self._layout_mode,
                "card_width": self._card_width,
                "body_font_size": self._body_font_size,
                "stats": stats,
                "history": history,
            },
        )

    def api_clear_history(self) -> Response:
        """第一步：登记待确认的清空请求，等待用户二次确认。"""
        with self._history_lock:
            count = len(self._load_history())
            if not count and self._load_stats() == EMPTY_STATS:
                self.del_data(HISTORY_CONFIRM_KEY)
                return Response(success=True, message="暂无推送记录和统计，无需清理")
            self.save_data(
                HISTORY_CONFIRM_KEY,
                {"ts": datetime.now().timestamp(), "count": count},
            )
        logger.info(f"MeoW 已登记清空请求，等待二次确认：{count} 条")
        action = f"清空 {count} 条记录并重置统计" if count else "重置推送统计"
        return Response(
            success=True,
            message=f"请在 {HISTORY_CONFIRM_TTL_SECONDS} 秒内确认{action}",
        )

    def api_confirm_clear_history(self) -> Response:
        """第二步：确认后永久删除推送记录并重置统计。"""
        with self._history_lock:
            if not self._load_confirm():
                return Response(success=False, message="确认已失效，请重新点击「清空记录」")
            count = len(self._load_history())
            self.save_data("history", [])
            self.del_data("stats")
            # 两项数据都清理完成后再移除确认请求，以便写入失败时重试。
            self.del_data(HISTORY_CONFIRM_KEY)
        message = f"已永久删除 {count} 条推送记录并重置统计" if count else "已重置推送统计"
        logger.info(f"MeoW {message}")
        return Response(success=True, message=message)

    def api_cancel_clear_history(self) -> Response:
        """取消等待确认的清空请求。"""
        with self._history_lock:
            self.del_data(HISTORY_CONFIRM_KEY)
        return Response(success=True, message="已取消清空")

    def api_send(self, body: MeoWSendRequest) -> Response:
        if not self.get_state():
            return Response(success=False, message="MeoW 插件未启用或未配置有效昵称")
        ok = self._deliver(
            {
                "title": body.title,
                "text": body.text,
                "image": body.image,
                "poster": body.poster,
                "link": body.link,
            },
            body.category or "插件",
            render_mode=body.render_mode or self._render_mode,
            layout_mode=body.layout_mode or self._layout_mode,
        )
        return Response(success=ok, message="已发送" if ok else "发送失败，请查看插件日志")

    # ------------------------------------------------------------------
    # V3 AI 智能体工具扩展
    # ------------------------------------------------------------------
    def get_agent_tools(self) -> list[Type]:
        """向 MoviePilot V3 AI 智能体注册 MeoW 推送工具。"""
        if not self.get_state():
            return []
        try:
            from app.agent.tools.base import MoviePilotTool
        except Exception:
            return []

        plugin = self

        class SendMeoWNoticeTool(MoviePilotTool):
            """向用户手机推送 MeoW 通知。"""

            name: str = "send_meow_notice"
            description: str = (
                "通过 MeoW 向用户的手机发送一条图文或纯文本通知。"
                "当用户要求把搜索结果、订阅状态、整理摘要或提醒推送到手机时调用。"
            )
            args_schema: Type[BaseModel] = MeoWNoticeInput

            def get_tool_message(self, **kwargs) -> Optional[str]:
                title = clean(kwargs.get("title")) or "MoviePilot 通知"
                return f"正在通过 MeoW 推送通知：{title}"

            async def run(
                self,
                title: str,
                text: str,
                image: str = "",
                link: str = "",
                category: str = "智能体",
                **kwargs,
            ) -> str:
                ok = await asyncio.to_thread(
                    plugin._deliver,
                    {"title": title, "text": text, "image": image, "link": link},
                    category or "智能体",
                )
                return "已成功推送到 MeoW。" if ok else "MeoW 推送失败，请检查插件配置与日志。"

        return [SendMeoWNoticeTool]

    # ------------------------------------------------------------------
    # V3 通知事件监听与发送核心
    # ------------------------------------------------------------------
    @eventmanager.register(EventType.NoticeMessage)
    def send(self, event: Event) -> None:
        """接收同步及异步通知链发出的 NoticeMessage。"""
        if not self.get_state():
            return
        outer = as_mapping(event.event_data)
        inner = as_mapping(outer.get("message"))
        for part in (outer, inner):
            if part.get("private_delivery"):
                return
            directed = (
                part.get("channel")
                or part.get("source")
                or part.get("userid") is not None
                or (part.get("username") and str(part["username"]) != settings.SUPERUSER)
            )
            if directed and not self._include_directed:
                return
        data = {**outer, **inner} if inner else outer
        key, label = message_type(
            inner.get("mtype") or inner.get("type") or outer.get("type") or outer.get("mtype")
        )
        if key and self._msgtypes and key not in self._msgtypes:
            return
        self._deliver(data, label or "其它")

    def _deliver(
        self,
        data: Mapping,
        category: str,
        *,
        render_mode: str | None = None,
        layout_mode: str | None = None,
    ) -> bool:
        """发送整条通知：若触发 413，优先降级为极简保图卡片，再退化为纯文本摘要。"""
        url = self._endpoint
        if not url:
            logger.warning("MeoW 发送失败，请检查服务器地址和昵称")
            return False
        notice = build_notice(
            data,
            category,
            render_mode=render_mode or self._render_mode,
            layout_mode=layout_mode or self._layout_mode,
            image_priority=self._image_priority,
            card_width=self._card_width,
            body_font_size=self._body_font_size,
            html_height=self._html_height,
            icon_url=self._icon_url,
        )
        if notice is None:
            return False
        code, ok, detail = self._post(url, notice, tier="full")
        compact_used = False
        if code == 413 and notice.mini_html:
            logger.info("MeoW 提示通知偏长，降级为极简保图卡片重试")
            code, ok, detail = self._post(url, notice, tier="mini_html")
        if code == 413:
            logger.info("MeoW 仍拒绝超长通知，改发纯文本摘要")
            compact_used = True
            _, ok, detail = self._post(url, notice, tier="compact")
        self._record_delivery(notice, ok, detail, compact=compact_used)
        return ok

    @staticmethod
    def _post(url: str, notice: Notice, *, tier: str = "full") -> tuple[int | None, bool, str]:
        """同时检查 HTTP、业务状态和 data；异常时不记录昵称、URL 或消息内容。"""
        payload, params = notice.payload(tier=tier)
        try:
            response = RequestUtils(timeout=10, verify=True, content_type="application/json").post_res(
                url, json=payload, params=params, allow_redirects=False
            )
            if response is None:
                logger.warning("MeoW 发送失败，未收到响应")
                return None, False, "无响应"
            status = response.status_code
            if not 200 <= status < 300:
                logger.warning(f"MeoW 发送失败，HTTP {status}")
                return status, False, f"HTTP {status}"
            result = response.json()
            if not isinstance(result, dict):
                raise ValueError("response")
            code = result.get("status")
            if code == 200 and result.get("data") is True:
                logger.info("MeoW 通知已发送")
                return code, True, "OK"
            hints = {
                200: "请检查接收设备",
                400: "请检查通知参数",
                403: "请检查发送权限",
                404: "请检查昵称及设备注册",
                413: "通知内容过长",
                429: "已触发发送频率限制",
            }
            reason = hints.get(code, "服务端未确认成功")
            logger.warning(f"MeoW 未投递（业务码 {code if isinstance(code, int) else '未知'}），{reason}")
            return code, False, reason
        except Exception as error:
            logger.warning(f"MeoW 请求或响应异常（{type(error).__name__}）")
            return None, False, type(error).__name__

    # ------------------------------------------------------------------
    # V3 工作流动作（支持自动拾取上一步媒体海报）
    # ------------------------------------------------------------------
    def get_actions(self) -> list[dict]:
        """在工作流的「调用插件」动作中提供独立的 MeoW 发送入口。"""
        if not self.get_state():
            return []
        return [
            {
                "id": "send_notice",
                "name": "发送 MeoW 图文通知",
                "func": self.send_workflow,
                "kwargs": {},
            }
        ]

    @staticmethod
    def _extract_context_images(context: ActionContext) -> tuple[str, str]:
        """若工作流未手动指定图片，尝试从前序媒体列表分别提取海报与背景图。"""
        poster = ""
        backdrop = ""
        for media in getattr(context, "medias", None) or []:
            item = as_mapping(media)
            if not poster:
                poster = web_url(item.get("poster_path"), relative=True)
            if not backdrop:
                backdrop = web_url(item.get("backdrop_path") or item.get("image"), relative=True)
            if poster and backdrop:
                break
        return poster, backdrop

    def send_workflow(
        self,
        context: ActionContext,
        title: str = "",
        text: str = "",
        image: str = "",
        poster: str = "",
        link: str = "",
        category: str = "工作流",
        render_mode: str = "",
        layout_mode: str = "",
    ) -> tuple[bool, ActionContext]:
        """使用显式参数或上一步的文本、媒体海报/背景图与执行记录推送。"""
        if not self.get_state():
            return False, context
        body = clean(text) or clean(context.content)
        if not body:
            body = "\n".join(
                f"{step.action}：{step.message}"
                for step in (context.execute_history or [])
                if step.message
            )
        ctx_poster, ctx_backdrop = self._extract_context_images(context)
        ok = self._deliver(
            {
                "title": clean(title) or "MoviePilot 工作流",
                "text": body,
                "poster": clean(poster) or ctx_poster,
                "image": clean(image) or ctx_backdrop,
                "link": link or "#/workflow",
            },
            clean(category) or "工作流",
            render_mode=clean(render_mode) or self._render_mode,
            layout_mode=clean(layout_mode) or self._layout_mode,
        )
        return ok, context

    def stop_service(self) -> None:
        """停用事件处理，取消本实例尚未发出的测试通知。"""
        self._enabled = False
        self._endpoint = ""
        if self._test_scheduled:
            scheduler.remove_plugin_once_job(self.__class__.__name__, "test")
            self._test_scheduled = False
