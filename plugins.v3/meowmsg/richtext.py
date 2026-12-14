"""把 MoviePilot 的通知富文本转换为适合 MeoW 小屏卡片的安全 HTML 和纯文摘要。"""

import re
from collections.abc import Callable, Iterator
from dataclasses import dataclass, replace
from html import escape
from math import ceil

from bs4 import BeautifulSoup, NavigableString, Tag

_ALLOWED = frozenset(
    "p b i u s code br hr a table caption thead tbody tfoot tr th td mark sub sup pre ul ol li blockquote".split()
)
_ALIASES = {
    "strong": "b", "em": "i", "del": "s", "strike": "s", "ins": "u", "aside": "blockquote",
    "summary": "b", "cite": "i", "footer": "p", "div": "p", "tg-spoiler": "mark",
    **{f"h{level}": "p" for level in range(1, 7)},
}
_IGNORE = frozenset("head script style iframe object embed svg math template noscript audio video".split())
_BLOCKS = frozenset("p pre li blockquote caption tr".split())
_MAX_SOURCE_LENGTH = 131072
_MAX_NODES = 5000
_MAX_DEPTH = 64


def field_table(text: str) -> str:
    """旧版模板按行输出「字段：值」。只转换整段都符合此结构的正文。"""
    if len(text) > 4096:
        return ""
    rows = []
    for line in text.splitlines():
        if not line.strip():
            continue
        match = re.fullmatch(r"([^：:\n]{1,12})[：:]\s*(.+)", line.strip())
        if not match or match[2].startswith("//"):
            return ""
        rows.append(f'<tr><th>{escape(match[1])}</th><td colspan="3">{escape(match[2])}</td></tr>')
    return "<table>" + "".join(rows) + "</table>" if len(rows) >= 2 else ""


def line_width(line: str) -> float:
    """以半个字号为单位估宽，西文字母平均略宽于半个字号。"""
    return sum(1.1 if ch.isascii() else 2 for ch in line)


@dataclass
class RichBody:
    """图片由卡片统一布局，正文内只保留可显示的内容。"""

    markup: str
    text: str
    cover: str
    link: str
    height: float
    tags: set[str]

    def styles(self, compact: bool) -> str:
        """只下发本条用到的规则，避免挤占 MeoW 正文空间。"""
        rules = []
        if self.tags & {"p", "pre", "blockquote", "ol", "ul"}:
            rules.append("p,pre,blockquote,ul,ol{margin:.4em 0}")
        if self.tags & {"ol", "ul"}:
            rules.append("ol,ul{padding-left:1.5em}")
        if "a" in self.tags:
            rules.append("a{color:#9274ef}")
        if "pre" in self.tags:
            rules.append("pre{white-space:pre-wrap}")
        if "table" in self.tags:
            rules.append(
                "table{font:inherit;color:inherit;width:100%;table-layout:fixed;border-collapse:collapse}"
                "td,th{padding:.25em;border:1px solid #8885}"
            )
            if not compact:
                rules.append("tr:nth-child(even){background:#8881}")
        if "code" in self.tags and not compact:
            rules.append("code{background:#8882}")
        if "blockquote" in self.tags:
            rules.append("blockquote{padding-left:.5em;border-left:.25em solid #9274ef}")
        return "".join(rules)

    def variants(self, font_rem: float) -> Iterator["RichBody"]:
        """先给出完整正文。超限时逐步缩短长单元格和段落，保留链接、结构和锁屏文本。"""
        yield self
        if len(self.text) <= 64:
            return
        soup = BeautifulSoup(self.markup, "html.parser")
        for limit in (560, 160, 64):
            changed = False
            for item in soup.find_all(string=True):
                if len(item) > limit:
                    item.replace_with(item[:limit - 1].rstrip() + "…")
                    changed = True
            if changed:
                _, height = _project(soup, font_rem)
                yield replace(self, markup=str(soup), height=height)


