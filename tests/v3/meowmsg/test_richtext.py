"""MoviePilot v3.3.4 模板、普通正文回退及 MeoW 富文本卡片测试。"""

import json
import re
from pathlib import Path
from unittest.mock import Mock

import pytest
from bs4 import BeautifulSoup

from app.application.messaging.template.render import render_content, validate_templates
from app.plugins.meowmsg import notice
from app.schemas.message import Message
from app.schemas.notification import NotificationTemplate
from app.schemas.types import ContentType

_TEMPLATES = Path(__file__).resolve().parents[3] / "examples/meowmsg/notification-templates.json"
_COVER = "https://image.tmdb.org/t/p/original/backdrop.jpg?a=1&b=2"
_POSTER = "https://image.tmdb.org/t/p/w500/poster.jpg"
_LINK = "https://example.com/media/1?view=tv&season=1"
_CONTENT = (
    '<img src="https://image.tmdb.org/t/p/original/backdrop.jpg?a=1&amp;b=2">'
    '<p><b>📺 <a href="https://example.com/media/1?view=tv&amp;season=1">片名</a> S01 E183</b> · 开始下载</p>'
    '<table bordered striped compact><tr><td>站点</td><td>观众</td><td>类别</td><td>国漫</td></tr>'
    '<tr><td>质量</td><td colspan="3"><code>WEB-DL 2160p</code></td></tr></table>'
    '<blockquote expandable><b><mark>H&amp;R 提醒</mark></b><br>请注意保种</blockquote>'
)


@pytest.fixture(autouse=True)
def probe(monkeypatch):
    mock = Mock(return_value=16 / 9)
    monkeypatch.setattr(notice, "probe_image_ratio", mock)
    return mock


def _html(source: str, **data):
    return {"rich_message": source, "rich_message_format": "html", **data}


@pytest.mark.parametrize("mode", ["auto", "rich", "html"])
def test_template_uses_one_cover_and_preserves_plain_preview(mode, probe):
    message = _html(_CONTENT, title="下载通知", text="锁屏用普通正文", poster=_POSTER, image=_COVER)
    card = notice.build_notice(message, "下载", render_mode=mode, layout_mode="portrait")
    assert card.layout == "rich" and card.url == _LINK
    assert next(card.delivery_tiers()) == "full"
    payload, params = card.payload()
    assert params == {"msgType": "html", "htmlHeight": card.html_height}
    assert "msgType" not in payload and "htmlHeight" not in payload
    preview, body = payload["msg"].split("<style>")
    assert preview.startswith("锁屏用普通正文") and "锁屏用普通正文" not in body
    assert body.count("<img ") == 1 and _POSTER not in body and "a=1&amp;b=2" in body
    assert '<a href="https://example.com/media/1?view=tv&amp;season=1">片名</a>' in body
    assert '<td colspan="3"><code>WEB-DL 2160p</code>' in body
    assert "<mark>H&amp;R 提醒</mark>" in body and "<blockquote>" in body
    assert "table-layout:fixed" in body and "prefers-color-scheme:dark" in body
    probe.assert_called_once_with(_COVER, hint="backdrop")


def test_plain_projection_never_sends_template_markup(probe):
    card = notice.build_notice(_html(_CONTENT), "下载", render_mode="text")
    assert card.url == _LINK and card.layout == "text"
    assert "站点 · 观众 · 类别 · 国漫" in card.text and "H&R 提醒\n请注意保种" in card.text
    assert "<" not in card.text and "&amp;" not in card.text
    assert card.payload()[1] == {}
    assert notice.build_notice(_html(_CONTENT, text="普通内容"), "", render_mode="text").text == "普通内容"
    probe.assert_not_called()


def test_rich_only_without_image_includes_notes_and_buttons(probe):
    data = _html(
        "<h2>入库</h2><p><em>完成</em> <del>旧片</del></p>", file_path="C:/私有路径/name.txt",
        buttons=[[{"text": "详情", "url": _LINK}, {"text": "操作", "callback_data": "internal"}]],
    )
    card = notice.build_notice(data, "插件")
    assert card.layout == "rich" and card.url == _LINK
    assert "<p><b>入库</b></p>" in card.html and "<i>完成</i> <s>旧片</s>" in card.html
    assert "附件：name.txt" in card.html and "操作（请在原渠道操作）" in card.html
    assert "详情</a>" in card.html and "internal" not in card.html and "私有路径" not in card.html
    probe.assert_not_called()


