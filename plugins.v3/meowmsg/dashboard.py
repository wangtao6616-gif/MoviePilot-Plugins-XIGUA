"""MeoW 首页概览及其移动端可投影的指标。"""

from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import Any

from .notice import clean

DASHBOARD_CSS = """
/* border: false 的宿主包装层需要一起填满；自动测高时释放百分比高度。 */
.dashboard-grid-content-measure > div:has(.meow-dash),
.dashboard-grid-content-measure > div > .v-card:has(.meow-dash),
.dashboard-grid-content-measure > div > .v-card > .v-card-text:has(.meow-dash) {
  display: flex;
  flex-direction: column;
  flex: 1 1 auto;
  block-size: 100%;
  min-block-size: 0;
}
.dashboard-grid-content-measure > div > .v-card > .v-card-text:has(.meow-dash) {
  padding: 0 !important;
  overflow: hidden !important;
}
.dashboard-grid-item.is-measuring-content .dashboard-grid-content-measure > div:has(.meow-dash),
.dashboard-grid-item.is-measuring-content .dashboard-grid-content-measure > div > .v-card:has(.meow-dash),
.dashboard-grid-item.is-measuring-content .dashboard-grid-content-measure > div > .v-card > .v-card-text:has(.meow-dash) {
  block-size: auto !important;
}
.meow-dash, .meow-popover {
  --meow-fg: rgba(var(--v-theme-on-surface), var(--v-high-emphasis-opacity, 0.87));
  --meow-muted: rgba(var(--v-theme-on-surface), var(--v-medium-emphasis-opacity, 0.65));
  --meow-soft: rgba(var(--v-theme-on-surface), 0.055);
  --meow-hover: rgba(var(--v-theme-on-surface), 0.09);
  --meow-line: rgba(var(--v-theme-on-surface), 0.10);
  --meow-error-bg: var(--mp-error-soft, rgba(var(--v-theme-error), 0.14));
  --meow-error-fg: var(--mp-error-fg, rgb(var(--v-theme-error)));
  color: var(--meow-fg);
  font-size: 0.8125rem;
  line-height: 1.35;
  font-variant-numeric: tabular-nums;
}
.meow-tone-primary {
  --meow-tone-bg: var(--mp-primary-soft, rgba(var(--v-theme-primary), 0.14));
  --meow-tone-fg: var(--mp-primary-fg, rgb(var(--v-theme-primary)));
}
.meow-tone-success {
  --meow-tone-bg: var(--mp-success-soft, rgba(var(--v-theme-success), 0.14));
  --meow-tone-fg: var(--mp-success-fg, rgb(var(--v-theme-success)));
}
.meow-tone-warning {
  --meow-tone-bg: var(--mp-warning-soft, rgba(var(--v-theme-warning), 0.16));
  --meow-tone-fg: var(--mp-warning-fg, var(--meow-fg));
}
.meow-tone-info {
  --meow-tone-bg: var(--mp-info-soft, rgba(var(--v-theme-info), 0.14));
  --meow-tone-fg: var(--mp-info-fg, rgb(var(--v-theme-info)));
}
.meow-tone-error {
  --meow-tone-bg: var(--meow-error-bg);
  --meow-tone-fg: var(--meow-error-fg);
}
.meow-dash {
  container: meow-card / inline-size;
  --meow-inset: clamp(10px, 3cqi, 18px);
  display: flex;
  flex: 1 1 auto;
  flex-direction: column;
  block-size: 100%;
  min-block-size: 0;
  max-block-size: 360px;
}
.dashboard-grid-item.is-manual-height .meow-dash,
.dashboard-grid.is-editing .meow-dash { max-block-size: none; }
.dashboard-grid-item.is-measuring-content .meow-dash { block-size: auto; }
.meow-header {
  display: grid;
  grid-template-columns: auto minmax(0, 1fr) auto auto;
  grid-template-areas: "avatar title history config" "avatar state history config";
  align-items: center;
  gap: 2px clamp(5px, 1.6cqi, 10px);
  flex-shrink: 0;
  padding: var(--meow-inset);
  padding-block-end: clamp(8px, 2cqi, 12px);
}
.dashboard-grid.is-editing .meow-header { padding-inline-end: max(var(--meow-inset), 40px); }
.meow-avatar { grid-area: avatar; background: var(--meow-tone-bg); color: var(--meow-tone-fg); }
.meow-title { grid-area: title; margin: 0; font-size: 0.875rem; font-weight: 650; }
.meow-state { grid-area: state; justify-self: start; }
.meow-state::before { content: ""; border-radius: 50%; inline-size: 5px; block-size: 5px; background: currentColor; }
.meow-sub { grid-area: sub; display: none; }
.meow-open { grid-area: history; }
.meow-config { grid-area: config; }
.meow-config-text { display: none; }
.meow-btn, .meow-filters label {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 4px;
  min-block-size: 28px;
  padding-inline: 7px;
  border: 0;
  border-radius: 8px;
  background: var(--meow-soft);
  color: var(--meow-fg);
  font: inherit;
  font-size: 0.75rem;
  white-space: nowrap;
  text-decoration: none;
  cursor: pointer;
}
.meow-btn:hover, .meow-filters label:hover { background: var(--meow-hover); }
.meow-btn:focus-visible, .meow-row:focus-visible,
.meow-body:focus-visible, .meow-pop-body:focus-visible,
.meow-filters input:focus-visible + label, .meow-empty a:focus-visible {
  outline: 2px solid var(--mp-primary-fg, rgb(var(--v-theme-primary)));
  outline-offset: -2px;
}
.meow-btn-primary, .meow-btn-primary:hover, .meow-filters input:checked + label {
  background: var(--mp-primary-soft, rgba(var(--v-theme-primary), 0.14));
  color: var(--mp-primary-fg, rgb(var(--v-theme-primary)));
}
.meow-btn-primary:hover { box-shadow: inset 0 0 0 1px rgba(var(--v-theme-primary), 0.30); }
.meow-body, .meow-pop-body {
  flex: 1 1 auto;
  min-block-size: 0;
  overflow-y: auto;
  overscroll-behavior: contain;
}
.meow-body { scrollbar-width: none; }
.meow-body-content { display: grid; gap: 10px; padding: 0 var(--meow-inset) var(--meow-inset); }
.meow-kpis, .meow-feed, .meow-pop-list { display: grid; gap: 6px; align-items: start; }
.meow-kpis { grid-template-columns: repeat(2, minmax(0, 1fr)); align-items: stretch; }
.meow-kpi, .meow-item, .meow-empty {
  min-inline-size: 0;
  border: 1px solid transparent;
  border-radius: 10px;
  background: var(--meow-soft);
}
.meow-kpi { padding: 6px 8px; }
.meow-kpi-layout { grid-column: span 2; }
.meow-kpi-extra { display: none; }
.meow-kpi-label, .meow-sub, .meow-item-meta, .meow-time, .meow-detail-meta, .meow-pop-config {
  color: var(--meow-muted);
  font-size: 0.6875rem;
}
.meow-kpi-value { font-size: 0.875rem; font-weight: 650; overflow-wrap: anywhere; }
.meow-kpi.meow-tone-warning .meow-kpi-value { color: var(--meow-tone-fg); }
.meow-title, .meow-sub, .meow-item-title, .meow-item-meta, .meow-time, .meow-pop-node {
  min-inline-size: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.meow-pill {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  padding: 2px 6px;
  border-radius: 99px;
  background: var(--meow-tone-bg);
  color: var(--meow-tone-fg);
  font-size: 0.6875rem;
  white-space: nowrap;
}
.meow-row {
  display: grid;
  grid-template-columns: auto minmax(0, 1fr) auto;
  grid-template-areas: "icon title status" "icon meta status";
  align-items: center;
  gap: 1px 6px;
  padding: 6px;
  border-radius: inherit;
}
.meow-item-icon {
  grid-area: icon;
  display: grid;
  place-items: center;
  inline-size: 25px;
  block-size: 25px;
  border-radius: 7px;
  background: var(--meow-tone-bg);
  color: var(--meow-tone-fg);
}
.meow-item-title { grid-area: title; font-weight: 550; }
.meow-item-meta { grid-area: meta; }
.meow-item-status { grid-area: status; justify-self: end; display: inline-flex; align-items: center; gap: 6px; }
.meow-time { grid-area: time; display: none; }
.meow-chevron { color: var(--meow-muted); }
.meow-item-fail { border-color: var(--meow-error-bg); }
.meow-item-fail > summary { cursor: pointer; }
.meow-item-fail > summary:hover { background: var(--meow-hover); }
.meow-item-fail > summary::-webkit-details-marker { display: none; }
.meow-item-fail[open] .meow-chevron { transform: rotate(180deg); }
.meow-fail-detail {
  margin: 0 6px 6px;
  padding: 6px 8px;
  border-radius: 7px;
  background: var(--meow-error-bg);
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}
.meow-detail-meta { margin-block-start: 3px; }
.meow-empty { padding: 12px; text-align: center; color: var(--meow-muted); }
.meow-empty p { margin: 4px 0; }
.meow-empty a { color: var(--mp-primary-fg, rgb(var(--v-theme-primary))); }

@container meow-card (min-width: 310px) {
  .meow-header {
    grid-template-columns: auto auto minmax(0, 1fr) auto auto;
    grid-template-areas: "avatar title title history config" "avatar state sub history config";
  }
  .meow-sub, .meow-config-text, .meow-dash .meow-time { display: block; }
  .meow-kpis { grid-template-columns: repeat(3, minmax(0, 1fr)); }
  .meow-kpi-layout { grid-column: auto; }
  .meow-feed .meow-row {
    grid-template-columns: auto minmax(0, 1fr) auto auto;
    grid-template-areas: "icon title title status" "icon meta time status";
  }
  .meow-feed .meow-time { max-inline-size: 6.5em; }
}
@container meow-card (min-width: 460px) {
  .meow-header { grid-template-areas: "avatar title state history config" "avatar sub sub history config"; }
}
@container meow-card (460px <= width < 680px) {
  .meow-feed .meow-row { grid-template-areas: "icon title time status" "icon meta time status"; }
  .meow-feed .meow-time { max-inline-size: 12em; }
  .meow-item-fail > summary .meow-time::before { content: "展开原因 · "; }
  .meow-item-fail[open] > summary .meow-time::before { content: "收起原因 · "; }
}
@container meow-card (min-width: 680px) {
  .meow-kpis { grid-template-columns: repeat(4, minmax(0, 1fr)); }
  .meow-kpi-extra { display: block; }
  .meow-feed { grid-template-columns: repeat(2, minmax(0, 1fr)); }
  .meow-feed .meow-empty { grid-column: 1 / -1; }
}

.meow-popover {
  display: none;
  position: fixed;
  inset: 0;
  inline-size: auto;
  block-size: auto;
  margin: 0;
  padding: 12px;
  border: 0;
  overflow: hidden;
  background: transparent;
  grid-template: minmax(0, 1fr) / minmax(0, 1fr);
  place-items: center;
}
.meow-popover:popover-open { display: grid; }
.meow-popover::backdrop { background: rgba(0, 0, 0, 0.38); pointer-events: auto; }
/* 用真实按钮接住遮罩点击，遮罩和右上角都能原生关闭弹窗。 */
.meow-pop-dismiss {
  position: absolute;
  inset: 0;
  inline-size: 100%;
  block-size: 100%;
  border: 0;
  background: transparent;
}
.meow-pop-panel {
  position: relative;
  display: flex;
  flex-direction: column;
  inline-size: min(700px, 100%);
  min-block-size: 0;
  max-block-size: min(720px, 100%);
  max-block-size: min(720px, 100%, calc(100dvh - 24px));
  overflow: hidden;
  border: 1px solid var(--meow-line);
  border-radius: var(--app-surface-radius, 14px);
  background: rgb(var(--v-theme-surface));
  box-shadow: 0 12px 40px rgba(0, 0, 0, 0.25);
}
.meow-pop-head {
  display: grid;
  grid-template-columns: minmax(0, 1fr) auto;
  align-items: start;
  gap: 4px 12px;
  flex-shrink: 0;
  padding: 12px;
  border-block-end: 1px solid var(--meow-line);
  overflow-wrap: anywhere;
}
.meow-pop-title { align-self: center; margin: 0; font-size: 0.9375rem; }
.meow-pop-config { grid-column: 1 / -1; }
.meow-pop-body { padding: 12px; }
.meow-popover .meow-row {
  grid-template-areas: "icon title status" "icon meta status" "icon time status";
  grid-template-columns: auto minmax(0, 1fr) auto;
}
.meow-popover :is(.meow-item-title, .meow-item-meta, .meow-time) { white-space: normal; overflow-wrap: anywhere; }
.meow-popover .meow-time { display: block; }
.meow-filters { display: flex; flex-wrap: wrap; gap: 6px; margin-block-end: 10px; }
.meow-filters input { position: absolute; inline-size: 1px; block-size: 1px; clip-path: inset(50%); }
.meow-filter-empty,
.meow-pop-body:has(input[value="failed"]:checked) [data-ok="1"],
.meow-pop-body:has(input[value="html"]:checked) [data-html="0"] { display: none; }
.meow-pop-body:has(input[value="failed"]:checked):not(:has([data-ok="0"])) .meow-filter-empty,
.meow-pop-body:has(input[value="html"]:checked):not(:has([data-html="1"])) .meow-filter-empty { display: block; }
"""


