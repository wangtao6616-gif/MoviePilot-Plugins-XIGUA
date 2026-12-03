"""MeoW 消息通知插件测试。"""

import json
import time
from typing import Any

from app.plugins.meowmsg import MeoWMsg, endpoint, message_type
from app.plugins.meowmsg.notice import (
    Notice,
    build_notice,
    parse_image_dimensions,
)
from app.schemas.types import MessageType


def _make_plugin() -> MeoWMsg:
    """构造不依赖宿主生命周期的插件实例。"""
    return object.__new__(MeoWMsg)


def _png_header(width: int, height: int) -> bytes:
    """拼一段最小的 PNG 文件头，用于验证尺寸解析。"""
    return b"\x89PNG\r\n\x1a\n" + b"\x00\x00\x00\rIHDR" + width.to_bytes(4, "big") + height.to_bytes(4, "big")


def test_plugin_metadata() -> None:
    """插件元数据应与市场索引保持一致。"""
    plugin = _make_plugin()
    assert plugin.plugin_name == "MeoW消息通知"
    assert plugin.plugin_version == "2.7.0"
    assert plugin.plugin_author == "XIGUA"
    assert plugin.author_url == "https://github.com/wangtao6616-gif"
    assert plugin.plugin_icon == "MeoW_A.png"
    assert plugin.plugin_config_prefix == "meowmsg_"


def test_endpoint_encodes_nickname() -> None:
    """昵称只占一个路径段，并做百分号编码。"""
    assert endpoint("https://api.chuckfang.com/", "昵称") == (
        "https://api.chuckfang.com/%E6%98%B5%E7%A7%B0"
    )
    assert endpoint("https://example.com/meow", "a b") == "https://example.com/meow/a%20b"


def test_endpoint_rejects_invalid_input() -> None:
    """非网页地址、带查询串或非法昵称都不生成推送地址。"""
    assert endpoint("ftp://example.com", "nick") == ""
    assert endpoint("https://example.com?x=1", "nick") == ""
    assert endpoint("https://example.com#x", "nick") == ""
    assert endpoint("https://example.com", "") == ""
    assert endpoint("https://example.com", "a/b") == ""
    assert endpoint("https://example.com", "..") == ""
    assert endpoint("https://example.com", "a\x00b") == ""


def test_message_type_accepts_enum_value_and_name() -> None:
    """枚举、序列化值和历史枚举名都能映射回枚举名与展示文本。"""
    member = next(iter(MessageType))
    assert message_type(member) == (member.name, member.value)
    assert message_type(member.value) == (member.name, member.value)
    assert message_type(member.name) == (member.name, member.value)
    assert message_type("不存在的类型") == ("不存在的类型", "不存在的类型")
    assert message_type(None) == ("", "")


def test_get_state_requires_enabled_and_endpoint() -> None:
    """启用且昵称有效时才就绪。"""
    plugin = _make_plugin()
    plugin._enabled = True
    plugin._endpoint = "https://api.chuckfang.com/nick"
    assert plugin.get_state() is True

    plugin._endpoint = ""
    assert plugin.get_state() is False

    plugin._endpoint = "https://api.chuckfang.com/nick"
    plugin._enabled = False
    assert plugin.get_state() is False


def test_init_plugin_normalizes_config() -> None:
    """重复初始化时把非法配置收敛为安全默认值。"""
    plugin = _make_plugin()
    plugin.stop_service = lambda: None  # type: ignore[method-assign]
    member = next(iter(MessageType))

    plugin.init_plugin(
        {
            "enabled": True,
            "server": "https://api.chuckfang.com",
            "nickname": "昵称",
            "msgtypes": [member.value],
            "render_mode": "bogus",
            "layout_mode": "weird",
            "image_priority": "unknown",
            "card_width": "999",
            "html_height": "-5",
            "icon_url": "javascript:alert(1)",
        }
    )

    assert plugin._endpoint == "https://api.chuckfang.com/%E6%98%B5%E7%A7%B0"
    assert plugin._msgtypes == frozenset({member.name})
    assert plugin._render_mode == "auto"
    assert plugin._layout_mode == "auto"
    assert plugin._image_priority == "poster"
    assert plugin._card_width == 500
    assert plugin._html_height == 0
    assert plugin._icon_url.startswith("https://")


