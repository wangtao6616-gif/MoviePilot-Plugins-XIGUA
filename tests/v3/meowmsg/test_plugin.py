"""MeoW 消息通知插件测试。"""

import asyncio
import json
import re
import time
from collections.abc import Iterator
from datetime import datetime
from typing import Any
from unittest.mock import MagicMock, Mock, patch

import pytest
from app.plugins.meowmsg import (
    MeoWMsg,
    MeoWSendRequest,
    dashboard,
    endpoint,
    message_type,
)
from app.plugins.meowmsg.notice import (
    Notice,
    build_notice,
    parse_image_dimensions,
)
from app.schemas.message import Message
from app.schemas.types import EventType, MessageType
from app.schemas.workflow import ActionContext
from app.sdk.events import Event
from app.sdk.plugin import PluginChain


def _make_plugin() -> MeoWMsg:
    """构造不依赖宿主生命周期的插件实例。"""
    plugin = object.__new__(MeoWMsg)
    plugin.systemconfig = {}
    return plugin


def _png_header(width: int, height: int) -> bytes:
    """拼一段最小的 PNG 文件头，用于验证尺寸解析。"""
    return b"\x89PNG\r\n\x1a\n" + b"\x00\x00\x00\rIHDR" + width.to_bytes(4, "big") + height.to_bytes(4, "big")


def test_plugin_metadata() -> None:
    """插件元数据应与市场索引保持一致。"""
    plugin = _make_plugin()
    assert plugin.plugin_name == "MeoW消息通知"
    assert plugin.plugin_version == "2.14.0"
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
    assert defaults["rich_width"] == 89
    assert defaults["body_font_size"] == 11
    field = next(
        field["props"] for row in form[0]["content"] for col in row["content"] for field in col["content"]
        if field.get("props", {}).get("model") == "body_font_size"
    )
    assert (field["type"], field["min"], field["max"], field["step"]) == ("number", 9, 20, 1)
    assert defaults["html_height"] == 0


def test_font_size_normalizes_on_reload() -> None:
    """旧配置、数字字符串、越界值与清空输入均可重新加载。"""
    plugin = _make_plugin()
    for config, expected in (
        ({}, 11), ({"body_font_size": "16"}, 16), ({"body_font_size": 7}, 9),
        ({"body_font_size": 30}, 20), ({"body_font_size": "invalid"}, 11), ({"body_font_size": ""}, 11),
    ):
        plugin.init_plugin(config)
        assert plugin._body_font_size == expected


def test_rich_width_setting_survives_reload_and_only_changes_rich_messages() -> None:
    plugin = _make_plugin()
    for value, expected in ((None, 89), ("", 89), ("95", 95), (-1, 70), (110, 100), ("bad", 89)):
        plugin.init_plugin({"rich_width": value})
        assert plugin._rich_width == expected
    classic = {"title": "普通通知", "text": "普通正文"}
    assert build_notice(classic, "", render_mode="html", rich_width=75).html == (
        build_notice(classic, "", render_mode="html", rich_width=100).html
    )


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
    stats = {"success": 2, "failed": 1, "last_time": "2026-12-03 10:00:00"}
    plugin.store["stats"] = stats.copy()

    response = plugin.api_clear_history()

    assert response.success is True
    assert "2 条" in response.message
    assert "确认" in response.message
    assert [item["title"] for item in plugin.store["history"]] == ["a", "b"]  # type: ignore[union-attr]
    assert plugin.store["stats"] == stats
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
    """确认后永久删除推送记录并重置统计。"""
    plugin = _stateful_plugin([_record("a"), _record("b")])
    plugin.store["stats"] = {"success": 30, "failed": 3, "last_time": "2026-12-03 10:00:00"}
    plugin.store["history_confirm"] = _pending()

    response = plugin.api_confirm_clear_history()

    assert response.success is True
    assert "永久删除" in response.message
    data = plugin.api_history().data
    assert data["history"] == []
    assert data["stats"] == {"success": 0, "failed": 0, "last_time": "-"}
    assert "history_confirm" not in plugin.store
    assert "history_backup" not in plugin.store


def test_api_confirm_clear_history_can_retry_after_stats_delete_fails(monkeypatch) -> None:
    """清理统计失败时保留确认请求，重试可完成清理。"""
    plugin = _stateful_plugin([_record("a")])
    plugin.store["stats"] = {"success": 1, "failed": 0, "last_time": "2026-12-03 10:00:00"}
    assert plugin.api_clear_history().success is True
    delete = plugin.del_data

    def fail_stats_delete(key):
        if key == "stats":
            raise RuntimeError("写入失败")
        return delete(key)

    with monkeypatch.context() as patch:
        patch.setattr(plugin, "del_data", fail_stats_delete)
        with pytest.raises(RuntimeError, match="写入失败"):
            plugin.api_confirm_clear_history()

    assert "history_confirm" in plugin.store
    assert plugin.api_confirm_clear_history().success is True
    assert plugin.api_history().data["stats"]["success"] == 0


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
    """取消确认后记录和统计保持不变。"""
    plugin = _stateful_plugin([_record("a")])
    stats = {"success": 26, "failed": 1, "last_time": "2026-12-03 10:00:00"}
    plugin.store["stats"] = stats.copy()
    plugin.store["history_confirm"] = _pending()

    response = plugin.api_cancel_clear_history()

    assert response.success is True
    assert "已取消" in response.message
    assert "history_confirm" not in plugin.store
    assert len(plugin.store["history"]) == 1  # type: ignore[arg-type]
    assert plugin.store["stats"] == stats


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
    assert "重置统计" in text
    assert "操作后无法恢复" in text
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


