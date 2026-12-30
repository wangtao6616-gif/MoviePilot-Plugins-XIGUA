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
_FIELD_LABELS = frozenset({
    "站点", "做种", "做种数", "类别", "类型", "分类", "大小", "体量", "文件", "数量", "规格", "质量", "画质",
    "格式", "促销", "剩余", "免费剩余", "发布", "发布时间", "评分", "音质", "艺人", "艺术家", "专辑", "状态",
})
_ACTIONS = {
    "开始下载": "开始下载", "已入库": "已入库", "已订阅": "已添加订阅",
    "已添加订阅": "已添加订阅", "订阅完成": "已完成订阅", "洗版完成": "已完成洗版",
}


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


def _same_heading(heading: str, title: str) -> bool:
    """兼容宿主的「片名 已入库」和旧模板的「✅ 已入库｜片名」，保留不同集数和异常提示。"""
    if heading == title:
        return True
    prefix, sep, name = heading.partition("｜")
    action = _ACTIONS.get(prefix.lstrip("✅📌🎉✨⬇️ "))
    if not (sep and action and title.endswith(" " + action)):
        return False

    # 两种模板可能分别输出 S01 E183 和 S01E183。
    def normalize(value: str) -> str:
        return re.sub(r"(S\d+) +(?=E\d)", r"\1", value.strip())

    return normalize(name) == normalize(title[:-len(action)])


def _prepare_fields(soup: BeautifulSoup, table: Tag, styled: bool) -> None:
    """识别通知字段表。普通数据表、多级表头、合并单元格保持原结构。"""
    if table.find(["table", "thead", "tfoot"]) or table.find(colspan=True) or table.find(rowspan=True):
        return
    rows = table.find_all("tr")
    if not rows:
        return
    matrix = [row.find_all(["td", "th"], recursive=False) for row in rows]
    for cells in matrix:
        if len(cells) not in (2, 4):
            return
        for label, value in zip(cells[::2], cells[1::2], strict=True):
            if value.name != "td":
                return
            if label.name == "th":
                continue
            key = label.get_text(strip=True)
            if not key or label.find() or line_width(key) > 12:
                return
            if key not in _FIELD_LABELS and not (value.find("b") or (styled and len(cells) == 2)):
                return
    # 旧模板可能把「站点、值、类别、值」挤在同一行。校验整张表后再拆分。
    for row, cells in zip(rows, matrix, strict=True):
        cells[0].name = "th"
        if len(cells) == 4:
            cells[2].name = "th"
            following = soup.new_tag("tr")
            following.extend(cells[2:])
            row.insert_after(following)
    # col 只由插件生成。测量时随实际可用宽度设置比例，不接受输入的宽度或样式。
    col = soup.new_tag("col")
    caption = table.find("caption", recursive=False)
    if caption:
        caption.insert_after(col)
    else:
        table.insert(0, col)


def _trim_sources(tree: BeautifulSoup) -> bool:
    """只移除模板页尾连续的资料站入口，保留演员、标签和普通链接。"""
    changed = False
    for footer in tree.find_all("footer"):
        for link in reversed(footer.find_all("a", recursive=False)):
            if link.get_text(strip=True) not in {"TMDB ↗", "豆瓣 ↗", "Bangumi ↗", "AniList ↗"}:
                break
            if any(s.get_text(strip=True) for s in link.next_siblings):
                break
            sep = link.previous_sibling
            if isinstance(sep, NavigableString):
                text = sep.rstrip(" ·｜|\n\t")
                if text:
                    sep.replace_with(text)
                else:
                    sep.extract()
            link.decompose()
            changed = True
        if not footer.get_text(strip=True):
            footer.decompose()
    return changed