_CATEGORY_VISUALS = (
    (("入库", "整理"), "mdi-movie-open-check-outline", "primary"),
    (("订阅",), "mdi-bookmark-check-outline", "warning"),
    (("站点", "签到"), "mdi-web-check", "info"),
    (("下载",), "mdi-download-circle-outline", "success"),
    (("工作流",), "mdi-lightning-bolt-outline", "success"),
    (("智能体",), "mdi-robot-outline", "info"),
    (("渠道授权",), "mdi-shield-account-outline", "warning"),
    (("插件",), "mdi-puzzle-outline", "primary"),
)


def _node(
    component: str, classes: str = "", *, text: str | None = None,
    content: list[dict] | None = None, **props: Any,
) -> dict:
    node: dict[str, Any] = {"component": component}
    if classes:
        props["class"] = classes
    if props:
        node["props"] = props
    if text is not None:
        node["text"] = text
    if content is not None:
        node["content"] = content
    return node


def _relative_time(stamp: str, now: datetime) -> str:
    try:
        when = datetime.strptime(stamp, "%Y-%m-%d %H:%M:%S")
    except ValueError:
        return stamp
    seconds = (now - when).total_seconds()
    if -60 < seconds < 60:
        return "刚刚"
    if 60 <= seconds < 3600:
        return f"{int(seconds // 60)}分钟前"
    if 3600 <= seconds < 86400:
        return f"{int(seconds // 3600)}小时前"
    if when.year != now.year:
        return when.strftime("%Y-%m-%d")
    if (now.date() - when.date()).days == 1:
        return when.strftime("昨天 %H:%M")
    return when.strftime("%m-%d %H:%M")


