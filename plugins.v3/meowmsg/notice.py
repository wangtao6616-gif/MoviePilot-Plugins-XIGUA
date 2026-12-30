"""将 MoviePilot V3 的消息内容转换为 MeoW 通知和图文卡片。"""

import json
import struct
import threading
from collections import OrderedDict
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass
from html import escape
from math import ceil
from pathlib import PureWindowsPath
from time import monotonic
from typing import Any
from urllib.parse import urlsplit

from app.sdk.config import settings
from app.sdk.network import RequestUtils, SecurityUtils

from .richtext import RichBody, field_table, line_width, parse_rich_text

MP_ICON = "https://raw.githubusercontent.com/jxxghp/MoviePilot-Frontend/v3/public/android-chrome-192x192.png"
RENDER_MODES = ("auto", "rich", "html", "text")
DEFAULT_CARD_WIDTH = 260
DEFAULT_RICH_WIDTH = 89  # MeoW 列表右侧有链接图标，正文可见区域约占 HTML 视口的九成。
DEFAULT_BODY_FONT_SIZE = 11
MIN_BODY_FONT_SIZE = 9
MAX_BODY_FONT_SIZE = 20
_LINE_HEIGHT = 1.45
_POSTER_GAP_REM = 3
_ACTION_FONT_REM = 4.4
_ACTION_PADDING_REM = (1.4, 3)
_ACTION_GAP_REM = 2
_ACTION_TOP_REM = 2.4
_DEFAULT_FONT_REM = round(100 * DEFAULT_BODY_FONT_SIZE / DEFAULT_CARD_WIDTH, 2)
_PACKAGE_UNITS = 4096
_ENVELOPE_RESERVE = 384  # MeoW 组包字段不完全公开，留出余量，服务端 413 仍是最终判断
_COMPACT_UNITS = 560
_SUMMARY_SUFFIX = "\n（此通知为摘要）"
_IMAGE_HEADER_BYTES = 32 * 1024
_RATIO_CACHE_LIMIT = 256
_RATIO_CACHE: OrderedDict[str, tuple[float, float | None]] = OrderedDict()
_RATIO_LOCK = threading.Lock()


def as_mapping(value: Any) -> Mapping:
    """兼容事件字典及宿主的 Pydantic 消息对象。"""
    if isinstance(value, Mapping):
        return value
    dump = getattr(value, "model_dump", None) or getattr(value, "to_dict", None)
    result = dump() if callable(dump) else None
    return result if isinstance(result, Mapping) else {}


def clean(value: Any) -> str:
    """仅将字符串作为消息文本处理。"""
    return value.strip() if isinstance(value, str) else ""


def normalize_body_font_size(value: Any) -> int:
    """读取配置表单保存的整数字号，兼容尚无此字段的旧配置。"""
    try:
        return max(MIN_BODY_FONT_SIZE, min(MAX_BODY_FONT_SIZE, int(value)))
    except (ValueError, TypeError, OverflowError):
        return DEFAULT_BODY_FONT_SIZE


def normalize_rich_width(value: Any) -> int:
    """富文本实际占用的视口比例，与估算高度用的卡片宽度分开。"""
    try:
        return max(70, min(100, int(value)))
    except (ValueError, TypeError, OverflowError):
        return DEFAULT_RICH_WIDTH


def web_url(value: Any, *, relative: bool = False) -> str:
    """仅传递网页地址；使用 MP 对外地址补全相对路由。"""
    url = clean(value)
    if not url or "\\" in url or url.startswith("//") or any(ord(c) < 32 or ord(c) == 127 for c in url):
        return ""
    if relative and url.startswith(("/", "#/", "?")):
        url = settings.MP_DOMAIN(url) or ""
    try:
        parts = urlsplit(url)
        if (parts.scheme in ("http", "https") and parts.hostname and parts.username is None
                and not any(c.isspace() for c in parts.netloc)):
            _ = parts.port
            return url
    except ValueError:
        pass
    return ""


def clip_units(text: str, limit: int) -> str:
    """按 UTF-16 代码单元裁剪，同时保留完整的 Unicode 字符。"""
    if limit <= 0:
        return ""
    raw = text[:limit + 1].encode("utf-16-le")
    if len(raw) <= limit * 2:
        return text
    return raw[: (limit - 1) * 2].decode("utf-16-le", errors="ignore").rstrip() + "…"


def _json_units(text: str) -> int:
    """组包后的字符串长度，计入换行、引号等转义，外侧引号计入预留空间。"""
    return len(json.dumps(text, ensure_ascii=False).encode("utf-16-le")) // 2 - 2


def _body_budget(title: str, url: str, icon: str, category: str) -> int:
    """通知栏和点击数据通常各带一份正文。按两份标题估算，保留完整链接。"""
    extra = sum(_json_units(value) for value in (url, icon, category))
    return (_PACKAGE_UNITS - _ENVELOPE_RESERVE - extra) // 2 - _json_units(title or "MoviePilot")