def test_clear_history_can_reset_stats_left_by_old_version() -> None:
    """旧版已清空列表时，仍可通过详情页清掉残留的统计。"""
    plugin = _stateful_plugin()
    plugin.store["stats"] = {"success": 26, "failed": 0, "last_time": "2026-12-03 10:00:00"}

    page = json.dumps(plugin.get_page(), ensure_ascii=False)
    assert "26 / 0" in page
    assert "暂无推送记录" in page
    assert '"/plugin/MeoWMsg/history/clear"' in page

    assert plugin.api_clear_history().success is True
    assert plugin.api_history().data["stats"]["success"] == 26
    assert "确认重置成功 / 失败统计？" in json.dumps(plugin.get_page(), ensure_ascii=False)
    assert plugin.api_confirm_clear_history().success is True

    page = json.dumps(plugin.get_page(), ensure_ascii=False)
    assert "0 / 0" in page
    assert "最近更新 -" in page
    assert "清空记录" not in page
    assert plugin.get_dashboard("overview")[1]["subtitle"] == "成功 0 · 失败 0"

    notice = Notice(title="新通知", text="正文", html="", html_height=0, url="", category="插件")
    plugin._record_delivery(notice, True, "OK")
    data = plugin.api_history().data
    assert data["stats"] == {"success": 1, "failed": 0, "last_time": data["history"][0]["time"]}
    assert [item["title"] for item in data["history"]] == ["新通知"]


def test_get_page_hides_clear_action_when_empty() -> None:
    """历史和统计均为空时，页面不提供清空入口。"""
    plugin = _stateful_plugin()

    text = json.dumps(plugin.get_page(), ensure_ascii=False)

    assert "暂无推送记录" in text
    assert "清空记录" not in text
    assert "确认永久删除" not in text


def _dashboard_nodes(elements: list[dict]) -> Iterator[dict]:
    for element in elements:
        yield element
        yield from _dashboard_nodes(element.get("content", []))


def test_dashboard_overview_empty_and_layout_contract() -> None:
    plugin = _stateful_plugin()
    assert plugin.get_dashboard_meta() == []
    assert plugin.get_dashboard("unknown") is None
    cols, attrs, elements = plugin.get_dashboard("")
    assert cols == {"cols": 12, "md": 6}
    assert attrs == {
        "title": "MeoW 消息通知", "subtitle": "成功 0 · 失败 0",
        "border": False, "refresh": 30,
    }
    assert plugin.get_dashboard()[1] == attrs
    style, card, _ = elements
    assert style["component"] == "style"
    assert {"meow-dash", "dashboard-grid-fill", "dashboard-work-card"} <= set(card["props"]["class"].split())
    nodes = list(_dashboard_nodes([card]))
    assert any("data-layout-size-source" in node.get("props", {}) for node in nodes)
    assert {"未就绪", "暂无推送记录", "开启「保存后发送图文测试」可验证推送。"} <= {
        node.get("text") for node in nodes
    }
    assert any(node.get("props", {}).get("href") == "#/plugins?tab=installed&id=MeoWMsg" for node in nodes)
    for rule in (
        ".dashboard-grid-content-measure", ".is-measuring-content", "block-size: auto !important",
        ".is-manual-height .meow-dash", "max-block-size: 360px", "max-block-size: none",
        "overflow-y: auto", "overscroll-behavior: contain", "font-variant-numeric: tabular-nums",
        "container: meow-card / inline-size", ":popover-open",
        "@container meow-card (min-width: 310px)", "@container meow-card (min-width: 460px)",
        "@container meow-card (460px <= width < 680px)", "@container meow-card (min-width: 680px)",
        '"icon title title status" "icon meta time status"',
        ".meow-pop-dismiss", "pointer-events: auto", ".meow-btn-primary:hover { box-shadow:",
    ):
        assert rule in style["text"]
    plugin.init_plugin({"enabled": True, "nickname": "meow"})
    assert plugin.get_dashboard_meta()[0]["key"] == "overview"
    assert any(node.get("text") == "运行中" for node in _dashboard_nodes(plugin.get_dashboard()[2]))