@pytest.mark.parametrize("fmt", ["markdown", ""])
def test_markdown_is_rendered_before_sanitizing(fmt):
    source = "**完成** [链接](https://example.com)\n\n|名称|数量|\n|---|---|\n|电影|2|\n\n<script>bad()</script>"
    card = notice.build_notice({"rich_message": source, "rich_message_format": fmt}, "插件")
    assert card.layout == "rich" and "<b>完成</b>" in card.html and "<table>" in card.html
    assert "bad()" not in card.html and "**" not in card.text and card.url == "https://example.com"


def test_filter_active_content_and_unsafe_urls(probe):
    source = (
        '<style>badcss</style><iframe><b>frame-data</b></iframe><svg><g>svg-data</g></svg><!--secret-->'
        '<a href="javascript:alert(1)">危险链接</a><img src="data:text/html,invalid">'
        '<img src="//example.com/a.png"><p onclick="bad()" style="display:none">A &amp; B</p>'
        '<table><tr><td colspan="999" rowspan="2" onerror="bad()">数据</td></tr></table>'
        '<script>alert(2)</script><form><input value="secret"></form><b>&lt;img src=x&gt;</b>'
    )
    card = notice.build_notice(_html(source), "插件")
    assert not card.url and "危险链接" in card.text and "<b>&lt;img src=x&gt;</b>" in card.html
    assert '<td rowspan="2">数据</td>' in card.html and "<p>A &amp; B</p>" in card.html
    for forbidden in ("javascript:", "onclick", "onerror", "<img", "<a ", "alert(", "secret",
                      "frame-data", "svg-data", "badcss"):
        assert forbidden not in card.html
    probe.assert_not_called()


@pytest.mark.parametrize(
    "source", ["", "  ", "<script>bad()</script>", "<b>" * 70 + "过深", "长" * 131073],
    ids=["empty", "blank", "script", "deep", "oversize"],
)
def test_invalid_or_empty_rich_uses_ordinary_body(source):
    card = notice.build_notice(_html(source, text="原始正文"), "其它")
    assert card.text == "原始正文" and card.layout == "text"


def test_plain_fields_become_a_table_only_in_rich_mode():
    data = {"text": "站点：小站\n质量：<b>2160p</b>\n种子：A & B"}
    assert notice.build_notice(data, "").layout == "text"
    card = notice.build_notice(data, "", render_mode="rich")
    assert card.text == data["text"] and "<th>质量</th>" in card.html
    assert "&lt;b&gt;2160p&lt;/b&gt;" in card.html and "<b>2160p</b>" not in card.html
    for text in ("普通消息", "第一行\n站点：A", "https://example.com\nhttps://example.org"):
        assert notice.build_notice({"text": text}, "", render_mode="rich").layout == "text"


def test_legacy_structured_blocks_and_plain_html_escaping():
    data = {"rich_content": {"title": "签到", "blocks": [{"title": "站点", "text": "<b>完成</b>"}]}}
    assert notice.build_notice(data, "", render_mode="rich").text == "▸ 站点\n<b>完成</b>"
    card = notice.build_notice(data, "", render_mode="html")
    assert "&lt;b&gt;完成&lt;/b&gt;" in card.html


def test_height_tracks_actual_rich_rows_and_font():
    short = _html("<p>完成</p>", text="普通正文")
    long = _html("<p>完成</p><table>" + "<tr><td>简介</td><td>内容内容内容</td></tr>" * 5 + "</table>",
                 text="普通正文")
    small = notice.build_notice(long, "", body_font_size=10, card_width=200)
    large = notice.build_notice(long, "", body_font_size=16, card_width=200)
    assert "font:4.45vw/" in small.html
    assert notice.build_notice(short, "").html_height < small.html_height < large.html_height
    assert notice.build_notice(long, "", html_height=248).html_height == 248