def _portrait_tail(soup: BeautifulSoup, font_rem: float, side_width: float, poster_height: float) -> BeautifulSoup:
    """把长段落移到海报下方。长字段表只在完整行之间拆分，保持原先阅读顺序。"""
    below = BeautifulSoup("", "html.parser")
    tail = soup.find(["footer", "blockquote", "details", "pre", "hr"], recursive=False)
    if tail:
        for item in [tail, *tail.next_siblings]:
            below.append(item.extract())

    table = soup.find("table", recursive=False)
    if not table:
        return below
    _, head = _project(soup, font_rem, side_width)
    col = table.find("col", recursive=False)
    if col and head <= poster_height + font_rem:
        return below

    # 没有可安全拆分的行时只移动整张表，避免截断数据表或让海报右边完全空白。
    has_intro = any(s.get_text(strip=True) for s in table.previous_siblings)
    groups = table.find_all("tbody", recursive=False)
    rows = table.find_all("tr", recursive=False)
    if len(groups) == 1 and not rows:
        rows = groups[0].find_all("tr", recursive=False)
    elif groups:
        rows = []
    if col and rows and not table.find("caption"):
        remaining = poster_height - (head - _project(table, font_rem, side_width)[1])
        for index, row in enumerate(rows):
            remaining -= _project(row, font_rem, side_width)[1]
            if remaining < -font_rem and (index or has_intro):
                if index:
                    rest = soup.new_tag("table")
                    rest.append(soup.new_tag("col"))
                    if groups:
                        rest.append(soup.new_tag("tbody"))
                    (rest.tbody or rest).extend(rows[index:])
                    table.insert_after(rest)
                    table = rest
                break
        else:
            return below
    elif not has_intro:
        return below
    for item in reversed([table, *table.next_siblings]):
        below.insert(0, item.extract())
    return below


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
        if "details" in self.tags and not compact:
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
                "table{font:inherit;color:inherit;width:100%;table-layout:fixed;border-collapse:collapse}"
                "td,th{border:1px solid #8494ad70;text-align:left;padding:.22em .45em;vertical-align:top}"
            )
            if "th" in self.tags:
                rules.append("th{background:#7496c424;font-weight:500}")
            if not compact:
                rules.append("tr:nth-child(even){background:#8494ad12}")
            if self.below.startswith("<table"):
                rules.append(".r+table{margin-top:.3em}")
        if "blockquote" in self.tags:
            rules.append("blockquote{padding-left:.6em;border-left:.2em solid #5982ce}")
        return "".join(rules)

    def variants(self, font_rem: float, side_width: float = 100, poster_height: float = 0) -> Iterator["RichBody"]:
        """竖海报旁仅放标题和短字段，以下内容恢复整行。高度只计超出海报的部分。"""
        if not poster_height:
            yield self
            if len(self.text) <= 32 and "footer" not in self.tags:
                return
        soup = BeautifulSoup(self.markup, "html.parser")
        below = (_portrait_tail(soup, font_rem, side_width, poster_height)
                 if poster_height else BeautifulSoup("", "html.parser"))
        trees = (soup, below)

        def measure() -> "RichBody":
            _, head_height = _project(soup, font_rem, side_width)
            _, tail_height = _project(below, font_rem)
            first = below.find(recursive=False)
            if first and first.name == "table":
                tail_height += .3 * font_rem
            return replace(self, markup=str(soup).strip(), below=str(below).strip(),
                           tags={t.name for tree in trees for t in tree.find_all()},
                           height=max(0, head_height - poster_height) + tail_height)

        if poster_height:
            yield measure()
        for limit in (560, 160, 64, 32):
            if limit == 64:
                # 只在已有主链接时移除次要资料站入口，先尝试保留较完整的警告和详情。
                primary = self.cover_link or any(
                    a["href"] == self.link and not a.find_parent("footer")
                    for tree in trees for a in tree.find_all("a")
                )
                if primary and (_trim_sources(below) or _trim_sources(soup)):
                    yield measure()
            changed = False
            for tree in trees:
                if limit == 32:
                    for bold in tree.find_all("b"):
                        if bold.parent.name in ("td", "mark") and len(bold.parent.contents) == 1:
                            bold.unwrap()
                            changed = True
                for item in tree.find_all(string=True):
                    if len(item) > limit:
                        # 「继续阅读」从前段的断句处接着显示，不能单独截短前段。
                        if limit == 32 and item.parent.name == "blockquote":
                            following = item.parent.find_next_sibling()
                            if (following and following.name == "details" and following.summary
                                    and following.summary.get_text(strip=True) == "继续阅读"):
                                continue
                        item.replace_with(item[:limit - 1].rstrip() + "…")
                        changed = True
            if changed:
                yield measure()


def _project(soup: Tag, font_rem: float, width_rem: float = 100) -> tuple[str, float]:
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
        if tag == "table":
            col = node.find("col", recursive=False)
            if col:
                # 字段列预留左右内边距和边框。宽表不浪费空间，窄表至少留六成给值。
                label = max((line_width(th.get_text(strip=True)) / 2 for th in node.find_all("th")), default=0)
                col["width"] = f"{max(20, min(40, ceil(100 * (label + 1.25) / max(1, width))))}%"
        if tag == "tr":
            cells = node.find_all(["td", "th"], recursive=False)
            values = [" ".join(cell.stripped_strings) for cell in cells]
            spans = [int(cell.get("colspan", 1)) for cell in cells]
            columns = sum(spans) or 1
            fractions = [span / columns for span in spans]
            if len(cells) == 2 and cells[0].name == "th" and cells[1].name == "td":
                table = node.find_parent("table")
                col = table.find("col", recursive=False) if table else None
                if col:
                    first = int(col["width"][:-1]) / 100
                    fractions = [first, 1 - first]
            rows = 1
            for cell, fraction in zip(cells, fractions, strict=True):
                parts = [""]
                for child in cell.descendants:
                    if isinstance(child, NavigableString):
                        parts[-1] += child
                    elif child.name == "br":
                        parts.append("")
                rows = max(rows, sum(wraps(" ".join(part.split()), width * fraction - 1) for part in parts))
            height += 1.45 * rows + .54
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


def _fold_quote(soup: BeautifulSoup, quote: Tag) -> None:
    """将旧模板带小标题的长引用改为原生折叠区。警告和短句留在首屏。"""
    if len(quote.get_text(strip=True)) <= 64 or quote.find("mark"):
        return
    header = quote.find(recursive=False)
    if not header or header.name != "b" or not header.get_text(strip=True):
        return
    divider = header.find_next_sibling()
    if not divider or divider.name != "br":
        return
    quote.name = "details"
    divider.decompose()
    header.wrap(soup.new_tag("summary"))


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
    tables = []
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
        elif name == "table":
            tables.append((node, bool({"striped", "compact", "bordered"}.intersection(attrs))))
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
    for quote in quotes:
        _fold_quote(soup, quote)
    for table, styled in tables:
        _prepare_fields(soup, table, styled)
    text, height = _project(soup, font_rem)
    if not text and not cover:
        return None
    # 只合并内容一致的首标题。保留其他渠道的原文及媒体链接。
    if title and heading and soup.find(recursive=False) is heading and _same_heading(heading.get_text().strip(), title):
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
    return RichBody(str(soup).strip(), text, cover, link, height, {t.name for t in soup.find_all()}, cover_link)