def _category_visual(category: str) -> tuple[str, str]:
    for keywords, icon, tone in _CATEGORY_VISUALS:
        if any(word in category for word in keywords):
            return icon, tone
    return "mdi-bell-ring-outline", "primary"


def _is_card(item: Mapping[str, Any]) -> bool:
    mode = clean(item.get("mode"))
    return mode not in ("纯文本", "摘要纯文本") and bool(mode or item.get("height"))


def day_count(
    stats: Mapping[str, Any], history: Sequence[Mapping[str, Any]], day: str, history_limit: int,
) -> tuple[int, bool]:
    """统计当天的通知条数。旧版记录已滚动截断时，保留下限标记直到次日。"""
    if clean(stats.get("last_time"))[:10] == day and "day_count" in stats:
        return stats["day_count"], bool(stats.get("day_partial"))
    count = sum(clean(item.get("time"))[:10] == day for item in history)
    return count, count == history_limit and count < stats["success"] + stats["failed"]


def status_label(item: Mapping[str, Any]) -> str:
    if item.get("ok"):
        return "已受理"
    return "未确认" if item.get("uncertain") else "失败"


def build_overview_metrics(
    stats: Mapping[str, Any], history: Sequence[Mapping[str, Any]], *,
    render_mode: str, layout_mode: str, body_font_size: int, history_limit: int,
    now: datetime | None = None,
) -> list[dict[str, str]]:
    """首页和手机小组件共用推送指标。"""
    today = (now or datetime.now()).date().isoformat()
    failed = stats["failed"]
    total = stats["success"] + failed
    count, partial = day_count(stats, history, today, history_limit)
    today_text = f"{count}+" if partial else str(count)
    rate = "100%" if total else "—"
    if total and failed:
        rate = f"{stats['success'] / total:.1%} ({failed}败)"
    card_ratio = f"{sum(_is_card(item) for item in history) / len(history):.0%}" if history else "—"

    layout = {"portrait": "左图右文", "landscape": "上图下文"}.get(layout_mode)
    if render_mode == "text":
        strategy = "始终纯文本"
    elif render_mode == "rich":
        strategy = f"富文本优先 · {body_font_size}px"
    elif render_mode == "html":
        strategy = f"强制{layout or '双布局'} · {body_font_size}px"
    else:
        strategy = f"{layout or '智能双布局'} · {body_font_size}px"

    return [
        {"id": "push_count", "label": "今日 / 累计", "value": f"{today_text} / {total}"},
        {"id": "delivery_rate", "label": "受理率", "value": rate, "tone": "warning" if failed else "default"},
        {"id": "layout", "label": "当前版式", "value": strategy},
        {"id": "card_ratio", "label": "图文占比", "value": card_ratio},
    ]


