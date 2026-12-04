"""将 MoviePilot V3 的消息内容转换为 MeoW 通知和图文卡片。"""

import struct
import threading
from collections import OrderedDict
from collections.abc import Mapping
from dataclasses import dataclass
from html import escape
from math import ceil
from pathlib import PureWindowsPath
from typing import Any
from urllib.parse import urlsplit

from app.sdk.config import settings
from app.sdk.network import RequestUtils

MP_ICON = "https://raw.githubusercontent.com/jxxghp/MoviePilot-Frontend/v3/public/android-chrome-192x192.png"
DEFAULT_CARD_WIDTH = 260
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
_HTML_MSG_BUDGET = 1450  # UTF-16 代码单元，给消息包中的另一份正文、标题与链接留出空间
_RATIO_CACHE_LIMIT = 256
_RATIO_CACHE: OrderedDict[str, float] = OrderedDict()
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
    raw = text.encode("utf-16-le")
    if len(raw) <= limit * 2:
        return text
    return raw[: (limit - 1) * 2].decode("utf-16-le", errors="ignore").rstrip() + "…"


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


def probe_image_ratio(url: str, *, hint: str = "", timeout: float = 1.5) -> float:
    """轻量探测图片宽高比 (width / height)，带线程安全内存缓存。"""
    if not url:
        return 1.5
    if url == MP_ICON:
        return 1.0
    with _RATIO_LOCK:
        cached = _RATIO_CACHE.get(url)
        if cached is not None:
            _RATIO_CACHE.move_to_end(url)
            return cached

    ratio: float | None = None
    response = None
    try:
        proxies = getattr(settings, "PROXY", None)
        req = RequestUtils(timeout=timeout, proxies=proxies, headers={"Range": "bytes=0-32767"})
        response = req.get_res(url, stream=True)
        if response is not None and 200 <= getattr(response, "status_code", 0) < 300:
            buf = bytearray()
            for chunk in response.iter_content(chunk_size=8192):
                if not chunk:
                    continue
                buf.extend(chunk)
                dims = parse_image_dimensions(bytes(buf))
                if dims is not None:
                    w, h = dims
                    ratio = max(0.35, min(3.5, w / h))
                    break
                if len(buf) >= 65536:
                    break
    except Exception:
        ratio = None
    finally:
        if response is not None:
            try:
                response.close()
            except Exception:
                pass

    if ratio is None:
        return _guess_ratio_by_hint(url, hint)

    with _RATIO_LOCK:
        _RATIO_CACHE[url] = ratio
        _RATIO_CACHE.move_to_end(url)
        while len(_RATIO_CACHE) > _RATIO_CACHE_LIMIT:
            _RATIO_CACHE.popitem(last=False)
    return ratio