def _fit_text(text: str, limit: int, size: Callable[[str], int] = _json_units) -> str:
    """裁剪时按实际编码或渲染后的大小计算，避免切断 emoji 或 HTML 标签。"""
    if len(text) <= limit and size(text) <= limit:
        return text
    low, high = 0, min(len(text), limit)
    while low < high:
        mid = (low + high + 1) // 2
        if size(text[:mid].rstrip() + "…") <= limit:
            low = mid
        else:
            high = mid - 1
    return text[:low].rstrip() + "…"


def _category(value: str) -> str:
    return "".join(c for c in value if c.isprintable()).strip()[:10].rstrip()


# ----------------------------------------------------------------------
# 纯 Python 轻量图片尺寸探测（仅读前 32KB 文件头，走宿主代理，零第三方依赖）
# ----------------------------------------------------------------------
def parse_image_dimensions(data: bytes) -> tuple[int, int] | None:
    """从 PNG / JPEG / WebP / GIF / BMP 文件头解析像素宽高 (width, height)。"""
    n = len(data)
    if n < 10:
        return None

    if n >= 24 and data[:8] == b"\x89PNG\r\n\x1a\n" and data[12:16] == b"IHDR":
        w, h = struct.unpack(">II", data[16:24])
        if w > 0 and h > 0:
            return w, h

    if data[:6] in (b"GIF87a", b"GIF89a"):
        w, h = struct.unpack("<HH", data[6:10])
        if w > 0 and h > 0:
            return w, h

    if n >= 26 and data[:2] == b"BM":
        w, h = struct.unpack("<ii", data[18:26])
        if w > 0 and abs(h) > 0:
            return w, abs(h)

    if n >= 30 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        chunk = data[12:16]
        if chunk == b"VP8X":
            w = 1 + int.from_bytes(data[24:27], "little")
            h = 1 + int.from_bytes(data[27:30], "little")
            if w > 0 and h > 0:
                return w, h
        elif chunk == b"VP8 " and data[23:26] == b"\x9d\x01\x2a":
            w, h = struct.unpack("<HH", data[26:30])
            w &= 0x3FFF
            h &= 0x3FFF
            if w > 0 and h > 0:
                return w, h
        elif chunk == b"VP8L" and data[20] == 0x2F:
            bits = int.from_bytes(data[21:25], "little")
            w = (bits & 0x3FFF) + 1
            h = ((bits >> 14) & 0x3FFF) + 1
            if w > 0 and h > 0:
                return w, h

    if data[:2] == b"\xff\xd8":
        i = 2
        while i + 4 <= n:
            if data[i] != 0xFF:
                i += 1
                continue
            while i < n and data[i] == 0xFF:
                i += 1
            if i >= n:
                break
            marker = data[i]
            i += 1
            if marker in (0xD8, 0xD9, 0x01) or (0xD0 <= marker <= 0xD7):
                continue
            if i + 2 > n:
                break
            seg_len = struct.unpack(">H", data[i : i + 2])[0]
            if seg_len < 2:
                break
            if 0xC0 <= marker <= 0xCF and marker not in (0xC4, 0xC8, 0xCC):
                if i + 7 <= n:
                    h, w = struct.unpack(">HH", data[i + 3 : i + 7])
                    if w > 0 and h > 0:
                        return w, h
                break
            i += seg_len

    return None


def _guess_ratio_by_hint(url: str, hint: str) -> float:
    """网络探测超时或失败时，按字段来源与 URL 关键词给出合理比例。"""
    low = url.lower()
    if url == MP_ICON or "icon" in low or "192x192" in low or "avatar" in low:
        return 1.0
    if hint == "poster" or "poster" in low:
        return 0.667
    if hint == "backdrop" or "backdrop" in low or "still" in low or "fanart" in low:
        return 1.778
    return 1.5


def _read_image_ratio(url: str, timeout: float) -> float | None:
    """只向宿主允许的图片域名请求文件头，校验时不传递路径或查询参数。"""
    parts = urlsplit(url)
    domains = set(settings.SECURITY_IMAGE_DOMAINS)
    domains.add(settings.TMDB_IMAGE_DOMAIN)
    if getattr(settings, "BANGUMI_PROXY_ENABLE", False):
        domains.add(settings.BANGUMI_IMAGE_DOMAIN)
    if not SecurityUtils.is_safe_url(
        f"{parts.scheme}://{parts.netloc}", domains, block_private=True,
        allowed_private_ranges=getattr(settings, "IMAGE_PROXY_ALLOWED_PRIVATE_RANGES", []),
    ):
        return None

    req = RequestUtils(
        timeout=timeout, verify=True, proxies=settings.PROXY,
        headers={"Range": f"bytes=0-{_IMAGE_HEADER_BYTES - 1}", "Accept-Encoding": "identity"},
    )
    with req.get_stream(url, allow_redirects=False) as response:
        if response is None or response.status_code not in (200, 206):
            return None
        buf = bytearray()
        for chunk in response.iter_content(chunk_size=8192):
            buf.extend(chunk[:_IMAGE_HEADER_BYTES - len(buf)])
            dims = parse_image_dimensions(bytes(buf))
            if dims:
                return max(0.35, min(3.5, dims[0] / dims[1]))
            if len(buf) >= _IMAGE_HEADER_BYTES:
                break
    return None