def test_get_form_defaults() -> None:
    """配置表单返回完整的默认模型。"""
    plugin = _make_plugin()
    form, defaults = plugin.get_form()
    assert isinstance(form, list) and form
    assert defaults["enabled"] is False
    assert defaults["server"] == "https://api.chuckfang.com"
    assert defaults["msgtypes"] == []
    assert defaults["render_mode"] == "auto"
    assert defaults["card_width"] == 260
    assert defaults["html_height"] == 0


def test_get_api_routes() -> None:
    """插件 API 只暴露鉴权的历史查询、清理、撤销与发送接口。"""
    plugin = _make_plugin()
    routes = plugin.get_api()
    assert [route["path"] for route in routes] == [
        "/history",
        "/history/clear",
        "/history/clear/confirm",
        "/history/clear/cancel",
        "/send",
    ]
    assert all(route["auth"] == "bear" for route in routes)
    assert [route["methods"] for route in routes] == [
        ["GET"],
        ["POST"],
        ["POST"],
        ["POST"],
        ["POST"],
    ]


def _record(title: str) -> dict[str, Any]:
    """构造一条推送记录。"""
    return {
        "time": "2026-12-03 10:00:00",
        "category": "插件",
        "title": title,
        "mode": "左图右文",
        "ok": True,
        "detail": "OK",
    }


def _pending(*, age_seconds: float = 0, count: int = 2) -> dict[str, Any]:
    """构造一条待确认的清空请求，可指定产生时间以模拟过期。"""
    return {"ts": time.time() - age_seconds, "count": count}


def _stateful_plugin(history: list[dict[str, Any]] | None = None) -> MeoWMsg:
    """构造带内存数据存储的插件实例，便于验证清理与二次确认。"""
    plugin = _make_plugin()
    store: dict[str, object] = {"history": list(history or [])}
    plugin.get_data = lambda key: store.get(key)  # type: ignore[method-assign]
    plugin.save_data = lambda key, value: store.__setitem__(key, value) is None  # type: ignore[method-assign]
    plugin.del_data = lambda key: store.pop(key, None) is not None  # type: ignore[method-assign]
    plugin.store = store  # type: ignore[attr-defined]
    return plugin


def test_api_clear_history_only_registers_confirmation() -> None:
    """第一步只登记请求，推送记录保持不变。"""
    plugin = _stateful_plugin([_record("a"), _record("b")])

    response = plugin.api_clear_history()

    assert response.success is True
    assert "2 条" in response.message
    assert "确认" in response.message
    assert [item["title"] for item in plugin.store["history"]] == ["a", "b"]  # type: ignore[union-attr]
    pending = plugin.store["history_confirm"]
    assert isinstance(pending, dict)
    assert pending["count"] == 2
    assert pending["ts"] > 0


def test_api_clear_history_without_records_is_noop() -> None:
    """没有记录时不登记确认请求。"""
    plugin = _stateful_plugin([])

    response = plugin.api_clear_history()

    assert response.success is True
    assert "无需清理" in response.message
    assert "history_confirm" not in plugin.store


def test_api_confirm_clear_history_deletes_permanently() -> None:
    """确认后永久删除推送记录，不留下任何备份。"""
    plugin = _stateful_plugin([_record("a"), _record("b")])
    plugin.store["history_confirm"] = _pending()

    response = plugin.api_confirm_clear_history()

    assert response.success is True
    assert "永久删除" in response.message
    assert plugin.store["history"] == []
    assert "history_confirm" not in plugin.store
    assert "history_backup" not in plugin.store