# ----------------------------------------------------------------------
# 按需精简 CSS + 精准高度估算 + 极简防超长渲染
# ----------------------------------------------------------------------
def _line_width(line: str) -> float:
    """以半个字号为单位估宽。西文字母平均略宽于半个字号，长链接需计入这部分宽度。"""
    return sum(1.1 if ch.isascii() else 2 for ch in line)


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
                remaining = max(1, _line_width(line))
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
        text_width = _line_width(" ".join(label.split())) * _ACTION_FONT_REM / 2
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
) -> int:
    """按卡片实际使用的字号、正文、海报及按钮估算 MeoW htmlHeight。"""
    if fixed_height and fixed_height > 0:
        return max(100, min(1200, int(fixed_height)))

    cw = max(180, min(500, int(card_width or DEFAULT_CARD_WIDTH)))
    body = _measure_body(layout, ratio, sections, font_rem)
    # 给 WebView 的字体和换行差异留一行余量。副图沿用主视图分配到的高度。
    total_height = 2 + body.height + _actions_height_rem(action_labels) + font_rem * _LINE_HEIGHT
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
    action_labels: list[str], *, has_extra: bool, compact: bool,
) -> str:
    """完整与极简卡片共享字号、海报尺寸和深色模式，只携带当前版式用到的规则。"""
    rules = [
        # MeoW 的 WebView 可能整体缩放宽视口。用相对宽度保持图文比例。
        "html{font-size:1vw}",
        "body{margin:0;font-size:0;line-height:0;color:transparent}",
        f".c{{font:{font_rem:g}rem/{_LINE_HEIGHT} sans-serif;color:#222;overflow-wrap:anywhere;"
        "-webkit-text-size-adjust:100%;padding:1rem 0}",
    ]
    if not compact:
        rules.append(".s{white-space:pre-line}")
        if len(sections) > 1:
            rules.append(".s+.s{margin-top:2rem}")
        if any(heading for heading, _ in sections):
            rules.append(".h{font-weight:600}.h+.b{margin-top:.6rem}")
    if layout == "portrait":
        limit = ""
        if body.wrap:
            rules.append(f".r{{display:flow-root}}.r>:first-child{{float:left;margin-right:{_POSTER_GAP_REM}rem}}")
        else:
            rules.append(f".r{{display:flex;align-items:center;gap:{_POSTER_GAP_REM}rem}}.t{{min-width:0;flex:1}}")
            reserved = 2 + _actions_height_rem(action_labels)
            limit = f"max-height:max(12rem,100vh - {reserved:.4g}rem);"
        rules.append(
            f".p{{width:{body.poster_width:.4g}rem;height:{body.poster_height:.4g}rem;{limit}"
            "display:block;object-fit:contain;border-radius:2rem}"
        )
    elif layout == "landscape":
        rules.append(
            f".p{{width:min(100%,100rem);height:{body.poster_height:.4g}rem;object-fit:cover;"
            "border-radius:3rem;margin:0 auto 2.4rem;display:block}"
        )
    if action_labels:
        padding_y, padding_x = _ACTION_PADDING_REM
        rules.append(
            f".g{{display:flex;flex-wrap:wrap;gap:{_ACTION_GAP_REM}rem;margin-top:{_ACTION_TOP_REM}rem}}"
            f".k{{display:inline-block;padding:{padding_y}rem {padding_x}rem;border-radius:2rem;background:#f2effd;"
            f"color:#6c47ff;text-decoration:none;font-size:{_ACTION_FONT_REM}rem;font-weight:500}}"
        )
    if has_extra:
        rules.append(
            "#w,.v,#w:checked+div{display:none}#w:checked~.v{display:block}"
            ".v img{width:100%;max-height:calc(100vh - 14rem);object-fit:contain;"
            "border-radius:3rem;display:block;margin-bottom:2rem}"
        )
    dark = ".c{color:#eee}" + (".k{background:#32285a;color:#d6ccff}" if action_labels else "")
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
) -> str:
    """构建带锁屏摘要的 HTML 卡片，按 WebView 可用宽度排版。"""
    body = _measure_body(layout, ratio, sections, font_rem)
    sec_html = escape(sections[0][1]) if compact else _render_sections(sections)

    if picture and layout in ("portrait", "landscape"):
        img = f'<img class=p src="{escape(picture)}">'
        if extra_image:
            img = f'<label for=w>{img}</label>'
        if layout == "portrait":
            main_body = f'<div class=r>{img}<div class=t>{sec_html}</div></div>'
        else:
            main_body = f"{img}{sec_html}"
    else:
        main_body = sec_html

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
        layout, body, font_rem, sections, action_labels, has_extra=bool(extra_image), compact=compact,
    )
    preview = _lockscreen_preview(preview_text, has_picture=bool(picture))
    return f"{preview}<style>{css}</style><div class=c>{content}</div>"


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

    @property
    def mode_label(self) -> str:
        mapping = {
            "portrait": "左图右文",
            "landscape": "上图下文",
            "html": "富文本卡片",
            "text": "纯文本",
        }
        return mapping.get(self.layout, "纯文本")

    def payload(self, *, tier: str = "full") -> tuple[dict, dict]:
        """tier: full(完整卡片) -> mini_html(极简保图卡片) -> compact(纯文本摘要)。"""
        title = self.title or "MoviePilot"
        url = self.url
        if tier == "mini_html" and self.mini_html:
            title = clip_units(title, 72)
            body = self.mini_html
            url = url if len(url.encode("utf-8")) <= 300 else ""
            params = {"msgType": "html", "htmlHeight": self.mini_height}
        elif tier == "compact":
            title = clip_units(title, 72)
            body = clip_units(self.text or title, 560) + "\n（此通知为摘要）"
            url = url if len(url.encode("utf-8")) <= 350 else ""
            params = {}
        else:
            body = self.html or self.text or title
            params = {"msgType": "html", "htmlHeight": self.html_height} if self.html else {}

        payload = {"title": title, "msg": body, "imgUrl": self.icon_url or MP_ICON}
        if self.category:
            category = "".join(c for c in self.category if c.isprintable()).strip()[:10]
            if category:
                payload["category"] = category
        if url:
            payload["url"] = url
        return payload, params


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
) -> tuple[str, list[tuple[str, str]], list[str]]:
    """超预算时先缩短正文，再去掉副图，返回实际参与高度计算的内容。"""
    trimmed_sections = [
        (clip_units(h, 40) if h else "", clip_units(c, 160) if c else "")
        for h, c in sections[:4]
    ]
    for used_sections, used_buttons, extra in (
        (sections, buttons, extra_image),
        (trimmed_sections, buttons[:2], extra_image),
        (trimmed_sections[:2], buttons[:1], None),
    ):
        html = render_html(
            layout, picture, used_sections, used_buttons,
            extra_image=extra, preview_text=preview_text, ratio=ratio, font_rem=font_rem,
        )
        if len(html.encode("utf-16-le")) // 2 <= _HTML_MSG_BUDGET:
            break
    return html, used_sections, _action_labels(used_buttons, extra)