def _project(soup: BeautifulSoup, font_rem: float) -> tuple[str, float]:
    """从净化后的节点提取纯文，表格按最宽单元格的换行数计算行高。"""
    lines = []
    current = []
    height = 0.0

    def flush() -> None:
        nonlocal height
        text = " ".join("".join(current).split())
        current.clear()
        if text:
            lines.append(text)
            height += ceil(line_width(text) * font_rem / 190) * 1.45 + .4

    def visit(node: Tag | NavigableString) -> None:
        nonlocal height
        if isinstance(node, NavigableString):
            current.append(str(node))
            return
        tag = node.name
        if tag in _BLOCKS or tag in ("br", "hr"):
            flush()
        if tag == "tr":
            cells = node.find_all(["td", "th"], recursive=False)
            values = [" ".join(cell.stripped_strings) for cell in cells]
            spans = [int(cell.get("colspan", 1)) for cell in cells]
            columns = sum(spans) or 1
            wraps = 1
            for value, span in zip(values, spans):
                width = max(1, 100 * span / columns / font_rem - .6)
                wraps = max(wraps, ceil(line_width(value) / (2 * width)))
            height += 1.45 * wraps + .6
            if any(values):
                lines.append(" · ".join(values))
            return
        if tag == "hr":
            height += 1.2
        if tag == "li":
            current.append("• ")
        if tag == "pre":
            for line in node.get_text().splitlines():
                current.append(line)
                flush()
            return
        for child in node.children:
            visit(child)
        if tag in _BLOCKS:
            flush()

    visit(soup)
    flush()
    return "\n".join(lines).strip(), height * font_rem


def parse_rich_text(
    source: str, fmt: str, *, resolve: Callable[[str], str], font_rem: float,
) -> RichBody | None:
    """只消费宿主已渲染的内容，不执行模板。Markdown 也必须走相同的 HTML 白名单。"""
    if not source or len(source) > _MAX_SOURCE_LENGTH or fmt not in ("html", "markdown", ""):
        return None
    if fmt != "html":
        try:
            from pyromark import Options, html
        except ImportError:
            # 老宿主可能没有 Telegram 的 Markdown 解析依赖。
            if "<" not in source:
                source = escape(source).replace("\n", "<br>")
        else:
            source = html(source, options=Options.ENABLE_TABLES | Options.ENABLE_STRIKETHROUGH | Options.ENABLE_TASKLISTS)
        if len(source) > _MAX_SOURCE_LENGTH:
            return None
    try:
        soup = BeautifulSoup(source, "html.parser")
    except (ValueError, AssertionError):
        return None
    cover = link = ""
    tags = set()
    # 先限定规模再处理树。禁用节点整棵丢弃，所有其他节点的属性均重新构造。
    nodes = list(soup.descendants)
    if len(nodes) > _MAX_NODES or any(sum(1 for _ in n.parents) > _MAX_DEPTH for n in nodes):
        return None
    for node in nodes:
        if node.decomposed:
            continue
        if not isinstance(node, Tag):
            if type(node) is not NavigableString:
                node.extract()
            elif not node.strip() and "\n" in node and not node.find_parent("pre"):
                node.replace_with(" ")
            continue
        name = node.name
        if name in _IGNORE:
            node.decompose()
            continue
        attrs, node.attrs = node.attrs, {}
        if name == "img":
            cover = cover or resolve(attrs.get("src"))
            node.decompose()
            continue
        if name == "input" and attrs.get("type") == "checkbox":
            node.replace_with("☑ " if "checked" in attrs else "☐ ")
            continue
        node.name = _ALIASES.get(name, name)
        if node.name not in _ALLOWED:
            node.unwrap()
            continue
        if name == "a":
            url = resolve(attrs.get("href"))
            if not url:
                node.unwrap()
                continue
            node["href"] = url
            link = link or url
        elif name in ("td", "th"):
            for key in ("colspan", "rowspan"):
                value = attrs.get(key, "")
                if re.fullmatch(r"[1-9][0-9]?|100", value):
                    node[key] = value
        elif name in ("h1", "h2", "h3", "h4", "h5", "h6"):
            bold = soup.new_tag("b")
            for child in list(node.contents):
                bold.append(child)
            node.append(bold)
        tags.add(node.name)
    text, height = _project(soup, font_rem)
    if not text and not cover:
        return None
    return RichBody(str(soup).strip(), text, cover, link, height, tags)