def probe_image_ratio(url: str, *, hint: str = "", timeout: float = 1.5) -> float:
    """成功缓存 1 小时，失败缓存 30 秒。失败时仍按当前消息的图片类型估算。"""
    if not url or url == MP_ICON:
        return 1.0 if url else 1.5
    with _RATIO_LOCK:
        cached = _RATIO_CACHE.get(url)
        if cached and cached[0] > monotonic():
            _RATIO_CACHE.move_to_end(url)
            return cached[1] or _guess_ratio_by_hint(url, hint)
    try:
        ratio = _read_image_ratio(url, timeout)
    except Exception:
        ratio = None
    with _RATIO_LOCK:
        _RATIO_CACHE[url] = (monotonic() + (3600 if ratio else 30), ratio)
        _RATIO_CACHE.move_to_end(url)
        while len(_RATIO_CACHE) > _RATIO_CACHE_LIMIT:
            _RATIO_CACHE.popitem(last=False)
    return ratio or _guess_ratio_by_hint(url, hint)


# ----------------------------------------------------------------------
# 按需精简 CSS + 精准高度估算 + 极简防超长渲染
# ----------------------------------------------------------------------
def _text_height_rem(
    sections: list[tuple[str, str]], font_rem: float, width_rem: float = 100,
    beside_poster_rem: float = float("inf"),
) -> float:
    """按当前字号估算换行。越过浮动海报底边后，每行可用整张卡片的宽度。"""
    narrow_cols = max(1, int(2 * width_rem / font_rem))
    full_cols = max(1, int(200 / font_rem))
    height = 0.0
    for index, (heading, content) in enumerate(sections):
        if index:
            height += 2
        for part_index, part in enumerate((heading, content)):
            if part_index and heading and content:
                height += 0.6
            for line in part.splitlines():
                remaining = max(1, line_width(line))
                while remaining > 0:
                    remaining -= narrow_cols if height < beside_poster_rem else full_cols
                    height += font_rem * _LINE_HEIGHT
    return height


@dataclass(frozen=True)
class _CardBody:
    """用同一组 rem 尺寸生成海报样式和 MeoW 的显示高度。"""

    height: float
    poster_width: float = 0
    poster_height: float = 0
    wrap: bool = False


def _measure_body(layout: str, ratio: float, sections: list[tuple[str, str]], font_rem: float) -> _CardBody:
    """短文配等比例缩略海报，长文在海报下方恢复整行宽度。"""
    if layout == "portrait":
        ratio = max(ratio, 0.35)
        max_height = min(30 / ratio, 54)
        side_width = 100 - max_height * ratio - _POSTER_GAP_REM
        text_height = _text_height_rem(sections, font_rem, side_width)
        # 短消息留一张可辨认的缩略图，普通长度的海报随文案等比收放。
        poster_height = min(max_height, max(26, text_height)) if sections else max_height
        poster_width = poster_height * ratio
        text_height = _text_height_rem(sections, font_rem, 100 - poster_width - _POSTER_GAP_REM, poster_height)
        # 还有一整行余量才居中，接近底边时由客户端自然绕排，兼容不同设备的字体度量。
        wrap = text_height + font_rem * _LINE_HEIGHT > poster_height
        return _CardBody(max(poster_height, text_height), poster_width, poster_height, wrap)

    text_height = _text_height_rem(sections, font_rem)
    if layout == "landscape":
        poster_height = min(100 / max(ratio, 0.35), 66)
        return _CardBody(poster_height + 2.4 + text_height, 100, poster_height)
    return _CardBody(text_height)


def _actions_height_rem(labels: list[str]) -> float:
    if not labels:
        return 0
    padding_y, padding_x = _ACTION_PADDING_REM
    height = _ACTION_TOP_REM
    row_width = row_height = 0.0
    for label in labels:
        text_width = line_width(" ".join(label.split())) * _ACTION_FONT_REM / 2
        width = min(100, text_width + 2 * padding_x)
        lines = max(1, ceil(text_width / (100 - 2 * padding_x)))
        button_height = lines * _ACTION_FONT_REM * _LINE_HEIGHT + 2 * padding_y
        if row_width and row_width + _ACTION_GAP_REM + width > 100:
            height += row_height + _ACTION_GAP_REM
            row_width = row_height = 0.0
        row_width += (_ACTION_GAP_REM if row_width else 0) + width
        row_height = max(row_height, button_height)
    return height + row_height


def _action_labels(buttons: list[tuple[str, str]], extra_image: tuple[str, str] | None) -> list[str]:
    labels = [label for label, _ in buttons]
    if extra_image:
        labels.insert(0, f"{extra_image[0]} ⇄")
    return labels