def _kpi(label: str, value: str, modifier: str = "") -> dict:
    # 宿主从两个纯文本子节点提取一个手机桌面指标。
    return _node("div", f"meow-kpi {modifier}".strip(), content=[
        _node("div", "meow-kpi-label", text=label),
        _node("div", "meow-kpi-value", text=value),
    ])


def _history_entry(item: Mapping[str, Any], now: datetime, *, in_popover: bool = False) -> dict:
    ok = bool(item.get("ok"))
    expandable = not ok and not in_popover
    category = clean(item.get("category")) or "其它"
    title = clean(item.get("title")) or "MoviePilot"
    stamp = clean(item.get("time")) or "—"
    mode = clean(item.get("mode")) or "—"
    if item.get("height"):
        mode = f"{mode} ({item['height']}px)"
    icon, tone = _category_visual(category)
    status_tone = "success" if ok else "warning" if item.get("uncertain") else "error"
    status = [_node("span", f"meow-pill meow-tone-{status_tone}", text=status_label(item))]
    if expandable:
        status.append(_node("VIcon", "meow-chevron", icon="mdi-chevron-down", size=14))
    row = [
        _node("span", f"meow-item-icon meow-tone-{tone}", content=[_node("VIcon", icon=icon, size=16)]),
        _node("span", "meow-item-title", text=title),
        _node("span", "meow-item-meta", text=f"{category} · ", content=[_node("span", text=mode)]),
        _node("span", "meow-time", text=stamp if in_popover else _relative_time(stamp, now)),
        _node("span", "meow-item-status", content=status),
    ]
    if not expandable:
        content = [_node("div", "meow-row", content=row)]
        classes = "meow-item"
        if not ok:
            classes += " meow-item-fail"
            content.append(_node("div", "meow-fail-detail", text=clean(item.get("detail")) or "未返回失败原因"))
        return _node("div", classes, content=content, **{
            "data-ok": "1" if ok else "0", "data-html": "1" if _is_card(item) else "0",
        })

    return _node("details", "meow-item meow-item-fail", content=[
        _node("summary", "meow-row dashboard-grid-no-drag", content=row, title="展开或收起失败原因"),
        _node("div", "meow-fail-detail", text=clean(item.get("detail")) or "未返回失败原因", content=[
            _node("div", "meow-detail-meta", text=f"{stamp} · {mode}"),
        ]),
    ])