def test_long_template_shrinks_text_nodes_without_breaking_html_or_urls():
    data = _html(_CONTENT.replace("WEB-DL 2160p", "中文😃&amp;" * 900))
    card = notice.build_notice(data, "资源下载")
    assert card.layout == "rich" and "…</code></td></tr></table>" in card.html
    assert card.url == _LINK and "请注意保种" in card.html and "�" not in card.html
    assert next(card.delivery_tiers()) == "full"
    for tier in card.delivery_tiers():
        payload, _ = card.payload(tier=tier)
        packet = dict(payload, notification={"title": payload["title"], "body": payload["msg"]})
        assert len(json.dumps(packet, ensure_ascii=False).encode("utf-16-le")) // 2 < 4096
    too_many = _html("<p><b>标签</b></p>" * 400, text="可读回退")
    fallback = notice.build_notice(too_many, "插件")
    assert "可读回退" in fallback.html and "<b>标签</b>" not in fallback.html


def test_all_example_templates_render_through_moviepilot():
    templates = json.loads(_TEMPLATES.read_text(encoding="utf-8"))
    assert validate_templates(templates) == templates
    assert set(templates) == {"downloadAdded", "organizeSuccess", "subscribeAdded", "subscribeComplete"}
    context = {
        "title_year": "剧集 & <测试> (2023)", "type": "电视剧", "tmdbid": 123,
        "season_fmt": "S01", "download_episodes": "E183", "category": "国漫", "site_name": "观众",
        "resource_term": "WEB-DL 2160p", "backdrop": _COVER, "poster": _POSTER, "seeders": 0,
        "hit_and_run": True, "torrent_title": "S01E183 2160p", "vote_average": 8.2, "overview": "简介",
    }
    for scene, fields in templates.items():
        base = Message(ctype=ContentType(scene))
        template = NotificationTemplate(**fields)
        msg = render_content(base, template, context)
        assert msg.rich_message_format == "html" and msg.title and msg.text
        assert "剧集 &amp; &lt;测试&gt;" in msg.rich_message
        card = notice.build_notice(msg.model_dump(), "通知")
        assert card.layout == "rich" and "<table>" in card.html and card.text == msg.text
        assert card.url == "https://www.themoviedb.org/tv/123"
        assert next(card.delivery_tiers()) == "full"
        body = BeautifulSoup(card.html, "html.parser").select_one(".c")
        assert msg.title == card.title and "剧集 & <测试>" in card.title
        assert "剧集 & <测试>" not in body.get_text()
        assert body.find("a", href=card.url).img["src"] == _COVER
        assert all(len(row.find_all(["td", "th"])) == 2 for row in body.find_all("tr"))
        if scene == "downloadAdded":
            assert "S01 E183" in card.title and "做种</th><td>0</td>" in card.html
            assert "<mark>⚠️ H&amp;R 提醒</mark>" in card.html
            assert body.details.summary.string == "种子详情"
            assert body.details.p.string == "S01E183 2160p"
        sparse = render_content(base, template, {"name": "音乐 & 测试"})
        assert "None" not in sparse.rich_message and "<table" not in sparse.rich_message


def test_closed_details_keep_native_markup_and_size_only_the_summary():
    source = '<details onclick="bad()"><summary style="color:red">种子详情</summary><p>{}</p></details>'
    name = "长文件名 &amp; 2160p." * 22
    short = notice.build_notice(_html(source.format("短")), "")
    closed = notice.build_notice(_html(source.format(name)), "")
    opened = notice.build_notice(_html(source.replace("<details ", "<details open ").format(name)), "")
    assert "<details><summary>种子详情</summary>" in closed.html
    assert "onclick" not in closed.html and "color:red" not in closed.html
    assert "长文件名 & 2160p." in closed.text and closed.text == opened.text
    assert short.html_height == closed.html_height < opened.html_height
    assert BeautifulSoup(opened.html, "html.parser").details.has_attr("open")