def test_api_confirm_clear_history_requires_pending() -> None:
    """没有先登记确认请求时，直接确认会被拒绝。"""
    plugin = _stateful_plugin([_record("a")])

    response = plugin.api_confirm_clear_history()

    assert response.success is False
    assert "确认已失效" in response.message
    assert len(plugin.store["history"]) == 1  # type: ignore[arg-type]


def test_api_confirm_clear_history_after_expiry_fails() -> None:
    """确认请求超过有效期后失效，记录保持不动。"""
    plugin = _stateful_plugin([_record("a")])
    plugin.store["history_confirm"] = _pending(age_seconds=61)

    response = plugin.api_confirm_clear_history()

    assert response.success is False
    assert "确认已失效" in response.message
    assert "history_confirm" not in plugin.store
    assert len(plugin.store["history"]) == 1  # type: ignore[arg-type]


def test_api_cancel_clear_history_keeps_records() -> None:
    """取消确认后记录保持不变。"""
    plugin = _stateful_plugin([_record("a")])
    plugin.store["history_confirm"] = _pending()

    response = plugin.api_cancel_clear_history()

    assert response.success is True
    assert "已取消" in response.message
    assert "history_confirm" not in plugin.store
    assert len(plugin.store["history"]) == 1  # type: ignore[arg-type]


def test_get_page_shows_confirmation_after_first_click() -> None:
    """登记确认后详情页给出永久删除入口，不再显示第一步按钮。"""
    plugin = _make_plugin()
    data = {
        "stats": {"success": 3, "failed": 0, "last_time": "2026-12-03 10:00:00"},
        "history": [_record("a")],
        "history_confirm": _pending(),
    }
    plugin.get_data = lambda key: data.get(key)  # type: ignore[method-assign]

    text = json.dumps(plugin.get_page(), ensure_ascii=False)

    assert "确认永久删除" in text
    assert "删除后无法恢复" in text
    assert '"/plugin/MeoWMsg/history/clear/confirm"' in text
    assert '"/plugin/MeoWMsg/history/clear/cancel"' in text
    assert "清空记录" not in text


def test_get_page_clear_action_requires_confirmation() -> None:
    """未登记时详情页只提供第一步「清空记录」按钮。"""
    plugin = _make_plugin()
    data = {
        "stats": {"success": 3, "failed": 0, "last_time": "2026-12-03 10:00:00"},
        "history": [_record("a")],
    }
    plugin.get_data = lambda key: data.get(key)  # type: ignore[method-assign]

    text = json.dumps(plugin.get_page(), ensure_ascii=False)

    assert "清空记录" in text
    assert "确认永久删除" not in text
    # 详情页由 PageRender 渲染，只执行 nodes 上的 events 映射，不会执行 onclick 字符串
    assert "onclick" not in text
    assert '"events"' in text
    assert '"/plugin/MeoWMsg/history/clear"' in text


def test_get_page_hides_clear_action_when_empty() -> None:
    """历史为空且没有待确认请求时，页面不提供清空入口。"""
    plugin = _make_plugin()
    data = {
        "stats": {"success": 3, "failed": 0, "last_time": "2026-12-03 10:00:00"},
        "history": [],
    }
    plugin.get_data = lambda key: data.get(key)  # type: ignore[method-assign]

    text = json.dumps(plugin.get_page(), ensure_ascii=False)

    assert "暂无推送记录" in text
    assert "清空记录" not in text
    assert "确认永久删除" not in text


def test_extensions_disabled_while_not_ready() -> None:
    """插件未就绪时不注册工作流动作和智能体工具。"""
    plugin = _make_plugin()
    plugin._enabled = False
    plugin._endpoint = ""
    assert plugin.get_actions() == []
    assert plugin.get_agent_tools() == []