def _empty_state(config_link: str) -> dict:
    return _node("div", "meow-empty", content=[
        _node("VIcon", icon="mdi-bell-sleep-outline", size=20),
        _node("div", text="暂无推送记录"),
        _node("p", text="开启「保存后发送图文测试」可验证推送。"),
        _node("a", "dashboard-grid-no-drag", text="前往配置", href=config_link),
    ])


def _history_popover(
    pop_id: str, history: Sequence[Mapping[str, Any]], now: datetime, *,
    limit: int, node_summary: str, config_summary: str, last_time: str, config_link: str,
) -> dict:
    heading_id = f"{pop_id}-title"
    header = _node("header", "meow-pop-head", content=[
        _node("h2", "meow-pop-title", text=f"MeoW 推送历史（最近 {len(history)} / {limit} 条）", id=heading_id),
        _node("button", "meow-btn dashboard-grid-no-drag", text="关闭", type="button",
              autofocus=True, popovertarget=pop_id, popovertargetaction="hide"),
        _node("div", "meow-pop-config meow-pop-node", text=node_summary),
        _node("div", "meow-pop-config", text=config_summary),
        _node("div", "meow-pop-config", text=f"最近更新 {last_time}"),
    ])
    # 每次刷新都保留同一组原生单选节点，历史清空也不会丢失当前筛选。
    filters = []
    for value, label in (("all", "全部"), ("failed", "仅看失败"), ("html", "仅看图文卡片")):
        filter_id = f"{pop_id}-{value}"
        filters.extend([
            _node("input", "dashboard-grid-no-drag", type="radio", id=filter_id,
                  name=f"{pop_id}-filter", value=value, checked=value == "all"),
            _node("label", "dashboard-grid-no-drag", text=label, **{"for": filter_id}),
        ])
    rows = [_history_entry(item, now, in_popover=True) for item in history]
    body = [
        _node("div", "meow-filters", content=filters, role="group", **{"aria-label": "筛选推送记录"}),
        _node("div", "meow-pop-list", content=rows or [_empty_state(config_link)]),
    ]
    if rows:
        body.append(_node("p", "meow-filter-empty meow-empty", text="没有符合条件的记录"))
    return _node("div", "meow-popover dashboard-grid-no-drag", content=[
        _node("button", "meow-pop-dismiss dashboard-grid-no-drag", type="button", tabindex=-1,
              popovertarget=pop_id, popovertargetaction="hide", **{"aria-label": "关闭推送历史"}),
        _node("div", "meow-pop-panel", content=[
            header,
            _node("div", "meow-pop-body", content=body, tabindex=0, role="region", **{"aria-label": "推送记录"}),
        ]),
    ], id=pop_id, popover="auto", role="dialog", **{"aria-labelledby": heading_id})