def build_notice(
    data: Mapping,
    category: str,
    *,
    render_mode: str = "auto",
    layout_mode: str = "auto",
    image_priority: str = "poster",
    card_width: int = DEFAULT_CARD_WIDTH,
    body_font_size: int = DEFAULT_BODY_FONT_SIZE,
    html_height: int = 0,
    icon_url: str = "",
) -> Notice | None:
    """解析 V3 通知并按图片真实比例自动选择「左图右文 / 上图下文 / 原生纯文本」。"""
    rich = as_mapping(data.get("rich_content"))
    title = clean(data.get("title")) or clean(rich.get("title"))
    sections: list[tuple[str, str]] = []
    if clean(rich.get("title")) and clean(rich["title"]) != title:
        sections.append((clean(rich["title"]), ""))
    for block in rich.get("blocks") or []:
        item = as_mapping(block)
        heading, content = clean(item.get("title")), clean(item.get("text"))
        if heading or content:
            sections.append((heading, content))

    if not any(content for _, content in sections):
        fallback = clean(data.get("text")) or clean(data.get("rich_message"))
        if fallback and fallback != "\n".join(heading for heading, _ in sections):
            sections.append(("", fallback))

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

    if (image_ref and not image and native) or (not picture and (image_ref or data.get("poster") or data.get("backdrop"))):
        sections.append(("", "图片请在 MoviePilot 中查看"))

    extra_image: tuple[str, str] | None = None
    if other and other != picture:
        extra_label = "切换海报" if other_kind == "poster" else "切换配图"
        extra_image = (extra_label, other)

    link = web_url(data.get("link"), relative=True)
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

    mode = render_mode if render_mode in ("auto", "html", "text") else "auto"
    use_html = (mode == "html") or (mode == "auto" and bool(picture or buttons))

    html = ""
    mini_html = ""
    calc_height = 0
    mini_height = 160
    final_layout = "text"

    if use_html:
        card_width = max(180, min(500, int(card_width or DEFAULT_CARD_WIDTH)))
        font_rem = round(100 * normalize_body_font_size(body_font_size) / card_width, 2)
        ratio = probe_image_ratio(picture, hint=picture_kind) if picture else 1.5
        if picture:
            if layout_mode == "portrait":
                final_layout = "portrait"
            elif layout_mode == "landscape":
                final_layout = "landscape"
            else:
                final_layout = "portrait" if ratio < 1.1 else "landscape"
        else:
            final_layout = "html"

        html, used_sections, action_labels = _fit_sections_to_budget(
            final_layout, picture, sections, buttons, extra_image, text,
            ratio=ratio, font_rem=font_rem,
        )
        calc_height = estimate_html_height(
            final_layout,
            ratio,
            used_sections,
            action_labels,
            card_width=card_width,
            fixed_height=html_height,
            font_rem=font_rem,
        )
        if picture:
            mini_html = render_mini_image_html(
                final_layout, picture, text, ratio=ratio, font_rem=font_rem,
            )
            mini_height = estimate_html_height(
                final_layout,
                ratio,
                [("", _mini_text(text))],
                [],
                card_width=card_width,
                fixed_height=html_height,
                font_rem=font_rem,
            )

    target = link or (image if native else "") or picture
    if not target and buttons:
        target = buttons[0][1]

    final_icon = web_url(icon_url) or MP_ICON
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
    )