def estimate_html_height(
    layout: str,
    ratio: float,
    sections: list[tuple[str, str]],
    action_labels: list[str],
    *,
    card_width: int = DEFAULT_CARD_WIDTH,
    fixed_height: int = 0,
    font_rem: float = _DEFAULT_FONT_REM,
    rich_height: float = 0,
    rich_width: int | None = None,
) -> int:
    """按卡片实际使用的字号、正文、海报及按钮估算 MeoW htmlHeight。"""
    if fixed_height and fixed_height > 0:
        return max(100, min(1200, int(fixed_height)))

    cw = max(180, min(500, int(card_width or DEFAULT_CARD_WIDTH)))
    body = _measure_body(layout, ratio, sections, font_rem)
    # 富文本的字号、海报和间距都按可见宽度换算成 vw，高度也要按同一比例换算。
    total_height = 2 + body.height + rich_height + _actions_height_rem(action_labels)
    if rich_width is not None:
        total_height = (total_height + font_rem * .8) * normalize_rich_width(rich_width) / 100
    else:
        total_height += font_rem * _LINE_HEIGHT
    return max(32, ceil(total_height * cw / 100))


def _lockscreen_preview(text: str, *, has_picture: bool) -> str:
    """构造无 HTML 标签的锁屏推送摘要，并用零宽占位换行把 <style> 挤出锁屏预览区。"""
    compact = " ".join(line.strip() for line in text.splitlines() if line.strip())
    if not compact:
        compact = "[海报图文消息]" if has_picture else "点击查看详情"
    preview = escape(clip_units(compact, 72), quote=False)
    return f"{preview}\n\u200b\n\u200b\n\u200b\n"


def _build_css(
    layout: str, body: _CardBody, font_rem: float, sections: list[tuple[str, str]],
    action_labels: list[str], *, has_extra: bool, compact: bool, rich: RichBody | None = None,
    rich_width: int = DEFAULT_RICH_WIDTH,
) -> str:
    """完整与极简卡片共享字号、海报尺寸和深色模式，只携带当前版式用到的规则。"""
    # 富文本直接按视口百分比布局，避免小屏 WebView 将 1vw 的根字号放大到最小字号。
    def size(value: float) -> str:
        return f"{value * rich_width / 100:.4g}vw" if rich else f"{value:.4g}rem"

    bounds = f"width:{rich_width}%;" if rich else ""
    rules = [
        "html{overflow-x:hidden}" if rich else "html{font-size:1vw}",
        "body{margin:0;font-size:0;line-height:0;color:transparent}",
        (f".c{{{bounds}font:{size(font_rem)}/{_LINE_HEIGHT} sans-serif;color:#222;overflow-wrap:anywhere;"
         f"-webkit-text-size-adjust:100%;padding:{size(1)} 0}}"),
    ]
    if rich:
        rules.append(rich.styles(compact))
    if (not compact or rich) and sections:
        rules.append(".s{white-space:pre-line}")
        if len(sections) > 1:
            rules.append(f".s+.s{{margin-top:{size(2)}}}")
        if any(heading for heading, _ in sections):
            rules.append(f".h{{font-weight:600}}.h+.b{{margin-top:{size(.6)}}}")
    if layout == "portrait":
        limit = ""
        if body.wrap:
            rules.append(f".r{{display:flow-root}}.r>:first-child{{float:left;margin-right:{_POSTER_GAP_REM}rem}}")
        else:
            rules.append(f".r{{display:flex;align-items:center;gap:{size(_POSTER_GAP_REM)}}}.t{{min-width:0;flex:1}}")
            if not rich:
                reserved = 2 + _actions_height_rem(action_labels)
                limit = f"max-height:max(12rem,100vh - {reserved:.4g}rem);"
        rules.append(
            f".p{{width:{size(body.poster_width)};height:{size(body.poster_height)};{limit}"
            f"display:block;object-fit:contain;border-radius:{size(2)}}}"
        )
    elif layout == "landscape":
        fit = "contain" if rich else "cover"
        width = "100%" if rich else "min(100%,100rem)"
        rules.append(
            f".p{{width:{width};height:{size(body.poster_height)};object-fit:{fit};"
            f"border-radius:{size(3)};margin:0 auto {size(2.4)};display:block}}"
        )
    if action_labels:
        padding_y, padding_x = _ACTION_PADDING_REM
        rules.append(
            f".g{{display:flex;flex-wrap:wrap;gap:{size(_ACTION_GAP_REM)};margin-top:{size(_ACTION_TOP_REM)}}}"
            f".k{{display:inline-block;padding:{size(padding_y)} {size(padding_x)};border-radius:{size(2)};background:#f2effd;"
            f"color:#6c47ff;text-decoration:none;font-size:{size(_ACTION_FONT_REM)};font-weight:500}}"
        )
    if has_extra:
        rules.append(
            "#w,.v,#w:checked+div{display:none}#w:checked~.v{display:block}"
            ".v img{width:100%;max-height:calc(100vh - 14rem);object-fit:contain;"
            "border-radius:3rem;display:block;margin-bottom:2rem}"
        )
    dark = ".c{color:#eee}" + (".k{background:#32285a;color:#d6ccff}" if action_labels else "")
    if rich and rich.tags & {"a", "summary"}:
        dark += "a,summary{color:#95bcff}"
    rules.append(f"@media(prefers-color-scheme:dark){{{dark}}}")
    return "".join(rules)


