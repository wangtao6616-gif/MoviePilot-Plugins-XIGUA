"""在 MoviePilot 的模板引擎中核对季信息和多版本入库通知。"""

import json
from pathlib import Path

import pytest
from app.application.messaging.template.render import render_content
from app.schemas.message import Message
from app.schemas.notification import NotificationTemplate
from app.schemas.types import ContentType
from bs4 import BeautifulSoup

_BUNDLE = Path(__file__).resolve().parents[3] / "examples/meowmsg/notification-templates.json"
_TEMPLATES = json.loads(_BUNDLE.read_text(encoding="utf-8"))
_SERIES = "https://images.example/series.jpg"
_SEASON = "https://images.example/season.jpg?s=2&size=500"
_BACKDROP = "https://images.example/backdrop.jpg"


def _render(scene, **context):
    message = render_content(
        Message(ctype=ContentType(scene)), NotificationTemplate(**_TEMPLATES[scene]), context
    )
    return message.text, BeautifulSoup(message.rich_message, "html.parser")


@pytest.mark.parametrize("scene", _TEMPLATES)
def test_tv_templates_use_season_cover_and_cast(scene):
    text, body = _render(
        scene, title="长街", type="电视剧", season_fmt="S02", poster=_SERIES,
        backdrop=_BACKDROP, season_poster=_SEASON, actors="全剧演员", season_actors="甲、 乙 & 丙",
    )
    assert body.img["src"] == _SEASON
    if scene != "downloadAdded":
        assert "演员：甲、 乙 & 丙" in text and "甲 · 乙 & 丙" in body.footer.get_text()
        assert "全剧演员" not in text + body.get_text()


@pytest.mark.parametrize("extra", [
    {},
    {"season_poster": _SERIES, "season_actors": "  "},
    {"season_poster": "javascript:void(0)", "season_actors": None},
    {"season_fmt": "S01-S02", "season_poster": _SEASON, "season_actors": "仅第二季"},
])
def test_missing_or_inapplicable_season_data_uses_series_defaults(extra):
    text, body = _render(
        "subscribeAdded", type="电视剧", poster=_SERIES, backdrop=_BACKDROP, actors=["甲", "乙"], **extra
    )
    assert body.img["src"] == _BACKDROP
    assert "演员：甲 / 乙" in text and "甲 · 乙" in body.footer.get_text()


def test_organize_versions_show_sizes_and_file_counts_in_both_formats():
    text, body = _render(
        "organizeSuccess", resource_term="1080p", total_size="8.0G", file_count=3,
        version_details=[
            {"term": "1080p", "size": "2.0G", "file_count": 2},
            {"term": "2160p & <HDR>", "size": "6.0G", "file_count": 1},
        ],
    )
    assert [row.td.get_text() for row in body.select("tr")] == [
        "1080p · 2.0G · 2 个文件",
        "2160p & <HDR> · 6.0G · 1 个文件",
        "8.0G · 3 个文件",
    ]
    assert "版本1：1080p · 2.0G · 2 个文件" in text
    assert "版本2：2160p & <HDR> · 6.0G · 1 个文件" in text
    assert "文件数量：3" in text and "总大小：8.0G" in text and "质量：" not in text


@pytest.mark.parametrize("versions", [None, [], [{"term": "1080p"}], [None, {}]])
def test_single_or_missing_versions_keep_original_organize_layout(versions):
    text, body = _render(
        "organizeSuccess", resource_term="1080p", total_size="2.0G", file_count=2, version_details=versions
    )
    assert "质量：1080p" in text and "版本" not in text
    assert {row.th.string: row.td.string for row in body.select("tr")} == {
        "规格": "1080p", "体量": "2.0G · 2 个文件",
    }
