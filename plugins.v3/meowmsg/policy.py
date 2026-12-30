"""固定昵称转发的权限边界与全局发送时段。"""

from collections.abc import Mapping
from datetime import datetime
from typing import Annotated, Any

from app.schemas.token import TokenPayload
from app.sdk.config import settings
from app.sdk.security import verify_token
from fastapi import Depends, HTTPException


def require_admin(token: Annotated[TokenPayload, Depends(verify_token)]) -> None:
    """宿主校验当前账号后，仅允许系统管理员访问本实例的推送和记录。"""
    if token.super_user is not True or getattr(token, "agent_authorization_id", None):
        raise HTTPException(status_code=403, detail="仅系统管理员可操作 MeoW 推送和记录")


def enabled(value: Any) -> bool:
    """兼容旧表单的布尔字符串，避免把 'false' 当作开启。"""
    if isinstance(value, str):
        return value.strip().lower() in {"1", "true", "yes", "on"}
    return value == 1


def allows_event(part: Mapping, *, include_directed: bool) -> bool:
    """必须在合并前分别检查事件和嵌套消息，防止其中一层覆盖另一层的限制。"""
    if part.get("private_delivery") or part.get("delivery_kind") not in (None, "", "event_notification"):
        return False
    if part.get("force_reply") or any(
        part.get(key) is not None for key in ("userid", "original_message_id", "original_chat_id", "thread_id")
    ):
        return False
    channel = part.get("channel")
    if getattr(channel, "value", channel) == "WebAgent":
        return False
    if (channel or part.get("source")) and not include_directed:
        return False
    if part.get("notification_route_scope") == "user":
        return False
    username = part.get("username")
    return username in (None, "") or str(username) == settings.SUPERUSER


def allows_owner(part: Mapping, action: str | None) -> bool:
    """路由范围是宿主私有属性。仅凭 targets 非空无法区分管理员、全员和个人。"""
    if part.get("subscription_owner_identity") is None:
        return True
    scopes = {item.strip() for item in (action or "admin").split(",")}
    if "user" not in scopes:
        return bool(scopes & {"admin", "all"})
    if not scopes & {"admin", "all"}:
        return False
    # 混合范围会逐路由发事件。个人路由的设备目标就是业务归属身份。
    # 不能确认是管理员或广播的副本时，宁可跳过，避免向固定昵称转投。
    targets = part.get("targets")
    if not isinstance(targets, Mapping):
        return False
    target = targets.get("webpush") or targets.get("apppush")
    if isinstance(target, (tuple, list)):
        return "all" in scopes
    return bool("admin" in scopes and isinstance(target, str) and target and (
        target != part["subscription_owner_identity"] or part.get("username") == settings.SUPERUSER
    ))


def _minute(clock: Any) -> int | None:
    if not isinstance(clock, str):
        return None
    try:
        hour, minute = map(int, clock.split(":")[:2])
    except ValueError:
        return None
    return hour * 60 + minute if 0 <= hour < 24 and 0 <= minute < 60 else None


def in_send_window(periods: Any, now: datetime) -> bool:
    """按 MP 全局 NotificationSendTime 判断，支持单段、多段、跨日和带秒的旧配置。"""
    if not periods:
        return True
    current = now.hour * 60 + now.minute
    configured = False
    for period in periods if isinstance(periods, list) else [periods]:
        if not isinstance(period, Mapping):
            continue
        start, end = _minute(period.get("start")), _minute(period.get("end"))
        if start is None or end is None:
            continue
        configured = True
        if start <= current <= end or (start > end and (current >= start or current <= end)):
            return True
    # 与宿主队列一致，空行和未填写完整的旧记录不构成发送限制。
    return not configured