def _render_sections(sections: list[tuple[str, str]]) -> str:
    parts: list[str] = []
    for heading, content in sections:
        block: list[str] = []
        if heading:
            block.append(f'<div class=h>{escape(heading)}</div>')
        if content:
            block.append(f'<div class=b>{escape(content)}</div>')
        if block:
            parts.append(f'<div class=s>{"".join(block)}</div>')
    return "".join(parts)


def render_html(
    layout: str,
    picture: str,
    sections: list[tuple[str, str]],
    buttons: list[tuple[str, str]],
    *,
    extra_image: tuple[str, str] | None = None,
    preview_text: str = "",
    ratio: float = 2 / 3,
    font_rem: float = _DEFAULT_FONT_REM,
    compact: bool = False,
    rich: RichBody | None = None,
    rich_width: int = DEFAULT_RICH_WIDTH,
) -> str:
    """构建带锁屏摘要的 HTML 卡片，按 WebView 可用宽度排版。"""
    body = _measure_body(layout, ratio, [] if rich else sections, font_rem)
    if rich:
        sec_html = rich.markup
    else:
        sec_html = escape(sections[0][1]) if compact else _render_sections(sections)

    if picture and layout in ("portrait", "landscape"):
        img = f'<img class=p src="{escape(picture)}">'
        if rich and rich.cover_link:
            img = f'<a href="{escape(rich.cover_link)}">{img}</a>'
        if extra_image:
            img = f'<label for=w>{img}</label>'
        if layout == "portrait":
            main_body = f'<div class=r>{img}<div class=t>{sec_html}</div></div>'
        else:
            main_body = f"{img}{sec_html}"
    else:
        main_body = sec_html
    if rich:
        main_body += rich.below + _render_sections(sections)

    action_labels = _action_labels(buttons, extra_image)
    actions: list[str] = []
    if extra_image:
        actions.append(f'<label class=k for=w>{escape(action_labels[0])}</label>')
    for label, url in buttons:
        actions.append(f'<a class=k href="{escape(url)}">{escape(label)}</a>')
    act_html = f'<div class=g>{"".join(actions)}</div>' if actions else ""

    if extra_image:
        _, alt_url = extra_image
        content = (
            '<input id=w type=checkbox>'
            f'<div>{main_body}{act_html}</div>'
            f'<div class=v><label for=w><img src="{escape(alt_url)}"></label>'
            '<label class=k for=w>↩ 返回</label></div>'
        )
    else:
        content = f"{main_body}{act_html}"

    css = _build_css(
        layout, body, font_rem, sections, action_labels, has_extra=bool(extra_image), compact=compact, rich=rich,
        rich_width=rich_width,
    )
    preview = _lockscreen_preview(preview_text, has_picture=bool(picture))
    viewport = '<meta name=viewport content="width=device-width,initial-scale=1">' if rich else ""
    if rich and (rich.cover_link or "a" in rich.tags or buttons):
        # 向支持新窗口的客户端请求单独打开链接，避免在卡片内直接加载整个详情页。
        viewport += "<base target=_blank>"
    return f"{preview}{viewport}<style>{css}</style><div class=c>{content}</div>"


def _mini_text(text: str) -> str:
    return clip_units(" ".join(text.split()), 90)


def render_mini_image_html(
    layout: str, picture: str, text: str, *,
    ratio: float = 2 / 3, font_rem: float = _DEFAULT_FONT_REM,
) -> str:
    """413 时使用短摘要和同一套海报排版重试。"""
    return render_html(
        layout, picture, [("", _mini_text(text))], [],
        ratio=ratio, font_rem=font_rem, preview_text=text, compact=True,
    )


