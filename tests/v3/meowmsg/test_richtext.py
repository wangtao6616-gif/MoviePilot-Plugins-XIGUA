"""MoviePilot v3.3.4 模板、普通正文回退及 MeoW 富文本卡片测试。"""

import json
from pathlib import Path
from unittest.mock import Mock

import pytest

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
        '<style>badcss</style><iframe><b>hidden</b></iframe><svg><g>hidden</g></svg><!--secret-->'
        '<a href="javascript:alert(1)">危险链接</a><img src="data:text/html,invalid">'
        '<img src="//example.com/a.png"><p onclick="bad()" style="display:none">A &amp; B</p>'
        '<table><tr><td colspan="999" rowspan="2" onerror="bad()">数据</td></tr></table>'
        '<script>alert(2)</script><form><input value="secret"></form><b>&lt;img src=x&gt;</b>'
    )
    card = notice.build_notice(_html(source), "插件")
    assert not card.url and "危险链接" in card.text and "<b>&lt;img src=x&gt;</b>" in card.html
    assert '<td rowspan="2">数据</td>' in card.html and "<p>A &amp; B</p>" in card.html
    for forbidden in ("javascript:", "onclick", "onerror", "<img", "<a ", "alert(", "secret", "hidden", "badcss"):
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
    assert "font:5rem/" in small.html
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
        if scene == "downloadAdded":
            assert "S01 E183" in card.html and "做种</td><td><b>0</b>" in card.html
            assert "<mark>⚠️ H&amp;R 提醒</mark>" in card.html
        sparse = render_content(base, template, {"name": "音乐 & 测试"})
        assert "None" not in sparse.rich_message and "<table" not in sparse.rich_message
