"""MeoW 组包长度与图片探测的离线回归测试。"""

import json
from collections import OrderedDict
from unittest.mock import Mock

import pytest

from app.plugins.meowmsg import notice


def _packet_units(payload: dict) -> int:
    packet = {**payload, "notification": {"title": payload["title"], "body": payload["msg"]}}
    return len(json.dumps(packet, ensure_ascii=False).encode("utf-16-le")) // 2


def test_dual_tmdb_cards_keep_copy_beyond_the_old_html_cutoff(monkeypatch) -> None:
    monkeypatch.setattr(notice, "probe_image_ratio", lambda *args, **kwargs: 2 / 3)
    images = {
        "poster": "https://image.tmdb.org/t/p/original/" + "p" * 27 + ".jpg",
        "backdrop": "https://image.tmdb.org/t/p/original/" + "b" * 27 + ".jpg",
    }
    for text in ("剧" * 320, "剧" * 4000):
        card = notice.build_notice({**images, "text": text, "title": "电视剧整理入库"}, "整理入库")
        assert next(card.delivery_tiers()) == "full"
        body, _ = card.payload()
        assert _packet_units(body) < 4096
        assert "剧" * 320 in card.html and "切换配图" in card.html
        assert images["poster"] in card.html and images["backdrop"] in card.html
        assert ("…</div>" in card.html) == (len(text) > 320)


def test_forced_card_with_title_only_has_visible_content() -> None:
    card = notice.build_notice({"title": "<系统通知>"}, "插件", render_mode="html")
    assert "&lt;系统通知&gt;" in card.html.split("</style>")[1]


@pytest.mark.parametrize("text", ["中文" * 2500, '😀"\\\n' * 5000, "\x01" * 2000], ids=["cjk", "emoji", "control"])
def test_oversize_text_accounts_for_emoji_and_json_escaping(text: str) -> None:
    url = "https://example.com/" + "影" * 150
    card = notice.build_notice({"text": text, "link": url}, "插件")
    assert list(card.delivery_tiers()) == ["summary", "compact"]
    summary, _ = card.payload(tier="summary")
    compact, _ = card.payload(tier="compact")
    assert _packet_units(compact) < _packet_units(summary) < 4096
    assert len(summary["msg"]) > len(compact["msg"])
    assert summary["msg"].endswith("…\n（此通知为摘要）")
    assert "\ufffd" not in summary["msg"]
    assert summary["url"] == url


def test_long_signed_links_and_icons_cannot_break_final_fallback(monkeypatch) -> None:
    monkeypatch.setattr(notice, "probe_image_ratio", lambda *args, **kwargs: 2 / 3)
    long_url = "https://example.com/photo?sig=" + "x" * 4800
    card = notice.build_notice({
        "title": "入库🎉" * 2000, "text": "成功", "poster": "https://example.com/p.jpg", "link": long_url,
    }, "插件", icon_url=long_url)
    assert list(card.delivery_tiers()) == ["mini_html", "compact"]
    for tier in card.delivery_tiers():
        body, _ = card.payload(tier=tier)
        assert _packet_units(body) < 4096
        assert "url" not in body and body["imgUrl"] == notice.MP_ICON
        assert "成功" in body["msg"]


@pytest.fixture
def probe(monkeypatch):
    monkeypatch.setattr(notice, "_RATIO_CACHE", OrderedDict())
    clock = Mock(return_value=1000)
    monkeypatch.setattr(notice, "monotonic", clock)
    # 保留宿主的 RequestUtils 和 get_stream，只模拟 DNS 校验和 HTTP 传输。
    safe = Mock(return_value=True)
    monkeypatch.setattr(notice.SecurityUtils, "is_safe_url", safe)
    request = Mock()
    monkeypatch.setattr("requests.request", request)
    return clock, safe, request


def test_probe_validates_origin_and_does_not_follow_redirects(probe) -> None:
    _, safe, request = probe
    safe.return_value = False
    card = notice.build_notice({"poster": "http://127.0.0.1/photo?sig=x", "text": "已入库"}, "整理入库")
    assert card.layout == "portrait" and "photo?sig=x" in card.html
    assert safe.call_args.args[0] == "http://127.0.0.1"
    assert safe.call_args.kwargs["block_private"]
    request.assert_not_called()

    safe.return_value = True
    response = Mock(status_code=302, headers={"Location": "http://127.0.0.1/"})
    request.return_value = response
    assert notice.probe_image_ratio("https://image.tmdb.org/image.jpg", hint="backdrop") == 1.778
    request.assert_called_once()
    opts = request.call_args.kwargs
    assert opts["verify"] is True and opts["allow_redirects"] is False and opts["stream"] is True
    assert opts["headers"]["Range"] == "bytes=0-32767"
    response.iter_content.assert_not_called()
    response.close.assert_called_once()


def test_probe_bounds_ignored_ranges_and_recovers_after_cache_expiry(probe) -> None:
    clock, _, request = probe
    chunks = []

    def stream(chunk_size):
        for i in range(20):
            chunks.append(i)
            yield b"x" * chunk_size

    url = "https://image.tmdb.org/image.jpg"
    response = Mock(status_code=200)
    response.iter_content.side_effect = stream
    request.return_value = response
    assert notice.probe_image_ratio(url, hint="poster") == 0.667
    assert len(chunks) == 4
    assert notice.probe_image_ratio(url, hint="backdrop") == 1.778
    request.assert_called_once()
    response.close.assert_called_once()

    clock.return_value += 31
    response.status_code = 206
    response.iter_content.side_effect = None
    response.iter_content.return_value = [b"GIF89a\x10\x00\x08\x00"]
    assert notice.probe_image_ratio(url) == 2
    assert notice.probe_image_ratio(url) == 2 and request.call_count == 2
    clock.return_value += 3601
    response.iter_content.return_value = [b"GIF89a\x08\x00\x10\x00"]
    assert notice.probe_image_ratio(url) == 0.5
    assert request.call_count == response.close.call_count == 3
