"""Filename templates and Windows-safe paths. No ComfyUI and no image libraries."""

from datetime import datetime, timedelta, timezone

import pytest

from comfy_utility_nodes.filenames import (
    PathSafetyError,
    TemplateError,
    ensure_extension,
    format_template,
    render_relative,
    sanitize_component,
    time_tokens_present,
)

NOW = datetime(2026, 12, 7, 20, 15, 0, tzinfo=timezone.utc)
LATER = datetime(2026, 12, 8, 0, 30, 0, tzinfo=timezone(timedelta(hours=1)))


def test_tokens_and_padding():
    text = format_template(
        "{project}/{shot}/{date}_{shot}_{counter:04}",
        {"project": "project", "shot": "shot", "counter": 7},
        now=NOW,
    )
    assert text == "project/shot/2026-12-07_shot_0007"

    size = format_template("{width}x{height}_{seed}", {"width": 1280, "height": 720, "seed": 42}, now=NOW)
    assert size == "1280x720_42"
    assert format_template("{time}_{hour}{minute}{second}", {}, now=NOW) == "201500_201500"
    assert format_template("{date}_{time}", {}, now=LATER) == "2026-12-08_003000"


def test_padding_rules():
    assert format_template("{counter:4}", {"counter": 12}, now=NOW) == "0012"
    with pytest.raises(TemplateError, match="does not fit"):
        format_template("{counter:04}", {"counter": 10000}, now=NOW)
    with pytest.raises(TemplateError, match="not an integer"):
        format_template("{shot:04}", {"shot": "shot"}, now=NOW)
    with pytest.raises(TemplateError, match="pad width"):
        format_template("{counter:00}", {"counter": 1}, now=NOW)


def test_unknown_and_braces():
    with pytest.raises(TemplateError, match="unknown or missing"):
        format_template("{projet}", {}, now=NOW)
    with pytest.raises(TemplateError, match="unmatched"):
        format_template("{project", {"project": "project"}, now=NOW)
    with pytest.raises(TemplateError, match="empty"):
        format_template("   ", {}, now=NOW)
    assert format_template("{{project}}", {"project": "project"}, now=NOW) == "{project}"
    assert time_tokens_present("{date}_{shot}") is True
    assert time_tokens_present("{shot}") is False


def test_sanitise_windows_names():
    assert sanitize_component('a<b>:c') == "a_b__c"
    assert sanitize_component("shot:01") == "shot_01"
    assert sanitize_component("foo.") == "foo"
    assert sanitize_component("foo ") == "foo"
    assert sanitize_component("...") == "untitled"
    assert sanitize_component("CON") == "_CON"
    assert sanitize_component("CON ") == "_CON"
    assert sanitize_component("nul.txt") == "_nul.txt"
    assert sanitize_component("com1") == "_com1"
    assert sanitize_component("LPT9") == "_LPT9"
    assert sanitize_component("COM\u00b9") == "_COM\u00b9"
    assert sanitize_component("com\u00b2.txt") == "_com\u00b2.txt"
    assert sanitize_component("LPT\u00b3") == "_LPT\u00b3"
    assert sanitize_component("shot\nname") == "shot_name"
    assert sanitize_component("\u202ehidden") == "hidden"
    assert sanitize_component("café") == "café"
    long_name = "a" * 200
    assert len(sanitize_component(long_name)) == 120
    assert sanitize_component(sanitize_component("CON")) == "_CON"


def test_relative_path_safety():
    assert render_relative(
        "{project}/{shot}/{date}_{shot}_{counter:04}",
        {"project": "project", "shot": "shot", "counter": 7},
        now=NOW,
        extension="png",
    ) == "project/shot/2026-12-07_shot_0007.png"
    assert render_relative("{shot}", {"shot": "CON"}, now=NOW, extension="png") == "_CON.png"
    assert render_relative("{shot}", {"shot": "take.01"}, now=NOW, extension="png") == "take.01.png"
    assert render_relative(r"project\shot\{counter:02}", {"counter": 3}, now=NOW, extension="tiff") == "project/shot/03.tiff"
    assert render_relative("{project}/{shot}", {"project": "", "shot": "shot"}, now=NOW) == "shot"
    assert render_relative("{project}", {"project": "a/b"}, now=NOW) == "a/b"

    with pytest.raises(PathSafetyError):
        render_relative("{project}/x", {"project": ".."}, now=NOW)
    with pytest.raises(PathSafetyError):
        render_relative("{project}", {"project": "a/../../etc"}, now=NOW)
    with pytest.raises(PathSafetyError):
        render_relative("{project}", {"project": "/etc/passwd"}, now=NOW)
    with pytest.raises(PathSafetyError):
        render_relative("{project}", {"project": r"\\server\share"}, now=NOW)
    with pytest.raises(PathSafetyError):
        render_relative("{project}", {"project": "C:/Windows"}, now=NOW)
    with pytest.raises(PathSafetyError):
        render_relative("../{shot}", {"shot": "shot"}, now=NOW)
    with pytest.raises(PathSafetyError):
        render_relative("{project}", {"project": "bad\x00name"}, now=NOW)


def test_extension_helper_keeps_dotted_stems():
    assert ensure_extension("project/take.01", "png") == "project/take.01.png"
    assert ensure_extension("project/file.png", "png") == "project/file.png"
    assert ensure_extension("project/file.png", "tiff") == "project/file.tiff"
    assert ensure_extension("CON", "png") == "_CON.png"
    assert ensure_extension("COM\u00b9", "png") == "_COM\u00b9.png"
    assert ensure_extension("COM1.png", "png") == "_COM1.png"
    assert ensure_extension("shot/LPT\u00b2", "tiff") == "shot/_LPT\u00b2.tiff"
