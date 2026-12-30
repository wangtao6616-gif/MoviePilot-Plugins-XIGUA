"""通过 MoviePilot 的动态 API 注册器和 Agent 工具基类验证访问边界。"""

import asyncio
import logging
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import pytest
from app.adapters.web.plugin.routes import FastAPIDynamicRouteRegistry
from app.plugins.meowmsg import MeoWMsg
from app.runtime.extensions.plugin.projection import PluginProjection
from app.schemas.token import TokenPayload
from app.sdk import plugin as plugin_sdk
from app.sdk.security import verify_apikey, verify_token
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient


@pytest.fixture
def plugin():
    instance = object.__new__(MeoWMsg)
    instance.init_plugin({"enabled": True, "nickname": "test"})
    data = {}
    instance.get_data = Mock(side_effect=data.get)
    instance.save_data = Mock(side_effect=data.__setitem__)
    instance.del_data = Mock(side_effect=lambda key: data.pop(key, None))
    instance._post = Mock(return_value=(200, True, "OK"))
    return instance


@pytest.fixture
def client(plugin):
    app = FastAPI()
    plugins = {"MeoWMsg": plugin}
    registry = FastAPIDynamicRouteRegistry(
        app=app,
        plugin_ids=lambda: list(plugins),
        plugin_apis=PluginProjection(plugins).apis,
        verify_token=verify_token,
        verify_apikey=verify_apikey,
        prefix="/api/v1/plugin",
        log=logging.getLogger(__name__),
    )
    registry.update("MeoWMsg", "add")
    with TestClient(app, base_url="http://testserver/api/v1/plugin/MeoWMsg/") as session:
        yield session


@pytest.mark.parametrize(("identity", "status"), [
    (None, 401),
    (TokenPayload(super_user=False), 403),
    (TokenPayload(super_user=True, agent_authorization_id="member"), 403),
])
def test_api_denies_before_reading_or_mutating_state(client, plugin, identity, status):
    def authenticate():
        if identity is None:
            raise HTTPException(401)
        return identity

    client.app.dependency_overrides[verify_token] = authenticate
    assert client.get("history").status_code == status
    for path in ("history/clear", "history/clear/confirm", "history/clear/cancel"):
        assert client.post(path).status_code == status
    assert client.post("send", json={"text": "拒绝投递"}).status_code == status
    plugin.get_data.assert_not_called()
    plugin.save_data.assert_not_called()
    plugin.del_data.assert_not_called()
    plugin._post.assert_not_called()


def test_admin_can_send_inspect_and_clear_history(client, plugin):
    client.app.dependency_overrides[verify_token] = lambda: TokenPayload(super_user=True)
    assert client.post("send", json={"title": "本地测试", "text": "模拟发送"}).json()["success"]
    plugin._post.assert_called_once()
    assert client.get("history").json()["data"]["history"][0]["title"] == "本地测试"
    for path in ("clear", "clear/cancel", "clear", "clear/confirm"):
        assert client.post(f"history/{path}").json()["success"]
    assert client.get("history").json()["data"]["history"] == []


@pytest.mark.parametrize("mode", [None, "admin", "agent_chat", "off"])
def test_agent_permissions_follow_current_channel_grant(plugin, mode):
    if mode is not None:
        plugin.init_plugin({"enabled": True, "nickname": "test", "agent_access": mode})
    if mode == "off":
        assert plugin.get_agent_tools() == []
        return

    tool_cls, = plugin.get_agent_tools()
    tool = tool_cls(session_id="session", user_id="user")
    # 宿主工具工厂在实例化后标记来源，权限检查据此区分插件和内置工具。
    object.__setattr__(tool, "_agent_tool_source", "plugin:MeoWMsg")
    scoped = mode == "agent_chat" and "agent_chat" in getattr(plugin_sdk, "PLUGIN_AGENT_CHANNEL_SCOPES", ())
    assert tool.sends_message is True
    assert tool.require_admin is (not scoped)
    if scoped:
        assert tool.required_channel_scopes == ("agent_chat",)

    tool.set_agent_context({"is_admin": False, "channel_scopes": ("agent_chat",)})
    assert asyncio.run(tool._check_permission())  # 没有渠道授权身份，不能只信上下文中的能力
    tool.set_agent_context({"authorization_id": "member"})
    member = SimpleNamespace(is_superuser=False, permissions={"agent_chat": True})
    with (
        patch("app.application.security.authorization.get_channel_authorization"),
        patch.object(tool_cls, "run_blocking", new=AsyncMock(return_value=member)),
    ):
        assert (asyncio.run(tool._check_permission()) is None) == scoped
        member.permissions["agent_chat"] = False
        assert asyncio.run(tool._check_permission())
        member.is_superuser = True
        assert asyncio.run(tool._check_permission()) is None
