"""把 MoviePilot 的通知富文本转换为适合 MeoW 小屏卡片的安全 HTML 和纯文摘要。"""

import re
from collections.abc import Callable, Iterator
from dataclasses import dataclass, replace
from html import escape
from math import ceil

from bs4 import BeautifulSoup, NavigableString, Tag

_ALLOWED = frozenset(
    "p b i u s code br hr a table caption thead tbody tfoot tr th td mark sub sup pre ul ol li blockquote "
    "details summary footer".split()
)
_ALIASES = {
    "strong": "b", "em": "i", "del": "s", "strike": "s", "ins": "u", "aside": "blockquote",
    "cite": "i", "div": "p", "tg-spoiler": "mark",
    **{f"h{level}": "p" for level in range(1, 7)},
}
_IGNORE = frozenset("head script style iframe object embed svg math template noscript audio video".split())
_BLOCKS = frozenset("p pre li blockquote caption tr details summary footer".split())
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
        rows.append(f"<tr><th>{escape(match[1])}</th><td>{escape(match[2])}</td></tr>")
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
    cover_link: str = ""
    below: str = ""

    def styles(self, compact: bool) -> str:
        """只下发本条用到的规则，避免挤占 MeoW 正文空间。"""
        rules = []
        blocks = sorted(self.tags & {"p", "pre", "blockquote", "ol", "ul", "details", "footer"})
        if blocks:
            rules.append(",".join(blocks) + "{margin:.3em 0}")
        if self.tags & {"ol", "ul"}:
            rules.append("ol,ul{padding-left:1.5em}")
        if self.tags & {"a", "summary"}:
            rules.append("a,summary{color:#3968ad}")
        if "details" in self.tags:
            rules.append("summary{cursor:pointer}")
        if "footer" in self.tags and not compact:
            rules.append("footer{opacity:.75}")
        if "mark" in self.tags:
            rules.append("mark{color:inherit;background:#ffb02044}")
        if "pre" in self.tags:
            rules.append("pre{white-space:pre-wrap}")
        if self.tags & {"code", "pre"}:
            rules.append("pre,code{font:inherit}")
        if "table" in self.tags:
            rules.append(
                "table{font:inherit;color:inherit;width:100%;table-layout:fixed;border-spacing:0}"
                "td,th{text-align:left;vertical-align:top;padding:.18em 0}"
            )
            if "th" in self.tags:
                rules.append("th:first-child{width:27%;font-weight:400;opacity:.72}")
            if not compact:
                rules.append("tr+tr>*{border-top:1px solid #8883}")
        if "blockquote" in self.tags:
            rules.append("blockquote{padding-left:.6em;border-left:.2em solid #5982ce}")
        return "".join(rules)

    def variants(self, font_rem: float, side_width: float = 100, poster_height: float = 0) -> Iterator["RichBody"]:
        """竖海报旁仅放标题和短字段，以下内容恢复整行。高度只计超出海报的部分。"""
        if not poster_height:
            yield self
            if len(self.text) <= 64:
                return
        soup = BeautifulSoup(self.markup, "html.parser")
        below = BeautifulSoup("", "html.parser")
        if poster_height:
            tail = soup.find(["footer", "blockquote", "details", "pre", "hr"], recursive=False)
            if tail:
                for item in [tail, *tail.next_siblings]:
                    below.append(item.extract())
        for limit in (None, 560, 160, 64):
            if limit is None:
                if not poster_height:
                    continue
            else:
                long_nodes = [s for tree in (soup, below) for s in tree.find_all(string=True) if len(s) > limit]
                if not long_nodes:
                    continue
                for item in long_nodes:
                    item.replace_with(item[:limit - 1].rstrip() + "…")
            _, head_height = _project(soup, font_rem, side_width)
            _, tail_height = _project(below, font_rem)
            yield replace(self, markup=str(soup), below=str(below),
                          height=max(0, head_height - poster_height) + tail_height)


