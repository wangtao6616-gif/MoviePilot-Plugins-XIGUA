"""验证宿主事件的权限边界、时间预设和分身配置。"""

import asyncio
import json
from datetime import UTC, datetime
from unittest.mock import Mock, patch

import pytest
from app.plugins.meowmsg import REQUEST_EVENT, MeoWMsg
from app.plugins.meowmsg.notice import MP_ICON
from app.plugins.meowmsg.policy import in_send_window
from app.schemas.message import Message
from app.schemas.types import (
    EventType,
    MessageType,
    NotificationChannel,
    SystemConfigKey,
)
from app.sdk.events import Event

CONFIG = {"enabled": True, "nickname": "收件人", "include_directed": True}


@pytest.fixture
def plugin():
    instance = object.__new__(MeoWMsg)
    instance.systemconfig = {}
    instance.get_data = Mock(return_value=None)
    instance.init_plugin(CONFIG)
    instance._deliver = Mock()
    return instance


@pytest.mark.parametrize("restriction", [
    {"private_delivery": True}, {"delivery_kind": "reply"}, {"delivery_kind": "task_result"},
    {"delivery_kind": "authorization_receipt"}, {"delivery_kind": "unknown"},
    {"original_chat_id": "chat"}, {"original_message_id": 0}, {"force_reply": True},
    {"thread_id": "thread"}, {"channel": NotificationChannel.WebAgent},
    {"userid": 0}, {"userid": "123"}, {"username": "other-user"}, {"notification_route_scope": "user"},
])
def test_directed_option_never_forwards_protected_content(plugin, restriction):
    ordinary = {"delivery_kind": "event_notification", "private_delivery": False, "userid": None, "title": "公开"}
    for data in (restriction, {**restriction, "message": ordinary}, {**ordinary, "message": restriction}):
        plugin.send(Event(EventType.NoticeMessage, data))
    plugin._deliver.assert_not_called()


def test_channel_opt_in_and_boolean_strings(plugin):
    data = {"channel": "Telegram", "source": "实例", "title": "普通通知", "delivery_kind": "event_notification"}
    plugin.init_plugin({**CONFIG, "enabled": "false", "onlyonce": "false"})
    assert not plugin.get_state()
    plugin.init_plugin({**CONFIG, "include_directed": "false"})
    plugin.send(Event(EventType.NoticeMessage, data))
    plugin._deliver.assert_not_called()
    plugin.init_plugin({**CONFIG, "include_directed": "true"})
    plugin.send(Event(EventType.NoticeMessage, data))
    plugin._deliver.assert_called_once()


@pytest.mark.parametrize(("action", "target", "allowed"), [
    ("admin", "admin-id", True), ("all", ("admin-id", "owner-id"), True),
    ("user", "owner-id", False), ("user,admin", "owner-id", False),
    ("admin,user", "admin-id", True), ("admin,user", None, False),
])
def test_owner_routing_preserves_admin_and_broadcast_only(plugin, action, target, allowed):
    msg = Message(title="入库", mtype=MessageType.Organize, subscription_owner_identity="owner-id",
                  targets={"webpush": target} if target else None)
    with patch("app.sdk.services.ServiceConfigHelper.get_notification_switch", return_value=action):
        plugin.send(Event(EventType.NoticeMessage, msg.model_dump()))
        plugin.send(Event(EventType.NoticeMessage, {"message": msg}))
    assert plugin._deliver.call_count == (2 if allowed else 0)


def test_normal_admin_targets_are_not_personal_messages(plugin):
    plugin.init_plugin({**CONFIG, "include_directed": False})
    plugin.send(Event(EventType.NoticeMessage, {"title": "管理员", "targets": {"webpush": "admin-id"}}))
    plugin._deliver.assert_called_once()


def test_message_private_scope_survives_unwrapping(plugin):
    msg = Message(title="个人投递", mtype=MessageType.Organize)
    msg.set_notification_route_scope("user")
    plugin.send(Event(EventType.NoticeMessage, {"message": msg}))
    plugin._deliver.assert_not_called()


def test_sdk_notification_projects_to_safe_card_and_single_record():
    from app.schemas import message

    content = message.NotificationContent(
        title="站点签到", blocks=[message.NotificationBlock(title="详情", text="已更新")],
    )
    if hasattr(message, "NotificationField"):
        content.fields = [message.NotificationField("站点", "甲 & 乙")]
        content.blocks[0].collapsed = True
    payload = Message(rich_content=content, mtype=MessageType.Plugin).model_dump()
    plugin = object.__new__(MeoWMsg)
    plugin.systemconfig = {}
    plugin.init_plugin(CONFIG)
    plugin._record_delivery = Mock()
    plugin._post = Mock(return_value=(200, True, "OK"))
    plugin.send(Event(EventType.NoticeMessage, payload))
    plugin._post.assert_called_once()
    plugin._record_delivery.assert_called_once()
    card = plugin._post.call_args.args[1]
    assert card.title == "站点签到" and "已更新" in card.text
    if hasattr(message, "NotificationField"):
        assert "<td>甲 &amp; 乙</td>" in card.html and "<details>" in card.html


@pytest.mark.parametrize(("clock", "allowed"), [
    ("21:59", False), ("22:00", True), ("00:00", True), ("07:30", True),
    ("07:31", False), ("12:00", True), ("12:45", True), ("12:46", False),
])
def test_global_send_windows(clock, allowed):
    now = datetime.fromisoformat(f"2026-01-20T{clock}:59+00:00")
    assert in_send_window(None, now)
    assert in_send_window([{}, {"start": "", "end": ""}], now)
    periods = [{"start": "22:00:00", "end": "07:30:00"}, {"start": "12:00", "end": "12:45"}]
    assert in_send_window(periods, now) is allowed