def test_expandable_legacy_intro_folds_but_warnings_stay_visible():
    content = "这是原模板的剧情简介。" * 10
    data = _html(f"<blockquote expandable><b>剧情简介</b><br>{content}</blockquote>"
                 f"<blockquote expandable><b><mark>注意</mark></b><br>{content}</blockquote>")
    card = notice.build_notice(data, "")
    body = BeautifulSoup(card.html, "html.parser").select_one(".c")
    assert body.select_one("details > summary").get_text() == "剧情简介"
    assert len(body.find_all("details")) == 1 and body.blockquote.mark.string == "注意"
    assert card.text.count(content) == 2


def test_native_heading_merge_requires_same_text_and_keeps_link():
    source = '<h4><a href="https://example.com/media">片名</a> S01</h4><p>WEB-DL</p>'
    same = notice.build_notice(_html(source, title="片名 S01"), "")
    different = notice.build_notice(_html(source, title="片名 S02"), "")
    assert "片名" not in same.html.split("</style>")[1]
    assert 'href="https://example.com/media"' in same.html and "片名 S01" in same.text
    assert "片名</a> S01" in different.html and different.title == "片名 S02"
    assert "WEB-DL" in same.html


@pytest.mark.parametrize("width", [70, 89, 95, 100])
def test_rich_image_and_font_scale_with_visible_width(width):
    data = _html(f'<img src="{_COVER}"><p>{"A" * 80}</p>')
    card = notice.build_notice(data, "", body_font_size=13, card_width=260, rich_width=width)
    css = BeautifulSoup(card.html, "html.parser").style.string
    assert f".c{{width:{width}%" in css and "overflow-wrap:anywhere" in css
    assert "width=device-width" in card.html and ".p{width:100%" in css
    font = float(re.search(r"font:([\d.]+)vw", css)[1])
    height = float(re.search(r"height:([\d.]+)vw", css)[1])
    assert font == pytest.approx(width * 13 / 260)
    assert height == pytest.approx(width * 9 / 16, abs=.01)
    if width == 89:
        # 录屏 720 px 画面中，535 px 的 HTML 视口仅约 482 px 可见。
        assert 470 <= width * 535 / 100 <= 482


def test_portrait_rich_card_keeps_caption_and_details_below_the_cover(probe):
    probe.return_value = 2 / 3
    source = (
        f'<img src="{_POSTER}"><p>WEB-DL 2160p</p>'
        '<table><tr><th>文件</th><td>1 个 · 234.0B</td></tr></table>'
        '<footer>主演</footer><blockquote>剧情简介</blockquote><details><summary>更多</summary>正文</details>'
    )
    card = notice.build_notice(_html(source, poster=_POSTER, text="普通消息"), "")
    wide = notice.build_notice(_html(source, poster=_POSTER), "", layout_mode="landscape")
    soup = BeautifulSoup(card.html, "html.parser")
    assert soup.select_one(".r .t table") and soup.select_one(".r img")["src"] == _POSTER
    assert not soup.select(".r footer,.r details,.r blockquote")
    assert soup.select_one(".r + footer + blockquote + details")
    assert card.html_height < wide.html_height and card.mini_layout == "portrait"
    assert "object-fit:contain" in card.html and "min-width:0" in card.html
    assert card.text == "普通消息" and next(card.delivery_tiers()) == "full"


def test_template_intro_breaks_at_sentence_and_preserves_remaining_text():
    fields = json.loads(_TEMPLATES.read_text(encoding="utf-8"))["subscribeComplete"]
    sentence = "为了查明失踪的原因，她再次回到了多年未曾踏足的海边小镇。"
    rest = "无人知晓的往事慢慢浮出水面" * 6
    msg = render_content(Message(ctype=ContentType.SubscribeComplete), NotificationTemplate(**fields), {
        "title": "测试剧集", "type": "电视剧", "overview": sentence + rest,
        "vote_average": 9.0, "poster": _POSTER, "backdrop": "https://example.com/bad image",
        "__mediainfo__": {"media_source": "douban", "media_id": "654321"},
    })
    card = notice.build_notice(msg.model_dump(), "订阅")
    body = BeautifulSoup(card.html, "html.parser").select_one(".c")
    assert body.img["src"] == _POSTER and body.a["href"].endswith("subject/654321")
    assert body.blockquote.string == sentence and body.details.p.string == rest
    assert "★ 9.0 分" in body.get_text() and body.summary.string == "继续阅读"