def test_dashboard_history_marks_card_formats_and_escapes_dynamic_text() -> None:
    unsafe_title = "<script>通知标题</script>"
    unsafe_category = "<b>订阅</b>"
    unsafe_detail = "<detail>服务端拒绝</detail>\n服务器返回失败"
    unsafe_nickname = "<i>喵呜"
    delivered = {**_record("下载完成"), "category": "下载通知", "mode": "摘要纯文本"}
    failed = {
        **_record(unsafe_title), "category": unsafe_category, "ok": False,
        "height": 240, "detail": unsafe_detail,
    }
    plugin = _stateful_plugin([delivered, failed])
    plugin.init_plugin({
        "enabled": True, "server": "https://meow.example:8443/api", "nickname": unsafe_nickname,
        "render_mode": "html", "layout_mode": "portrait", "card_width": 300, "body_font_size": 14,
    })
    _, _, elements = plugin.get_dashboard()
    _, card, popover = elements
    nodes = list(_dashboard_nodes(elements))
    assert all(node["component"] not in {"template", "VList", "VListItem"} for node in nodes)
    assert all("events" not in node and "html" not in node and "v-slot:append" not in node.get("props", {})
               for node in nodes)
    props_text = json.dumps([node.get("props", {}) for node in nodes], ensure_ascii=False)
    texts = [node.get("text", "") for node in nodes]
    for value in (unsafe_title, unsafe_category, unsafe_detail):
        assert any(value in text for text in texts)
        assert value not in props_text
    assert "meow.example · 已绑定昵称" in texts
    assert unsafe_nickname not in json.dumps(elements, ensure_ascii=False)
    assert unsafe_nickname not in json.dumps(plugin.get_page(), ensure_ascii=False)
    assert "强制卡片 · 宽度 300vp · 字号 14px" in texts
    assert "强制左图右文 · 14px" in texts

    details, = (node for node in _dashboard_nodes([card]) if node["component"] == "details")
    assert details["content"][0]["component"] == "summary"
    assert "dashboard-grid-no-drag" in details["content"][0]["props"]["class"]
    assert details["content"][1]["text"] == unsafe_detail
    assert details["content"][1]["content"][0]["text"] == f"{failed['time']} · 左图右文 (240px)"
    controls = [node["content"] for node in _dashboard_nodes([card])
                if node.get("props", {}).get("class") == "meow-item-status"]
    assert [[child["component"] for child in status] for status in controls] == [["span"], ["span", "VIcon"]]
    assert any(node.get("props", {}).get("icon") == "mdi-download-circle-outline" for node in nodes)
    assert any(node.get("props", {}).get("icon") == "mdi-bookmark-check-outline" for node in nodes)

    pop_rows = [node for node in _dashboard_nodes([popover]) if "data-ok" in node.get("props", {})]
    assert [(row["props"]["data-ok"], row["props"]["data-html"]) for row in pop_rows] == [("1", "0"), ("0", "1")]
    assert pop_rows[1]["content"][1]["text"] == unsafe_detail
    assert "没有符合条件的记录" in texts


def test_dashboard_metrics_use_two_text_nodes_and_limit_history(monkeypatch) -> None:
    class FixedDateTime(datetime):
        @classmethod
        def now(cls):
            return cls(2026, 12, 4, 11, 0)

    monkeypatch.setattr(dashboard, "datetime", FixedDateTime)
    history = [
        {
            **_record(f"记录 {index}"), "time": "2026-12-04 10:00:00",
            "mode": "左图右文" if index % 2 else "纯文本",
        }
        for index in range(31)
    ]
    plugin = _stateful_plugin(history)
    plugin.store["stats"] = {"success": 32, "failed": 8, "last_time": history[0]["time"]}
    plugin.init_plugin({"render_mode": "text"})
    _, _, (_, card, popover) = plugin.get_dashboard()
    metrics = [node["content"] for node in _dashboard_nodes([card])
               if "meow-kpi" in node.get("props", {}).get("class", "").split()]
    assert all(len(pair) == 2 and all("text" in node and "content" not in node for node in pair) for pair in metrics)
    assert [[node["text"] for node in pair] for pair in metrics] == [
        ["今日 / 累计", "30+ / 40"], ["受理率", "80.0% (8败)"], ["当前版式", "始终纯文本"], ["图文占比", "50%"],
    ]
    assert any(node.get("text") == "始终纯文本" for node in _dashboard_nodes([popover]))
    feed_titles = [node["text"] for node in _dashboard_nodes([card])
                   if node.get("props", {}).get("class") == "meow-item-title"]
    pop_titles = [node["text"] for node in _dashboard_nodes([popover])
                  if node.get("props", {}).get("class") == "meow-item-title"]
    assert feed_titles == [f"记录 {index}" for index in range(15)]
    assert pop_titles == [f"记录 {index}" for index in range(30)]


def test_widget_uses_real_recent_notices_and_shared_metrics() -> None:
    history = [
        _record("「星际穿越」已入库"),
        {**_record("「沙丘」下载失败"), "category": "下载通知", "ok": False, "detail": "接口返回限制"},
        _record("「流浪地球」订阅成功"),
        {**_record("剧集目录整理完成"), "mode": "纯文本"},
        _record("更早的通知"),
    ]
    plugin = _stateful_plugin(history)
    plugin.store["stats"] = {"success": 4, "failed": 1, "last_time": history[0]["time"]}
    assert plugin.get_widgets() == []
    assert plugin.get_widget_data() is None
    plugin.init_plugin({"enabled": True, "nickname": "绑定的昵称"})
    entry, = plugin.get_widgets()
    assert entry["key"] == plugin.get_dashboard_meta()[0]["key"] == "overview"
    assert entry["kind"] == "metrics"
    assert plugin.get_widget_data("unknown") is None

    widget = plugin.get_widget_data("overview")
    assert widget["kind"] == "metrics"
    assert plugin.get_widget_data("") == widget
    _, attrs, (_, card, _) = plugin.get_dashboard()
    assert widget["title"] == attrs["title"]
    assert widget["subtitle"] == attrs["subtitle"]
    widget_metrics = [(metric["label"], metric["value"]) for metric in widget["metrics"]]
    assert widget_metrics == [
        tuple(child["text"] for child in node["content"]) for node in _dashboard_nodes([card])
        if "meow-kpi" in node.get("props", {}).get("class", "").split()
    ]
    assert widget["metrics"][1]["tone"] == "warning"
    assert [item["title"] for item in widget["items"]] == [item["title"] for item in history[:4]]
    assert widget["items"][1] == {
        "id": "notice-1", "title": "「沙丘」下载失败", "subtitle": "下载通知", "trailing": "失败",
    }
    assert all("detail" not in item for item in widget["items"])
    plugin.store["history"] = []
    assert plugin.get_widget_data()["items"] == []


