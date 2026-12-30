"""MeoW 的 Vuetify 配置表单和推送明细。"""

from app.schemas.types import MessageType

from .dashboard import status_label
from .notice import (
    DEFAULT_BODY_FONT_SIZE,
    DEFAULT_CARD_WIDTH,
    DEFAULT_RICH_WIDTH,
    MAX_BODY_FONT_SIZE,
    MIN_BODY_FONT_SIZE,
    MP_ICON,
    clean,
)


def _row(*columns: dict, show: str = "") -> dict:
    props = {"v-show": show} if show else {}
    return {"component": "VRow", "props": props, "content": list(columns)}


def _column(node: dict, width: int = 12) -> dict:
    props = {"cols": 12, "md": width}
    if width == 3:
        props.update(cols=6, md=6, lg=3)
    return {"component": "VCol", "props": props, "content": [node]}


def _heading(title: str, icon: str) -> dict:
    return _row(_column({
        "component": "div",
        "props": {"class": "d-flex align-center ga-2 text-subtitle-1 font-weight-medium pt-1"},
        "content": [
            {"component": "VIcon", "props": {"icon": icon, "color": "primary", "size": 19}},
            {"component": "span", "text": title},
            {"component": "VDivider", "props": {"class": "ms-2"}},
        ],
    }))


def _field(component: str, key: str, label: str, hint: str, width: int = 6, **props) -> dict:
    return _column({
        "component": component,
        "props": {"model": key, "label": label, "hint": hint, "persistent-hint": True, **props},
    }, width)


def _options(*choices: tuple[str, str]) -> list[dict]:
    return [{"title": label, "value": value} for value, label in choices]