def _project(soup: BeautifulSoup, font_rem: float, width_rem: float = 100) -> tuple[str, float]:
    """按实际栏宽、列表缩进与折叠状态测量，纯文保留折叠区的全部内容。"""
    lines = []
    current = []
    height = 0.0
    width = width_rem / font_rem

    def wraps(text: str, available: float) -> int:
        return max(1, ceil(line_width(text) / max(1, 1.9 * available)))

    def flush() -> None:
        nonlocal height
        text = " ".join("".join(current).split())
        current.clear()
        if text:
            lines.append(text)
            height += wraps(text, width) * 1.45

    def visit(node: Tag | NavigableString) -> None:
        nonlocal height, width
        if isinstance(node, NavigableString):
            current.append(str(node))
            return
        tag = node.name
        if tag in _BLOCKS or tag in ("br", "hr", "ol", "ul"):
            flush()
        if tag == "details" and not node.has_attr("open"):
            # MeoW 只接收初始高度。点击原生 summary 后可在消息内纵向滚动。
            summary = node.find("summary", recursive=False)
            visible_height = height + .3 + 1.45 * wraps(summary.get_text() if summary else "", width - 1.2)
            for child in node.children:
                visit(child)
            flush()
            height = visible_height
            return
        if tag == "tr":
            cells = node.find_all(["td", "th"], recursive=False)
            values = [" ".join(cell.stripped_strings) for cell in cells]
            spans = [int(cell.get("colspan", 1)) for cell in cells]
            columns = sum(spans) or 1
            fractions = [span / columns for span in spans]
            if len(cells) == 2 and cells[0].name == "th" and cells[1].name == "td":
                fractions = [.27, .73]
            rows = 1
            for cell, fraction in zip(cells, fractions):
                parts = [""]
                for child in cell.descendants:
                    if isinstance(child, NavigableString):
                        parts[-1] += child
                    elif child.name == "br":
                        parts.append("")
                rows = max(rows, sum(wraps(" ".join(part.split()), width * fraction) for part in parts))
            height += 1.45 * rows + .45
            if any(values):
                lines.append(" · ".join(values))
            return
        if tag == "hr":
            height += 1.2
        if tag in ("p", "pre", "blockquote", "footer", "ol", "ul", "details"):
            height += .3
        if tag == "li":
            current.append("• ")
        if tag == "pre":
            for line in node.get_text().splitlines():
                current.append(line)
                flush()
            return
        indent = {"blockquote": .8, "ol": 1.5, "ul": 1.5, "summary": 1.2}.get(tag, 0)
        width -= indent
        for child in node.children:
            visit(child)
        if tag in _BLOCKS:
            flush()
        width += indent

    visit(soup)
    flush()
    return "\n".join(lines).strip(), height * font_rem


def _fold_quote(soup: BeautifulSoup, quote: Tag) -> bool:
    """将旧模板带小标题的长引用改为原生折叠区。警告和短句留在首屏。"""
    if len(quote.get_text(strip=True)) <= 64 or quote.find("mark"):
        return False
    header = quote.find(recursive=False)
    if not header or header.name != "b" or not header.get_text(strip=True):
        return False
    divider = header.find_next_sibling()
    if not divider or divider.name != "br":
        return False
    quote.name = "details"
    divider.decompose()
    header.wrap(soup.new_tag("summary"))
    return True


def parse_rich_text(
    source: str, fmt: str, *, resolve: Callable[[str], str], font_rem: float, title: str = "",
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
    cover = link = cover_link = ""
    heading = None
    quotes = []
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
        elif name == "details" and "open" in attrs:
            node["open"] = ""
        elif name == "blockquote" and "expandable" in attrs:
            quotes.append(node)
        elif name in ("h1", "h2", "h3", "h4", "h5", "h6"):
            if heading is None and node.parent is soup:
                heading = node
            bold = soup.new_tag("b")
            for child in list(node.contents):
                bold.append(child)
            node.append(bold)
        tags.add(node.name)
    for quote in quotes:
        if _fold_quote(soup, quote):
            tags.update(("details", "summary"))
    text, height = _project(soup, font_rem)
    if not text and not cover:
        return None
    # 只合并完全相同的首标题。保留其他渠道的原文及媒体链接。
    if title and heading and soup.find(recursive=False) is heading and heading.get_text().strip() == title:
        links = heading.find_all("a")
        if len(links) <= 1 and (cover or heading.find_next_sibling()):
            if links:
                if cover:
                    cover_link = links[0]["href"]
                else:
                    links[0].string = "查看媒体详情"
                    soup.append(links[0].extract())
            heading.decompose()
            _, height = _project(soup, font_rem)
    return RichBody(str(soup).strip(), text, cover, link, height, tags, cover_link)