def test_dashboard_popover_targets_and_filters_survive_refresh_and_isolate_instances() -> None:
    plugin = _stateful_plugin([_record("图文推送")])
    clone = _stateful_plugin([_record("分身推送")])

    def render(instance: MeoWMsg) -> tuple[set[str], str]:
        _, _, elements = instance.get_dashboard()
        nodes = list(_dashboard_nodes(elements))
        popover = elements[-1]["props"]
        assert popover["popover"] == "auto" and popover["role"] == "dialog"
        props = [node.get("props", {}) for node in nodes]
        render_ids = {attributes["id"] for attributes in props if "id" in attributes}
        assert popover["aria-labelledby"] in render_ids
        targets = [(attrs["popovertarget"], attrs["popovertargetaction"]) for attrs in props if "popovertarget" in attrs]
        assert targets == [(popover["id"], "show"), (popover["id"], "hide"), (popover["id"], "hide")]
        dismiss, = (node for node in nodes if "meow-pop-dismiss" in node.get("props", {}).get("class", "").split())
        assert dismiss["component"] == "button"
        assert dismiss["props"]["tabindex"] == -1
        radios = [node["props"] for node in nodes if node["component"] == "input"]
        assert [radio["value"] for radio in radios if radio["checked"]] == ["all"]
        group, = {radio["name"] for radio in radios}
        assert {node["props"]["for"] for node in nodes if node["component"] == "label"} == {
            radio["id"] for radio in radios
        }
        return render_ids, group

    ids, group = render(plugin)
    plugin.store["history"] = []
    assert render(plugin) == (ids, group)
    plugin.store["history"] = [_record("下一条推送")]
    assert render(plugin) == (ids, group)
    clone_ids, clone_group = render(clone)
    assert ids.isdisjoint(clone_ids)
    assert clone_group != group


@pytest.mark.parametrize(("stamp", "expected"), [
    ("2026-12-04 11:59:01", "刚刚"),
    ("2026-12-04 12:00:59", "刚刚"),
    ("2026-12-04 12:01:00", "12-04 12:01"),
    ("2026-12-04 11:59:00", "1分钟前"),
    ("2026-12-04 10:00:00", "2小时前"),
    ("2026-12-03 09:00:00", "昨天 09:00"),
    ("2026-12-02 09:00:00", "12-02 09:00"),
    ("2025-12-02 09:00:00", "2025-12-02"),
    ("旧记录时间", "旧记录时间"),
])
def test_dashboard_relative_time(stamp: str, expected: str) -> None:
    assert dashboard._relative_time(stamp, datetime(2026, 12, 4, 12)) == expected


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


@pytest.mark.parametrize(("layout", "ratio"), [("portrait", 2 / 3), ("landscape", 1.6)])
def test_delivery_uses_saved_font_on_full_and_mini_retry(monkeypatch, layout, ratio) -> None:
    """从推送入口检查表单字号、宽度校准、413 保图重试和固定高度。"""
    plugin = _make_plugin()
    plugin.init_plugin({"enabled": True, "nickname": "test", "body_font_size": "15",
                        "card_width": 300, "html_height": 240})
    monkeypatch.setattr("app.plugins.meowmsg.notice.probe_image_ratio", lambda *args, **kwargs: ratio)
    monkeypatch.setattr(plugin, "_record_delivery", lambda *args, **kwargs: None)
    tiers = []

    def post(url, notice, *, tier):
        assert notice.layout == layout
        payload, params = notice.payload(tier=tier)
        assert "html{font-size:1vw}" in payload["msg"]
        assert "font:5rem/" in payload["msg"]  # 校准宽度 300 px 时，5 rem = 15 px
        assert params == {"msgType": "html", "htmlHeight": 240}
        tiers.append(tier)
        return (413, False, "过长") if tier == "full" else (200, True, "OK")

    monkeypatch.setattr(plugin, "_post", post)
    assert plugin._deliver({"text": "整理完成", "poster": "https://example.com/poster.jpg"}, "入库").success
    assert tiers == ["full", "mini_html"]


def test_portrait_aligns_short_copy_and_flows_long_copy(monkeypatch) -> None:
    """由短到长的正文应保留海报比例，并能从窄栏恢复整行排版。"""
    monkeypatch.setattr("app.plugins.meowmsg.notice.probe_image_ratio", lambda *args, **kwargs: 2 / 3)
    data = {"poster": "https://example.com/p.jpg", "text": "类型：科幻电影"}
    short = build_notice(data, "入库")
    five_lines = build_notice({**data, "text": "类型：科幻\n用户：小明\n年份：2026\n语言：中文\n状态：已入库"}, "入库")
    long_url = "https://www.themoviedb.org/movie/1003596"
    details = f"类型：欧美电影\n用户：luyiming\n链接：{long_url}\n参演：" + "演员甲、演员乙、" * 8
    regular = build_notice({**data, "text": details}, "入库")
    large = build_notice({**data, "text": details}, "入库", body_font_size=20)
    assert short and five_lines and regular and large

    assert "align-items:center" in short.html
    poster_height = re.search(r"\.p\{width:[\d.]+rem;height:([\d.]+)rem", five_lines.html)
    assert float(poster_height[1]) * 260 / 100 == pytest.approx(5 * 11 * 1.45, abs=0.1)
    assert "float:left" in regular.html and "overflow-wrap:anywhere" in regular.html
    assert long_url in regular.html and details in regular.html
    for notice in (short, regular, large):
        width, height = re.search(r"\.p\{width:([\d.]+)rem;height:([\d.]+)rem", notice.html).groups()
        assert float(width) / float(height) == pytest.approx(2 / 3, abs=0.001)
    assert short.html_height < regular.html_height < large.html_height
    assert regular.mini_height < large.mini_height
    assert regular.html.split("<style>")[0] == large.html.split("<style>")[0]