def test_notice_payload_tiers() -> None:
    """完整卡片、极简保图卡片与纯文本摘要分别返回对应参数。"""
    notice = Notice(
        title="电影已入库",
        text="正文",
        html="<div>正文</div>",
        html_height=320,
        url="https://example.com/detail",
        category="资源下载分类超长文本示例",
        mini_html="<div>极简</div>",
        mini_height=180,
    )

    body, params = notice.payload()
    assert body["title"] == "电影已入库"
    assert body["msg"] == "<div>正文</div>"
    assert body["category"] == "资源下载分类超长文本"
    assert params == {"msgType": "html", "htmlHeight": 320}

    body, params = notice.payload(tier="mini_html")
    assert body["msg"] == "<div>极简</div>"
    assert params == {"msgType": "html", "htmlHeight": 180}

    body, params = notice.payload(tier="compact")
    assert body["msg"].endswith("（此通知为摘要）")
    assert params == {}


def test_build_notice_text_only() -> None:
    """纯文本通知走原生模式，不生成 HTML 卡片。"""
    notice = build_notice({"title": "站点签到", "text": "签到成功"}, "其它")
    assert notice is not None
    assert notice.layout == "text"
    assert notice.html == ""
    body, params = notice.payload()
    assert params == {}
    assert "签到成功" in body["msg"]


def test_build_notice_landscape_card(monkeypatch) -> None:
    """宽图按真实比例生成上图下文卡片，并保留极简保图降级。"""
    monkeypatch.setattr(
        "app.plugins.meowmsg.notice.probe_image_ratio",
        lambda url, hint="": 1.6,
    )
    notice = build_notice(
        {
            "title": "电影已入库",
            "text": "已整理到媒体库",
            "poster": "https://image.tmdb.org/t/p/original/poster.jpg",
        },
        "入库通知",
        render_mode="auto",
        layout_mode="auto",
    )
    assert notice is not None
    assert notice.layout == "landscape"
    assert notice.html
    assert notice.mini_html
    body, params = notice.payload()
    assert params["msgType"] == "html"
    assert params["htmlHeight"] > 0


def test_build_notice_portrait_card(monkeypatch) -> None:
    """竖图按真实比例生成左图右文卡片。"""
    monkeypatch.setattr(
        "app.plugins.meowmsg.notice.probe_image_ratio",
        lambda url, hint="": 0.66,
    )
    notice = build_notice(
        {
            "title": "电影已入库",
            "text": "已整理到媒体库",
            "poster": "https://image.tmdb.org/t/p/original/poster.jpg",
        },
        "入库通知",
    )
    assert notice is not None
    assert notice.layout == "portrait"
    assert notice.mode_label == "左图右文"


def test_parse_image_dimensions() -> None:
    """文件头解析能取到 PNG 与 GIF 的真实宽高。"""
    assert parse_image_dimensions(_png_header(1000, 1500)) == (1000, 1500)
    gif = b"GIF89a" + (640).to_bytes(2, "little") + (480).to_bytes(2, "little")
    assert parse_image_dimensions(gif) == (640, 480)
    assert parse_image_dimensions(b"not-an-image") is None


def test_post_reports_business_status() -> None:
    """业务码与 data 同时为 200/True 时才算发送成功。"""
    from unittest.mock import MagicMock, patch

    notice = Notice(title="t", text="x", html="", html_height=0, url="", category="")

    with patch("app.plugins.meowmsg.RequestUtils") as mock_request:
        response = MagicMock()
        response.status_code = 200
        response.json.return_value = {"status": 200, "data": True}
        mock_request.return_value.post_res.return_value = response
        assert MeoWMsg._post("https://api.chuckfang.com/nick", notice) == (200, True, "OK")

    with patch("app.plugins.meowmsg.RequestUtils") as mock_request:
        response = MagicMock()
        response.status_code = 200
        response.json.return_value = {"status": 404, "data": False}
        mock_request.return_value.post_res.return_value = response
        code, ok, detail = MeoWMsg._post("https://api.chuckfang.com/nick", notice)
        assert code == 404
        assert ok is False
        assert "昵称" in detail