@dataclass
class Notice:
    """同一条通知的标题、纯文本回退、HTML 正文、极简保图 HTML 及点击目标。"""

    title: str
    text: str
    html: str
    html_height: int
    url: str
    category: str
    icon_url: str = MP_ICON
    layout: str = "text"
    mini_html: str = ""
    mini_height: int = 160
    mini_layout: str = ""

    @property
    def mode_label(self) -> str:
        mapping = {
            "portrait": "左图右文",
            "landscape": "上图下文",
            "rich": "通知富文本",
            "html": "富文本卡片",
            "text": "纯文本",
        }
        return mapping.get(self.layout, "纯文本")

    def title_for(self, tier: str) -> str:
        title = self.title or "MoviePilot"
        return title if tier == "full" else _fit_text(title, 72)

    def payload(self, *, tier: str = "full") -> tuple[dict, dict]:
        """摘要按可用空间保留正文。收到 413 后使用更短的 compact 版本。"""
        title = self.title_for(tier)
        url = self.url
        icon = self.icon_url or MP_ICON
        category = _category(self.category)
        short_links = tier in ("mini_html", "compact")
        if tier == "summary":
            short_links = _body_budget(title, url, icon, category) - _json_units(_SUMMARY_SUFFIX) < _COMPACT_UNITS
        if short_links:
            # 不能从中间截断链接，否则会破坏签名或跳转目标。
            if _json_units(url) > 350:
                url = ""
            if _json_units(icon) > 350:
                icon = MP_ICON
        if tier == "mini_html" and self.mini_html:
            body = self.mini_html
            params = {"msgType": "html", "htmlHeight": self.mini_height}
        elif tier in ("summary", "compact"):
            limit = _COMPACT_UNITS
            if tier == "summary":
                limit = _body_budget(title, url, icon, category) - _json_units(_SUMMARY_SUFFIX)
            body = _fit_text(self.text or title, limit) + _SUMMARY_SUFFIX
            params = {}
        else:
            body = self.html or self.text or title
            params = {"msgType": "html", "htmlHeight": self.html_height} if self.html else {}

        payload = {"title": title, "msg": body, "imgUrl": icon}
        if category:
            payload["category"] = category
        if url:
            payload["url"] = url
        return payload, params

    def delivery_tiers(self) -> Iterator[str]:
        """跳过预计超限的版本。调用方仅在服务端明确返回 413 时继续迭代。"""
        attempted = False
        for tier, available in (("full", self.html or self.layout == "text"), ("mini_html", self.mini_html)):
            if not available:
                continue
            payload, _ = self.payload(tier=tier)
            budget = _body_budget(
                payload["title"], payload.get("url", ""), payload["imgUrl"], payload.get("category", ""),
            )
            if len(payload["msg"]) <= budget and _json_units(payload["msg"]) <= budget:
                attempted = True
                yield tier
        if not attempted and _json_units(self.text[:_COMPACT_UNITS + 1]) > _COMPACT_UNITS:
            yield "summary"
        yield "compact"


def _fit_sections_to_budget(
    layout: str,
    picture: str,
    sections: list[tuple[str, str]],
    buttons: list[tuple[str, str]],
    extra_image: tuple[str, str] | None,
    preview_text: str,
    *,
    ratio: float,
    font_rem: float,
    budget: int,
) -> tuple[str, list[tuple[str, str]], list[str]]:
    """尽量保留双图和正文。空间不足时先合并段落，再裁剪文字或减少按钮。"""
    if budget <= len(picture):
        return "", [], []
    options = [(buttons, extra_image)]
    if len(buttons) > 1:
        options.append((buttons[:1], extra_image))
    if extra_image:
        options.append((buttons[:1], None))
        if buttons:
            options.append(([], extra_image))
    if buttons:
        options.append(([], None))
    for used_buttons, extra in options:
        if sum(len(label) + len(url) for label, url in used_buttons) + len(extra[1] if extra else "") > budget:
            continue

        def render(blocks: list[tuple[str, str]], preview: str, actions=used_buttons, secondary=extra) -> str:
            return render_html(
                layout, picture, blocks, actions,
                extra_image=secondary, preview_text=preview, ratio=ratio, font_rem=font_rem,
            )

        labels = _action_labels(used_buttons, extra)
        if len(preview_text) <= budget:
            html = render(sections, preview_text)
            if _json_units(html) <= budget:
                return html, sections, labels

        def size(text: str) -> int:
            return _json_units(render([("", text)], text))

        # 若只剩锁屏预览都放不下的空间，先减少操作按钮或副图。
        if size(clip_units(preview_text, 72)) > budget:
            continue
        fitted = _fit_text(preview_text, budget, size)
        blocks = [("", fitted)]
        return render(blocks, fitted), blocks, labels
    return "", [], []


def _fit_rich_to_budget(
    rich: RichBody, picture: str, notes: list[tuple[str, str]], buttons: list[tuple[str, str]],
    preview: str, *, layout: str, ratio: float, font_rem: float, budget: int, rich_width: int,
) -> tuple[str, list[str], float]:
    """先精简样式和按钮，再缩短文字，装不下时交给原图文回退。"""
    if len(picture) >= budget:
        return "", [], 0
    options = [(buttons, False), (buttons, True)]
    if buttons:
        options.append(([], True))
    side_width, poster_height = 100, 0
    if layout == "portrait":
        poster = _measure_body(layout, ratio, [], font_rem)
        side_width = 100 - poster.poster_width - _POSTER_GAP_REM
        poster_height = poster.poster_height
    for body in rich.variants(font_rem, side_width, poster_height):
        if len(body.markup) + len(body.below) + len(picture) > budget:
            continue
        for actions, compact in options:
            html = render_html(
                layout, picture, notes, actions,
                preview_text=preview, ratio=ratio, font_rem=font_rem, compact=compact, rich=body,
                rich_width=rich_width,
            )
            if _json_units(html) <= budget:
                return html, _action_labels(actions, None), body.height
    return "", [], 0