def build_form(server: str, scopes_supported: bool, requests_supported: bool) -> tuple[list, dict]:
    agent_choices = _options(("admin", "仅管理员"), ("off", "关闭智能体推送"))
    if scopes_supported:
        agent_choices.insert(1, {"title": "管理员及已授权的渠道成员", "value": "agent_chat"})
    member_hint = (
        "拥有 agent_chat 权限的渠道成员可向本实例绑定的昵称发消息。收件人不会随会话切换。"
        if scopes_supported else "当前宿主不支持渠道能力校验，只有管理员可调用。"
    )
    width = 4 if requests_supported else 6
    switches = [
        _field("VSwitch", "include_directed", "转发指定渠道的普通通知",
               "跳过指定用户、私聊、交互回复、审批回执和任务结果", width, color="primary"),
        _field("VSwitch", "follow_send_time", "跟随全局发送时段",
               "时段外跳过自动转发，不补发。未设时段时全天转发", width, color="primary"),
    ]
    if requests_supported:
        switches.append(_field("VSwitch", "notify_requests", "新增授权申请提醒",
                               "按「插件」类型提醒绑定的昵称，隐藏申请人身份", width, color="primary"))
    card = "render_mode !== 'text'"
    rows = [
        _heading("接收设置", "mdi-cellphone-message"),
        _row(
            _field("VSwitch", "enabled", "启用插件", "每个实例只向绑定的昵称推送", color="primary"),
            _field("VSwitch", "onlyonce", "保存后发送图文测试", "发送一次后自动关闭", color="primary"),
        ),
        _row(
            _field("VTextField", "nickname", "MeoW 昵称", "填写 App 中绑定的昵称，请勿包含斜杠", autocomplete="off"),
            _field("VTextField", "server", "MeoW 服务器地址", "使用官方服务时保留默认地址", placeholder=server),
        ),
        _heading("转发范围与权限", "mdi-shield-check-outline"),
        _row(
            _field("VSelect", "msgtypes", "接收的通知类型", "留空接收全部。未标明类型的通知归入「插件」",
                   multiple=True, chips=True, clearable=True, items=_options(*((t.name, t.value) for t in MessageType)),
                   **{"closable-chips": True}),
            _field("VSelect", "agent_access", "智能体推送权限",
                   "仅影响智能体。插件 API 仅系统管理员可用" if scopes_supported else "当前宿主仅支持管理员调用或关闭",
                   items=agent_choices),
        ),
        _row(_column({
            "component": "VAlert",
            "props": {"type": "warning", "variant": "tonal", "density": "compact", "text": member_hint},
        }), show="agent_access === 'agent_chat'"),
        _row(*switches),
        _heading("通知外观", "mdi-view-dashboard-outline"),
        _row(
            _field("VSelect", "render_mode", "消息排版模式", "富文本优先也会把普通的多行字段排成表格",
                   items=_options(("auto", "智能适配"), ("rich", "富文本优先"),
                                  ("html", "强制 HTML 卡片"), ("text", "始终纯文本"))),
            _field("VTextField", "icon_url", "通知图标 URL（可选）",
                   "留空跟随消息来源。无可用图标时使用 MoviePilot 图标", placeholder=MP_ICON),
        ),
        _row(
            _field("VSelect", "layout_mode", "海报图文布局", "智能布局将竖图放在左侧、横图放在上方",
                   items=_options(("auto", "智能双布局"), ("portrait", "左图右文"), ("landscape", "上图下文"))),
            _field("VSelect", "image_priority", "多图优先展示", "普通卡片可原位切图。富文本优先使用模板封面",
                   items=_options(("poster", "海报优先"), ("image", "剧照或原图优先"))),
            show=card,
        ),
        _row(
            _field("VTextField", "body_font_size", "详情正文字号（px）", "9–20，锁屏字号跟随设备", 3,
                   type="number", min=MIN_BODY_FONT_SIZE, max=MAX_BODY_FONT_SIZE, step=1),
            _field("VTextField", "rich_width", "富文本宽度（%）", "70–100，右侧截字时调低", 3,
                   type="number", min=70, max=100, step=1),
            _field("VTextField", "card_width", "卡片宽度（vp）", "180–500，用于估算高度", 3,
                   type="number", min=180, max=500, step=1),
            _field("VTextField", "html_height", "固定高度（px）", "填 0 自动适应内容", 3,
                   type="number", min=0, step=1),
            show=card,
        ),
    ]
    return [{"component": "VForm", "content": rows}], {
        "enabled": False, "server": server, "nickname": "", "onlyonce": False,
        "msgtypes": [], "include_directed": False, "follow_send_time": True, "agent_access": "admin",
        "notify_requests": False,
        "render_mode": "auto", "layout_mode": "auto", "image_priority": "poster",
        "card_width": DEFAULT_CARD_WIDTH, "rich_width": DEFAULT_RICH_WIDTH,
        "body_font_size": DEFAULT_BODY_FONT_SIZE, "html_height": 0, "icon_url": "",
    }


def history_entry(item: dict) -> dict:
    """窄屏也能直接看到状态、标题和错误原因，长文件名可折行。"""
    status = status_label(item)
    color = {"已受理": "success", "未确认": "warning", "失败": "error"}[status]
    mode = clean(item.get("mode"))
    if item.get("height"):
        mode = f"{mode} · {item['height']} px"
    meta = " · ".join(filter(None, (clean(item.get("time")), clean(item.get("category")), mode)))
    content = [
        {"component": "div", "props": {"class": "text-body-2 font-weight-medium"},
         "text": clean(item.get("title")) or "MoviePilot"},
        {"component": "div", "props": {"class": "text-caption text-medium-emphasis mt-1"}, "text": meta},
    ]
    if not item.get("ok") and clean(item.get("detail")):
        content.append({"component": "div", "props": {"class": f"text-caption text-{color} mt-1"},
                        "text": clean(item["detail"])})
    return {
        "component": "div",
        "props": {"class": "d-flex align-start ga-3 py-3 border-t"},
        "content": [
            {"component": "div", "props": {"class": "flex-grow-1", "style": "min-width:0;overflow-wrap:anywhere"},
             "content": content},
            {"component": "VChip", "props": {"size": "small", "color": color, "variant": "tonal",
                                             "class": "flex-shrink-0"}, "text": status},
        ],
    }