def test_font_for_text_without_poster() -> None:
    """无图的强制 HTML 使用同一字号，原生通知仍发送纯文本。"""
    data = {"title": "签到", "text": "签到结果\n" + "成功 " * 50}
    small = build_notice(data, "签到", render_mode="html", body_font_size=9, card_width=200)
    large = build_notice(data, "签到", render_mode="html", body_font_size=20, card_width=200)
    native = build_notice(data, "签到", body_font_size=20)
    assert small and large and native
    assert "font:4.5rem/" in small.html and "font:10rem/" in large.html
    assert small.html_height < large.html_height
    payload, params = native.payload()
    assert params == {} and payload["msg"] == data["text"].strip()


def test_short_dual_image_reserves_height_for_the_main_view(monkeypatch) -> None:
    """短通知的主图和切换按钮决定高度，副图适配已分配的空间。"""
    monkeypatch.setattr(
        "app.plugins.meowmsg.notice.probe_image_ratio",
        lambda url, *, hint="": 16 / 9 if hint == "backdrop" else 2 / 3,
    )
    data = {
        "title": "电视剧已入库",
        "text": "电视剧 · 综艺 · 9.0分\n2160p · 2个文件 · 484.0B",
        "poster": "https://example.com/p.jpg",
    }
    first = build_notice(data, "入库")
    dual_data = {**data, "backdrop": "https://example.com/b.jpg"}
    dual = build_notice(dual_data, "入库")
    wide = build_notice(dual_data, "入库", card_width=320)
    assert first and dual and wide
    assert dual.layout == "portrait"
    assert dual.html_height == 119
    assert 30 <= dual.html_height - first.html_height <= 32
    assert "切换配图" in dual.html and "↩ 返回" in dual.html
    assert "max-height:calc(100vh - 14rem);object-fit:contain" in dual.html
    assert "html{font-size:1vw}" in dual.html and "html{font-size:1vw}" in wide.html
    assert wide.html_height > dual.html_height


def test_short_notice_keeps_readable_scale_in_a_wide_webview(monkeypatch) -> None:
    """页面按显示宽度缩放后，海报和字号仍接近正常卡片尺寸。"""
    monkeypatch.setattr("app.plugins.meowmsg.notice.probe_image_ratio", lambda *args, **kwargs: 2 / 3)
    notice = build_notice({
        "title": "Doctor X: 白色黑手党时代 (2026) S01 E01-E12 已入库",
        "text": "电视剧 · 日韩剧 · 8.5分\nWEB-DL 1080p · 12个文件 · 2.38K",
        "poster": "https://example.com/p.jpg",
        "backdrop": "https://example.com/b.jpg",
    }, "入库")
    assert notice
    root = re.search(r"html\{font-size:([\d.]+)vw\}", notice.html)
    poster = re.search(
        r"\.p\{width:[\d.]+rem;height:([\d.]+)rem;"
        r"max-height:max\(12rem,100vh - ([\d.]+)rem\)",
        notice.html,
    )
    font = re.search(r"\.c\{font:([\d.]+)rem/", notice.html)
    assert root and poster and font

    for screen_width, picture_height, font_size in ((289, 75, 12.2), (360, 70, 15.2)):
        for layout_width in (screen_width, 980):
            zoom = screen_width / layout_width
            rem = float(root[1]) * layout_width / 100
            reserved = float(poster[2]) * rem
            height_limit = max(12 * rem, notice.html_height / zoom - reserved)
            picture = min(float(poster[1]) * rem, height_limit)
            assert (picture + reserved) * zoom <= notice.html_height + 0.01
            assert picture * zoom == pytest.approx(picture_height, abs=1)
            assert float(font[1]) * rem * zoom == pytest.approx(font_size, abs=0.1)


def test_card_height_accounts_for_wrapped_action_labels() -> None:
    """能排在同一行的短按钮共享高度，长按钮换行后会留出空间。"""
    def build(labels: list[str]) -> Notice:
        buttons = [{"text": label, "url": f"https://example.com/{i}"} for i, label in enumerate(labels)]
        notice = build_notice({"text": "任务已完成", "buttons": [buttons]}, "工作流")
        assert notice
        return notice

    single = build(["详情"])
    three_short = build(["详情", "播放", "目录"])
    wrapped = build(["查看全部历史通知与执行结果", "查看完整任务配置和媒体目录"])
    assert single.html_height == three_short.html_height < wrapped.html_height


def test_dual_image_with_chinese_copy_keeps_switch_and_escapes_preview(monkeypatch) -> None:
    """中文字数按 MeoW 的 UTF-16 单元计，锁屏预览中的尖括号会作为文案显示。"""
    monkeypatch.setattr("app.plugins.meowmsg.notice.probe_image_ratio", lambda *args, **kwargs: 2 / 3)
    notice = build_notice({
        "text": "<片名> " + "春夏秋冬" * 18,
        "poster": "https://example.com/p.jpg",
        "backdrop": "https://example.com/b.jpg",
    }, "入库")
    assert notice
    assert "id=w" in notice.html and "https://example.com/b.jpg" in notice.html
    assert notice.html.startswith("&lt;片名&gt;") and "<片名>" not in notice.html
    assert len(notice.html.encode("utf-16-le")) // 2 <= 1450 < len(notice.html.encode("utf-8"))