def _structured_body(content: Mapping, title: str) -> tuple[str, list[tuple[str, str]], str]:
    """按宿主的字段、链接、段落、页脚顺序生成手机卡片和无标记的文字回退。"""
    def items(key: str) -> Iterator[Mapping]:
        values = content.get(key)
        if isinstance(values, (list, tuple)):
            for item in values:
                yield as_mapping(item)

    def literal(value: str) -> str:
        return escape(value, quote=False).replace("\n", "<br>")

    sections: list[tuple[str, str]] = []
    parts: list[str] = []
    subtitle = clean(content.get("title"))
    if subtitle and subtitle != title:
        sections.append((subtitle, ""))
        parts.append(f"<p><b>{literal(subtitle)}</b></p>")

    # 沿用小屏上一行一个字段的布局。整行字段独立成段，竖海报时移至海报下方。
    fields = []
    rows = []
    for field in items("fields"):
        label, value = clean(field.get("label")), clean(field.get("value"))
        if not label and not value:
            continue
        fields.append(f"{label}：{value}" if label and value else label or value)
        if field.get("full_width") or not (label and value):
            if rows:
                parts.append("<table>" + "".join(rows) + "</table>")
                rows.clear()
            heading = f"<b>{literal(label)}</b>" if label else ""
            parts.append(f"<blockquote>{heading}{'<br>' if label and value else ''}{literal(value)}</blockquote>")
        else:
            rows.append(f"<tr><th>{literal(label)}</th><td>{literal(value)}</td></tr>")
    if rows:
        parts.append("<table>" + "".join(rows) + "</table>")
    if fields:
        sections.append(("", "\n".join(fields)))

    links = []
    primary = ""
    for link in items("links"):
        # NotificationLink 仅接受绝对地址，不能把本地路径或带凭据的链接补全后外发。
        url = web_url(link.get("url"))
        if not url or url != link.get("url") or any(c.isspace() for c in url) or urlsplit(url).port == 0:
            continue
        primary = primary or url
        label = clean(link.get("label")) or url
        links.append(f'<a href="{escape(url)}">{literal(label)}</a>')
        sections.append(("", f"{label}：{url}" if label != url else url))
    if links:
        parts.append("<p>" + " · ".join(links) + "</p>")

    footer = clean(content.get("footer"))
    extended = bool(fields or links or footer)
    for block in items("blocks"):
        heading, text = clean(block.get("title")), clean(block.get("text"))
        if not heading and not text:
            continue
        sections.append((heading, text))
        if block.get("collapsed") and text:
            extended = True
            parts.append(f"<details><summary>{literal(heading) or '查看详情'}</summary>{literal(text)}</details>")
        else:
            lines = [f"<b>{literal(heading)}</b>"] if heading else []
            if text:
                lines.append(literal(text))
            parts.append("<p>" + "<br>".join(lines) + "</p>")
    if footer:
        sections.append(("", footer))
        parts.append(f"<footer>{literal(footer)}</footer>")
    # 旧版只有普通段落时保留原先的自动纯文本、双图与段落排版。
    return "".join(parts) if extended else "", sections, primary