def build_overview_dashboard(
    stats: Mapping[str, Any], history: Sequence[Mapping[str, Any]], *,
    pop_id: str, ready: bool, title: str, icon: str, server_label: str, bound: bool,
    config_link: str, render_mode: str,
    layout_mode: str, card_width: int, body_font_size: int, history_limit: int,
) -> list[dict]:
    now = datetime.now()
    subtitle = f"{server_label} · 已绑定昵称" if bound else f"{server_label} · 未绑定昵称"
    config_summary = "始终纯文本"
    if render_mode != "text":
        mode = {"html": "强制卡片", "rich": "富文本优先"}.get(render_mode, "智能适配")
        config_summary = f"{mode} · 宽度 {card_width}vp · 字号 {body_font_size}px"
    image = _node("VImg", src=f"./plugin_icon/{icon}", alt="", cover=True)
    image["slots"] = {"error": [_node("VIcon", icon="mdi-cat", size=19)]}
    header = _node("header", "meow-header", content=[
        _node("VAvatar", "meow-avatar meow-tone-primary", content=[image], size=28, rounded="lg",
              **{"aria-hidden": "true"}),
        _node("h2", "meow-title", text=title),
        _node("span", f"meow-pill meow-state meow-tone-{'success' if ready else 'warning'}",
              text="运行中" if ready else "未就绪"),
        _node("div", "meow-sub", text=subtitle),
        _node("button", "meow-btn meow-btn-primary meow-open dashboard-grid-no-drag",
              text=f"全部 ({len(history)})", type="button", popovertarget=pop_id, popovertargetaction="show",
              **{"aria-label": "查看全部推送记录"}),
        _node("a", "meow-btn meow-config dashboard-grid-no-drag", href=config_link, content=[
            _node("VIcon", icon="mdi-cog-outline", size=15),
            _node("span", "meow-config-text", text="配置"),
        ], **{"aria-label": "前往插件管理"}),
    ])
    metrics = build_overview_metrics(
        stats, history, render_mode=render_mode, layout_mode=layout_mode,
        body_font_size=body_font_size, history_limit=history_limit, now=now,
    )
    modifiers = {"layout": "meow-kpi-layout", "card_ratio": "meow-kpi-extra"}
    if stats["failed"]:
        modifiers["delivery_rate"] = "meow-tone-warning"
    kpis = _node("div", "meow-kpis", content=[
        _kpi(metric["label"], metric["value"], modifiers.get(metric["id"], "")) for metric in metrics
    ])
    feed = _node("div", "meow-feed", content=[
        _history_entry(item, now) for item in history[:15]
    ] if history else [_empty_state(config_link)])
    body = _node("div", "meow-body", tabindex=0, role="region", content=[
        _node("div", "meow-body-content", content=[kpis, feed], **{"data-layout-size-source": "true"}),
    ], **{"aria-label": "推送指标和最近动态"})
    return [
        _node("style", text=DASHBOARD_CSS),
        _node("div", "meow-dash dashboard-grid-fill dashboard-work-card", content=[header, body]),
        _history_popover(
            pop_id, history, now, limit=history_limit, node_summary=subtitle,
            config_summary=config_summary, last_time=stats["last_time"], config_link=config_link,
        ),
    ]