def test_parse_image_dimensions() -> None:
    """文件头解析能取到 PNG 与 GIF 的真实宽高。"""
    assert parse_image_dimensions(_png_header(1000, 1500)) == (1000, 1500)
    gif = b"GIF89a" + (640).to_bytes(2, "little") + (480).to_bytes(2, "little")
    assert parse_image_dimensions(gif) == (640, 480)
    assert parse_image_dimensions(b"not-an-image") is None


def test_post_reports_business_status() -> None:
    """业务码与 data 同时为 200/True 时才算发送成功。"""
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


def test_event_filters_untyped_and_private_notices(monkeypatch) -> None:
    plugin = _make_plugin()
    config = {"enabled": True, "nickname": "nick", "msgtypes": ["Download"]}
    plugin.init_plugin(config)
    deliver = Mock()
    monkeypatch.setattr(plugin, "_deliver", deliver)

    def send(data):
        plugin.send(Event(EventType.NoticeMessage, data))

    send({"title": "无类型"})
    send({"message": Message(title="定向", userid=0, mtype=MessageType.Download)})
    deliver.assert_not_called()
    send({"title": "已下载", "type": MessageType.Download})
    assert deliver.call_args.args[1] == MessageType.Download.value

    plugin.init_plugin({**config, "include_directed": True, "msgtypes": ["插件"]})
    deliver.reset_mock()
    send({"title": "私聊", "private_delivery": True})
    send({"message": Message(title="私聊", private_delivery=True)})
    send({"title": "其它类型", "type": MessageType.Download})
    send({"title": "显式其它", "type": MessageType.Other})
    send({"message": Message(title="指定用户", userid=7)})
    deliver.assert_not_called()
    send({"message": Message(title="无类型")})
    assert deliver.call_args.args[1] == "插件"
    plugin.init_plugin({**config, "msgtypes": ["其它"]})
    deliver.reset_mock()
    send({"title": "无类型"})
    deliver.assert_not_called()
    send({"title": "显式其它", "type": MessageType.Other})
    assert deliver.call_args.args[1] == "其它"


@pytest.mark.parametrize("wrapped", [False, True])
def test_rich_notice_event_preserves_template_and_query_params(wrapped):
    plugin = _stateful_plugin()
    plugin.init_plugin({"enabled": True, "nickname": "nick", "html_height": 238})
    message = Message(title="入库", text="锁屏", rich_message="<b>电影</b>", rich_message_format="html",
                      mtype=MessageType.Organize)
    data = {"message": message} if wrapped else {**message.model_dump(), "type": message.mtype}
    with patch("app.plugins.meowmsg.RequestUtils") as request:
        post = request.return_value.post_res
        post.return_value = Mock(status_code=200, json=lambda: {"status": 200, "data": True})
        plugin.send(Event(EventType.NoticeMessage, data))
        post.assert_called_once()
        args = post.call_args.kwargs
        assert args["params"] == {"msgType": "html", "htmlHeight": 238}
        assert args["json"]["msg"].startswith("锁屏") and "<b>电影</b>" in args["json"]["msg"]
    history = plugin.api_history().data["history"]
    assert len(history) == 1 and history[0]["mode"] == "通知富文本" and history[0]["height"] == 238


def test_rich_mode_form_test_card_api_and_workflow(monkeypatch):
    plugin = _stateful_plugin()
    plugin.init_plugin({"enabled": True, "nickname": "nick", "render_mode": "rich", "body_font_size": 15,
                        "rich_width": "93"})
    form, _ = plugin.get_form()
    assert '"value": "rich"' in json.dumps(form)
    assert "富文本优先" in plugin.get_widget_data()["metrics"][2]["value"]
    monkeypatch.setattr("app.plugins.meowmsg.notice.probe_image_ratio", lambda *args, **kwargs: 1)
    post = Mock(return_value=(200, True, "OK"))
    monkeypatch.setattr(plugin, "_post", post)
    plugin._test_notice()
    sample = post.call_args.args[1]
    assert "<table>" in sample.html and "<code>15 px</code>" in sample.html
    assert ".c{width:93%" in sample.html and "<details>" in sample.html
    assert plugin.api_history().data["rich_width"] == 93
    assert plugin.api_send(MeoWSendRequest(text="大小：2 GB\n站点：A")).success
    assert "<th>大小</th>" in post.call_args.args[1].html
    request = MeoWSendRequest(rich_message="<mark>通知</mark>", rich_message_format="html")
    assert plugin.api_send(request).success
    assert "<mark>通知</mark>" in post.call_args.args[1].html
    context = ActionContext(content="不应附带的上一步内容")
    assert plugin.send_workflow(context, rich_message="**整理完成**")[0]
    assert "<b>整理完成</b>" in post.call_args.args[1].html and post.call_args.args[1].text == "整理完成"


def test_rich_413_retries_once_with_a_plain_summary():
    plugin = _stateful_plugin()
    plugin.init_plugin({"enabled": True, "nickname": "nick"})
    with patch("app.plugins.meowmsg.RequestUtils") as request:
        post = request.return_value.post_res
        post.side_effect = [
            Mock(status_code=200, json=lambda: {"status": 413, "data": False}),
            Mock(status_code=200, json=lambda: {"status": 200, "data": True}),
        ]
        assert plugin.api_send(MeoWSendRequest(rich_message="<p>整理完成</p>", rich_message_format="html")).success
        assert post.call_count == 2
        assert post.call_args.kwargs["params"] == {}
        assert post.call_args.kwargs["json"]["msg"] == "整理完成\n（此通知为摘要）"
    history = plugin.api_history().data["history"]
    assert len(history) == 1 and history[0]["mode"] == "摘要纯文本"