def test_global_send_window_reloads_and_can_be_disabled(plugin):
    event = Event(EventType.NoticeMessage, {"title": "下载"})
    with patch("app.plugins.meowmsg.datetime") as clock:
        clock.now.return_value = datetime(2026, 1, 20, 9, 0, tzinfo=UTC)
        plugin.systemconfig[SystemConfigKey.NotificationSendTime] = {"start": "21:00", "end": "08:00"}
        plugin.send(event)
        plugin._deliver.assert_not_called()
        assert "时段外" in json.dumps(plugin.get_page(), ensure_ascii=False)
        plugin.systemconfig[SystemConfigKey.NotificationSendTime] = {"start": "09:00", "end": "10:00"}
        plugin.send(event)
        plugin._deliver.assert_called_once()
        assert "运行中" in json.dumps(plugin.get_page(), ensure_ascii=False)
        plugin.systemconfig[SystemConfigKey.NotificationSendTime] = {"start": "20:00", "end": "21:00"}
        plugin.init_plugin({**CONFIG, "follow_send_time": False})
        plugin.send(event)
    assert plugin._deliver.call_count == 2


def test_approval_reminder_is_opt_in_redacted_and_never_repeats(plugin):
    form, defaults = plugin.get_form()
    assert not defaults["notify_requests"]
    assert ('"notify_requests"' in json.dumps(form)) == (REQUEST_EVENT is not None)
    payload = dict(action="requested", status="pending", role="member", notification_id="private-id",
                   channel="Telegram", member_id="private-member", sender_id="private-sender",
                   display_name="private-name")
    event = Event(REQUEST_EVENT or EventType.NoticeMessage, payload)
    plugin.notify_request(event)
    plugin._deliver.assert_not_called()
    plugin.init_plugin({**CONFIG, "notify_requests": True})
    if REQUEST_EVENT is None:
        plugin.notify_request(event)
        plugin._deliver.assert_not_called()
        return
    from app.sdk.events import ChannelAuthorizationEventData

    for extra in ({"status": "approved"}, {"reused": True}, {"action": "update"}):
        plugin.notify_request(Event(REQUEST_EVENT, {**payload, **extra}))
    plugin._deliver.assert_not_called()
    plugin.notify_request(Event(REQUEST_EVENT, ChannelAuthorizationEventData(**payload)))
    plugin._deliver.assert_called_once()
    data, category = plugin._deliver.call_args.args
    assert category == "渠道授权" and "Telegram" in data["text"] and "private-" not in str(data)
    plugin.init_plugin({**CONFIG, "notify_requests": True, "msgtypes": ["Download"]})
    plugin.notify_request(event)
    plugin._deliver.assert_called_once()


@pytest.mark.parametrize(("icon", "custom", "expected"), [
    ("https://example.org/i.png", "", "https://example.org/i.png"),
    ("https://example.org/i.png", MP_ICON, "https://example.org/i.png"),
    ("https://example.org/i.png", "https://example.org/m.png", "https://example.org/m.png"),
    ("site:12", "", MP_ICON), ("plugin:logo.png", "", MP_ICON), ("javascript:bad", "", MP_ICON),
])
def test_source_icon_never_becomes_a_poster(icon, custom, expected):
    plugin = object.__new__(MeoWMsg)
    plugin.init_plugin({**CONFIG, "icon_url": custom})
    plugin._record_delivery = Mock()
    plugin._post = Mock(return_value=(200, True, "OK"))
    plugin._deliver({"title": "标题", "text": "正文", "icon": icon}, "插件")
    notice = plugin._post.call_args.args[1]
    assert notice.layout == "text" and notice.payload()[0]["imgUrl"] == expected


def test_instance_controls_and_tools_are_isolated():
    class MeoWMsgFamily(MeoWMsg):
        pass

    clone = object.__new__(MeoWMsgFamily)
    clone.systemconfig = {}
    clone.init_plugin(CONFIG)
    records = {"history": [{"title": "推送", "ok": False, "uncertain": True, "detail": "网络异常"}]}
    clone.get_data = records.get
    clone.save_data = records.__setitem__
    dashboard = json.dumps(clone.get_dashboard(), ensure_ascii=False)
    assert "#/plugins?tab=installed&id=MeoWMsgFamily" in dashboard and "收件人" not in dashboard
    page = json.dumps(clone.get_page(), ensure_ascii=False)
    assert "/plugin/MeoWMsgFamily/history/clear" in page and "未确认" in page and "网络异常" in page
    assert "VTable" not in page and "收件人" not in page
    clone.api_clear_history()
    page = json.dumps(clone.get_page())
    for operation in ("confirm", "cancel"):
        assert f"/plugin/MeoWMsgFamily/history/clear/{operation}" in page
    tool_cls, = clone.get_agent_tools()
    tool = tool_cls(session_id="session", user_id="user")
    assert tool.name == "send_meow_notice_MeoWMsgFamily"
    clone.init_plugin({**CONFIG, "agent_access": "off"})
    clone._deliver = Mock()
    assert "已更新" in asyncio.run(tool.run(title="旧会话", text="不要发送"))
    clone._deliver.assert_not_called()