def build_notice(
    data: Mapping,
    category: str,
    *,
    render_mode: str = "auto",
    layout_mode: str = "auto",
    image_priority: str = "poster",
    card_width: int = DEFAULT_CARD_WIDTH,
    rich_width: int = DEFAULT_RICH_WIDTH,
    body_font_size: int = DEFAULT_BODY_FONT_SIZE,
    html_height: int = 0,
    icon_url: str = "",
) -> Notice | None:
    """优先显示宿主富文本，保留普通正文用于锁屏、原生文本模式与超限回退。"""
    mode = render_mode if render_mode in RENDER_MODES else "auto"
    card_width = max(180, min(500, int(card_width or DEFAULT_CARD_WIDTH)))
    font_rem = round(100 * normalize_body_font_size(body_font_size) / card_width, 2)
    source = clean(data.get("rich_message"))
    fmt = clean(data.get("rich_message_format")).lower()
    plain = clean(data.get("text"))
    if mode == "rich" and not source and not data.get("rich_content"):
        source, fmt = field_table(plain), "html"
    structured = as_mapping(data.get("rich_content"))
    title = clean(data.get("title")) or clean(structured.get("title"))
    template = parse_rich_text(
        source, fmt, resolve=lambda url: web_url(url, relative=True), font_rem=font_rem, title=title,
    )
    sections: list[tuple[str, str]] = []
    structured_link = ""
    if structured and not template:
        markup, sections, structured_link = _structured_body(structured, title)
        if markup:
            if mode != "text":
                template = parse_rich_text(markup, "html", resolve=web_url, font_rem=font_rem, title=title)
            if plain:
                # text 是宿主指定的纯文本，避免将宿主生成的相同字段和段落重复展示。
                sections = [("", plain)]

    if not any(content for _, content in sections):
        fallback = plain or (template.text if template else "")
        if fallback and fallback != "\n".join(heading for heading, _ in sections):
            sections.append(("", fallback))

    notes_start = len(sections)
    caption = clean(data.get("voice_caption"))
    if caption and all(caption != content for _, content in sections):
        sections.append(("", caption))
    if data.get("file_path"):
        name = PureWindowsPath(clean(data.get("file_name")) or clean(data["file_path"])).name
        sections.append(("", f"附件：{name or '文件'}（请在原渠道查看）"))
    if data.get("voice_path"):
        sections.append(("", "语音请在原渠道收听"))

    image_ref = clean(data.get("image"))
    native = bool(data.get("native_image"))
    image = web_url(image_ref, relative=not native or image_ref.startswith(("/api/", "/static/")))
    poster = web_url(data.get("poster"), relative=True)
    backdrop = web_url(data.get("backdrop"), relative=True)

    prefer_image = native or image_priority == "image"
    ordered = (
        [(image, "image"), (poster, "poster"), (backdrop, "backdrop")]
        if prefer_image
        else [(poster, "poster"), (image, "image"), (backdrop, "backdrop")]
    )
    candidates: list[tuple[str, str]] = []
    seen_urls: set[str] = set()
    for url, kind in ordered:
        if url and url not in seen_urls:
            seen_urls.add(url)
            candidates.append((url, kind))

    picture, picture_kind = candidates[0] if candidates else ("", "")
    other, other_kind = candidates[1] if len(candidates) > 1 else ("", "")
    if template and template.cover and not (native and image):
        picture = template.cover
        picture_kind = "poster" if picture == poster and picture != backdrop else "backdrop"
        other = ""

    if (image_ref and not image and native) or (not picture and (image_ref or data.get("poster") or data.get("backdrop"))):
        sections.append(("", "图片请在 MoviePilot 中查看"))

    extra_image: tuple[str, str] | None = None
    if other and other != picture:
        extra_label = "切换海报" if other_kind == "poster" else "切换配图"
        extra_image = (extra_label, other)

    link = web_url(data.get("link"), relative=True) or (template.link if template else structured_link)
    buttons: list[tuple[str, str]] = []
    for row in data.get("buttons") or []:
        if not isinstance(row, (list, tuple)):
            continue
        for button in row:
            item = as_mapping(button)
            target = web_url(item.get("url"), relative=True)
            label = clean(item.get("text"))
            if target:
                buttons.append((label or "打开链接", target))
            elif label and item.get("callback_data"):
                sections.append(("", f"{label}（请在原渠道操作）"))

    if not (title or sections or picture or link or buttons):
        return None

    text_blocks: list[str] = []
    for heading, content in sections:
        if heading and content:
            text_blocks.append(f"▸ {heading}\n{content}")
        elif heading:
            text_blocks.append(f"▸ {heading}")
        elif content:
            text_blocks.append(content)
    text = "\n\n".join(text_blocks)
    if not text:
        text = title or ("查看图片" if picture else "打开链接")
        if not picture:
            sections = [("", text)]

    target = link or (image if native else "") or picture
    if not target and buttons:
        target = buttons[0][1]
    final_icon = web_url(icon_url) or MP_ICON
    category = _category(category)

    use_html = mode != "text" and (mode == "html" or bool(template or picture or buttons))

    html = ""
    mini_html = ""
    calc_height = 0
    mini_height = 160
    mini_layout = ""
    final_layout = "text"

    if use_html and len(picture) < _PACKAGE_UNITS // 2:
        ratio = probe_image_ratio(picture, hint=picture_kind) if picture else 1.5
        budget = _body_budget(title, target, final_icon, category)
        layout = "html"
        if picture:
            layout = layout_mode if layout_mode in ("portrait", "landscape") else (
                "portrait" if ratio < 1.1 else "landscape"
            )
        rich_height = 0
        if template:
            used_sections = sections[notes_start:]
            html, action_labels, rich_height = _fit_rich_to_budget(
                template, picture, used_sections, buttons, text, ratio=ratio, font_rem=font_rem, budget=budget,
                layout=layout, rich_width=normalize_rich_width(rich_width),
            )
        if html:
            final_layout = "rich"
            # 附件等提示在富文本之后使用整行，不能与左侧海报重叠计算。
            rich_height += _text_height_rem(used_sections, font_rem)
            used_sections = []
        else:
            final_layout = layout
            html, used_sections, action_labels = _fit_sections_to_budget(
                layout, picture, sections, buttons, extra_image, text,
                ratio=ratio, font_rem=font_rem, budget=budget,
            )
        calc_height = estimate_html_height(
            layout,
            ratio,
            used_sections,
            action_labels,
            card_width=card_width,
            fixed_height=html_height,
            font_rem=font_rem,
            rich_height=rich_height,
            rich_width=rich_width if final_layout == "rich" else None,
        )
        if picture:
            mini_layout = layout
            mini_html = render_mini_image_html(
                layout, picture, text, ratio=ratio, font_rem=font_rem,
            )
            mini_height = estimate_html_height(
                layout,
                ratio,
                [("", _mini_text(text))],
                [],
                card_width=card_width,
                fixed_height=html_height,
                font_rem=font_rem,
            )

    return Notice(
        title=title,
        text=text,
        html=html,
        html_height=calc_height,
        url=target,
        category=category,
        icon_url=final_icon,
        layout=final_layout,
        mini_html=mini_html,
        mini_height=mini_height,
        mini_layout=mini_layout,
    )