def test_clear_confirmation_does_not_erase_new_notifications_at_limit() -> None:
    plugin = _stateful_plugin([_record(str(i)) for i in range(30)])
    assert plugin.api_clear_history().success
    notice = build_notice({"title": "新通知"}, "插件")
    plugin._record_delivery(notice, True, "OK")
    result = plugin.api_confirm_clear_history()
    assert not result.success and "新推送" in result.message
    data = plugin.api_history().data
    assert len(data["history"]) == 30 and data["history"][0]["title"] == "新通知"
    assert data["stats"]["success"] == 1
    assert plugin.api_clear_history().success and plugin.api_confirm_clear_history().success


def test_day_count_survives_truncation_reload_and_midnight(monkeypatch) -> None:
    class Clock(datetime):
        day_number = 5

        @classmethod
        def now(cls):
            return cls(2026, 12, cls.day_number, 10, 0)

    monkeypatch.setattr("app.plugins.meowmsg.datetime", Clock)
    monkeypatch.setattr(dashboard, "datetime", Clock)
    plugin = _stateful_plugin([_record(str(i)) for i in range(30)])
    for item in plugin.store["history"]:
        item["time"] = "2026-12-05 10:00:00"
    plugin.store["stats"] = {"success": 39, "failed": 1, "last_time": "2026-12-05 10:00:00"}
    config = {"enabled": True, "nickname": "nick"}
    plugin.init_plugin(config)
    notice = build_notice({"title": "新通知"}, "插件")

    def metric():
        return plugin.get_widget_data()["metrics"][0]["value"]

    assert metric() == "30+ / 40"
    plugin._record_delivery(notice, True, "OK")
    assert metric() == "31+ / 41"
    Clock.day_number += 1
    assert metric() == "0 / 41"
    for _ in range(35):
        plugin._record_delivery(notice, True, "OK")
    plugin.init_plugin(config)
    assert metric() == "35 / 76"
    assert plugin.get_widget_data()["items"][0]["trailing"] == "已受理"
    assert len(plugin.api_history().data["history"]) == 30
    assert plugin.api_clear_history().success and plugin.api_confirm_clear_history().success
    assert metric() == "0 / 0"


def test_malformed_legacy_history_does_not_break_plugin_page() -> None:
    plugin = _stateful_plugin([_record("下载")])
    plugin.store["history"].insert(0, None)
    plugin.store["stats"] = {"success": "1", "failed": "invalid", "last_time": None}
    assert plugin.api_history().data["stats"] == {"success": 1, "failed": 0, "last_time": "-"}
    assert "下载" in json.dumps(plugin.get_page(), ensure_ascii=False)


def test_workflow_uses_images_from_one_movie_only(monkeypatch) -> None:
    plugin = _stateful_plugin()
    plugin.init_plugin({"enabled": True, "nickname": "nick"})
    ctx = ActionContext(medias=[
        {"poster_path": "https://example.com/first.jpg"},
        {"backdrop_path": "https://example.com/second.jpg"},
    ])
    monkeypatch.setattr("app.plugins.meowmsg.notice.probe_image_ratio", lambda *args, **kwargs: 2 / 3)
    post = Mock(return_value=(429, False, "限流"))
    monkeypatch.setattr(plugin, "_post", post)
    ok, same_ctx = plugin.send_workflow(ctx, text="整理任务完成")
    assert not ok and same_ctx is ctx and post.call_count == 1
    card = post.call_args.args[1].html
    assert "first.jpg" in card and "second.jpg" not in card


def test_agent_returns_reason_and_respects_disabling_after_registration(monkeypatch) -> None:
    plugin = _stateful_plugin()
    plugin.init_plugin({"enabled": True, "nickname": "nick"})
    tool_cls, = plugin.get_agent_tools()
    tool = tool_cls(session_id="session", user_id="test")
    post = Mock(return_value=(429, False, "已触发发送频率限制（业务码 429）"))
    monkeypatch.setattr(plugin, "_post", post)
    assert "429" in asyncio.run(tool.run(title="提醒", text="收到消息"))
    plugin.init_plugin({"enabled": False, "nickname": "nick"})
    assert "未启用" in asyncio.run(tool.run(title="提醒", text="收到消息"))
    post.assert_called_once()


@pytest.mark.parametrize(("http", "result", "hint", "trailing"), [
    (200, {"status": 200, "data": False, "msg": "敏感回显"}, "接收设备", "失败"),
    (200, {"status": 429, "data": False, "msg": "敏感回显"}, "业务码 429", "失败"),
    (429, None, "HTTP 429", "失败"),
    (500, {"status": 200, "data": True}, "HTTP 500", "未确认"),
    (200, {"status": 500, "data": False}, "业务码 500", "未确认"),
    (200, {"status": 200, "data": "true"}, "格式异常", "未确认"),
    (200, {"status": 413, "data": True}, "格式异常", "未确认"),
    (200, ["敏感回显"], "格式异常", "未确认"),
    (200, ValueError("敏感回显"), "格式异常", "未确认"),
    (None, TimeoutError("敏感回显"), "超时", "未确认"),
    (None, None, "无响应", "未确认"),
])
def test_api_reports_failures_without_retry_or_leaking_response(http, result, hint, trailing) -> None:
    plugin = _stateful_plugin()
    plugin.init_plugin({"enabled": True, "nickname": "secret-nickname"})
    with patch("app.plugins.meowmsg.RequestUtils") as req:
        post = req.return_value.post_res
        if http:
            post.return_value.status_code = http
            if isinstance(result, Exception):
                post.return_value.json.side_effect = result
            else:
                post.return_value.json.return_value = result
        else:
            post.return_value = None
            post.side_effect = result
        response = plugin.api_send(MeoWSendRequest(title="下载", text="通知正文"))
        post.assert_called_once()
    assert not response.success and hint in response.message
    data = plugin.api_history().data
    assert data["stats"]["failed"] == 1
    assert hint in data["history"][0]["detail"]
    assert data["history"][0]["uncertain"] is (trailing == "未确认")
    assert plugin.get_widget_data()["items"][0]["trailing"] == trailing
    for secret in ("敏感回显", "secret-nickname", "通知正文"):
        assert secret not in response.message + str(data)


@pytest.mark.parametrize("last_tier", ["mini_html", "compact"])
def test_413_records_the_final_format_and_height_once(monkeypatch, last_tier) -> None:
    plugin = _stateful_plugin()
    plugin.init_plugin({"enabled": True, "nickname": "nick"})
    monkeypatch.setattr("app.plugins.meowmsg.notice.probe_image_ratio", lambda *args, **kwargs: 2 / 3)
    too_large = Mock(status_code=200)
    too_large.json.return_value = {"status": 413, "data": False}
    success = Mock(status_code=200)
    success.json.return_value = {"status": 200, "data": True}
    with patch("app.plugins.meowmsg.RequestUtils") as req:
        post = req.return_value.post_res
        post.side_effect = [too_large, success] if last_tier == "mini_html" else [
            too_large, Mock(status_code=413), success,
        ]
        result = plugin.api_send(MeoWSendRequest(
            text="整理完成，已入库。" * 30, poster="https://example.com/cover.png",
            category="资源下载\n分类超长文本示例",
        ))
        assert result.success and "受理" in result.message
    data = plugin.api_history().data
    item, = data["history"]
    assert data["stats"]["success"] == 1 and data["stats"]["failed"] == 0
    final = post.call_args.kwargs
    assert final["allow_redirects"] is False
    assert item["category"] == final["json"]["category"] == "资源下载分类超长文本"
    if last_tier == "mini_html":
        assert post.call_count == 2 and "极简保图" in item["mode"]
        assert item["height"] == final["params"]["htmlHeight"] < post.call_args_list[0].kwargs["params"]["htmlHeight"]
    else:
        assert post.call_count == 3 and item["mode"] == "摘要纯文本"
        assert item["height"] == 0 and final["params"] == {}


def test_plain_summary_keeps_working_link_and_records_sent_title() -> None:
    plugin = _stateful_plugin()
    plugin.init_plugin({"enabled": True, "nickname": "nick"})
    link = "https://example.com/task?signature=" + "a" * 500
    with patch("app.plugins.meowmsg.RequestUtils") as req:
        post = req.return_value.post_res
        post.return_value.status_code = 200
        post.return_value.json.return_value = {"status": 200, "data": True}
        result = plugin.api_send(MeoWSendRequest(title="签到🎉" * 200, text="成功" * 2200, link=link))
        post.assert_called_once()
    assert result.success and "纯文本摘要" in result.message
    payload = post.call_args.kwargs["json"]
    assert payload["url"] == link and len(payload["msg"]) > 1000
    item, = plugin.api_history().data["history"]
    assert item["title"] == payload["title"] and item["title"].endswith("…")
    assert item["mode"] == "摘要纯文本" and item["height"] == 0


def test_accepted_send_stays_successful_if_history_save_fails(monkeypatch) -> None:
    plugin = _stateful_plugin()
    plugin.init_plugin({"enabled": True, "nickname": "nick"})
    post = Mock(return_value=(200, True, "OK"))
    monkeypatch.setattr(plugin, "_post", post)
    monkeypatch.setattr(plugin, "save_data", Mock(side_effect=RuntimeError("敏感细节")))
    result = plugin.api_send(MeoWSendRequest(text="已完成"))
    assert result.success and "记录保存失败" in result.message and "敏感细节" not in result.message
    post.assert_called_once()


def test_real_plugin_storage_persists_across_instances(monkeypatch) -> None:
    """使用宿主测试引导创建的 SQLite 库验证事件、历史读写和确认清理。"""
    # 隔离环境不启动宿主的业务链，通知监听和插件存储不依赖这条链。
    monkeypatch.setattr(PluginChain, "__init__", lambda self: None)
    plugin = MeoWMsg()
    config = {"enabled": True, "nickname": "test"}
    plugin.init_plugin(config)
    monkeypatch.setattr(plugin, "_post", Mock(return_value=(200, True, "OK")))
    plugin.send(Event(EventType.NoticeMessage, {"title": "下载成功", "type": MessageType.Download}))
    plugin.stop_service()

    reloaded = MeoWMsg()
    reloaded.init_plugin(config)
    data = reloaded.api_history().data
    assert data["stats"]["success"] == 1 and data["history"][0]["title"] == "下载成功"
    assert reloaded.get_widget_data()["metrics"][0]["value"] == "1 / 1"
    assert reloaded.api_clear_history().success and reloaded.api_confirm_clear_history().success
    assert reloaded.api_history().data["history"] == []
    assert reloaded.get_widget_data()["metrics"][0]["value"] == "0 / 0"
    reloaded.stop_service()
