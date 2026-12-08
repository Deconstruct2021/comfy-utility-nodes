"""Node behaviour without a ComfyUI install."""

import importlib.util
import math
import os
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest

np = pytest.importorskip("numpy")

from comfy_utility_nodes import __version__
from comfy_utility_nodes.errors import UtilityNodeError
from comfy_utility_nodes.files import FileExistsConflict
from comfy_utility_nodes.nodes import (
    NODE_CLASS_MAPPINGS,
    NODE_DISPLAY_NAME_MAPPINGS,
    FilenameCounter,
    ImageSequenceSave,
    MetadataSidecar,
    SmartSaveImage,
    StringTemplate,
)

ROOT = Path(__file__).resolve().parents[1]
NOW = datetime(2026, 12, 7, 20, 15, 0, tzinfo=timezone.utc)


@pytest.fixture
def output(monkeypatch, tmp_path):
    monkeypatch.setattr("comfy_utility_nodes.nodes.local_now", lambda: NOW)
    monkeypatch.setattr("comfy_utility_nodes.nodes.default_output_directory", lambda: tmp_path)
    return tmp_path


def _batch(*colors):
    frames = []
    for color in colors:
        image = np.zeros((4, 6, 3), dtype=np.float32)
        image[..., 0] = color
        frames.append(image)
    return np.stack(frames, axis=0)


def test_registry_and_version():
    assert set(NODE_CLASS_MAPPINGS) == set(NODE_DISPLAY_NAME_MAPPINGS)
    assert set(NODE_CLASS_MAPPINGS) == {
        "CUN_SmartSaveImage",
        "CUN_ImageSequenceSave",
        "CUN_MetadataSidecar",
        "CUN_StringTemplate",
        "CUN_FilenameCounter",
    }
    categories = {cls.CATEGORY for cls in NODE_CLASS_MAPPINGS.values()}
    assert categories <= {"utility/io", "utility/text"}
    for cls in NODE_CLASS_MAPPINGS.values():
        spec = cls.INPUT_TYPES()
        assert "required" in spec
        assert cls.FUNCTION
    text = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    assert f'version = "{__version__}"' in text


def test_import_does_not_load_comfy_or_image_libraries():
    script = (
        "import comfy_utility_nodes.nodes, sys\n"
        "banned = {'folder_paths', 'torch', 'PIL', 'numpy', 'comfy'}\n"
        "found = sorted(banned & set(sys.modules))\n"
        "raise SystemExit('imported ' + ', '.join(found) if found else 0)\n"
    )
    env = os.environ.copy()
    env["PYTHONPATH"] = str(ROOT) + os.pathsep + env.get("PYTHONPATH", "")
    completed = subprocess.run(
        [sys.executable, "-c", script],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert completed.returncode == 0, completed.stdout + completed.stderr


def test_loader_shape_matches_comfy():
    name = "comfy_utility_nodes_loader_test"
    spec = importlib.util.spec_from_file_location(name, ROOT / "__init__.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    assert "CUN_SmartSaveImage" in module.NODE_CLASS_MAPPINGS
    assert module.NODE_DISPLAY_NAME_MAPPINGS["CUN_FilenameCounter"] == "Filename Counter"


def test_smart_save_template_collision_and_rollback(output: Path):
    node = SmartSaveImage()
    result = node.save(
        _batch(1.0),
        "{project}/{shot}/{date}_{shot}_{counter:04}",
        "project",
        "shot:01",
        42,
        7,
        "png",
        "fail",
        False,
    )
    paths, directory, count, next_counter = result["result"]
    assert paths == "project/shot_01/2026-12-07_shot_01_0007.png"
    assert directory == "project/shot_01"
    assert (count, next_counter) == (1, 8)
    assert result["ui"]["images"][0]["subfolder"].replace("\\", "/") == "project/shot_01"
    target = output / "project" / "shot_01" / "2026-12-07_shot_01_0007.png"
    original = target.read_bytes()

    with pytest.raises(FileExistsConflict) as raised:
        node.save(
            _batch(0.0),
            "{project}/{shot}/{date}_{shot}_{counter:04}",
            "project",
            "shot:01",
            42,
            7,
            "png",
            "fail",
            False,
        )
    assert str(output) not in str(raised.value)
    assert target.read_bytes() == original

    skipped = node.save(
        _batch(0.0),
        "{project}/{shot}/{date}_{shot}_{counter:04}",
        "project",
        "shot:01",
        42,
        7,
        "png",
        "skip",
        False,
    )
    assert skipped["result"][2] == 0
    assert target.read_bytes() == original

    suffixed = node.save(
        _batch(0.2),
        "{project}/{shot}/{date}_{shot}_{counter:04}",
        "project",
        "shot:01",
        42,
        7,
        "png",
        "unique_suffix",
        False,
    )
    assert suffixed["result"][0].endswith("_0007_2.png")

    batch = node.save(
        _batch(0.2, 0.4),
        "{shot}_{counter:04}",
        "project",
        "shot",
        1,
        3,
        "png",
        "fail",
        False,
    )
    assert batch["result"][0] == "shot_0003.png\nshot_0004.png"
    assert batch["result"][3] == 5

    with pytest.raises(UtilityNodeError, match="same filename"):
        node.save(_batch(0.1, 0.2), "{shot}/still", "project", "shot", 1, 1, "png", "fail", False)

    broken = _batch(0.1, 0.2)
    broken[1, 0, 0, 0] = np.nan
    with pytest.raises(UtilityNodeError, match="non-finite"):
        node.save(broken, "{shot}_{counter:04}", "project", "shot", 1, 20, "png", "fail", False)
    assert not (output / "shot_0020.png").exists()
    assert not (output / "shot_0021.png").exists()


def test_png_embeds_prompt_text_when_asked(output: Path):
    pytest.importorskip("PIL")
    from PIL import Image

    result = SmartSaveImage().save(
        _batch(1.0),
        "frame_{counter:04}",
        "project",
        "shot",
        1,
        1,
        "png",
        "fail",
        True,
        prompt={"note": "prompt text"},
    )
    with Image.open(output / result["result"][0]) as opened:
        assert "prompt text" in opened.info["prompt"]


def test_sequence_save_for_an_nle(output: Path):
    node = ImageSequenceSave()
    result = node.save(
        _batch(1.0, 0.5),
        "{project}/{shot}",
        "plate",
        "project",
        "shot",
        1,
        1001,
        6,
        "_",
        "tiff16",
        "fail",
        False,
    )
    directory, first, paths, pattern, start, count = result["result"]
    assert directory == "project/shot"
    assert first == "project/shot/plate_001001.tiff"
    assert paths.splitlines()[1] == "project/shot/plate_001002.tiff"
    assert pattern == "project/shot/plate_%06d.tiff"
    assert (start, count) == (1001, 2)
    from comfy_utility_nodes.imaging import read_tiff_size

    assert read_tiff_size((output / first).read_bytes()) == (6, 4)

    with pytest.raises(FileExistsConflict):
        node.save(
            _batch(0.0, 0.0),
            "{project}/{shot}",
            "plate",
            "project",
            "shot",
            1,
            1001,
            6,
            "_",
            "tiff16",
            "fail",
            False,
        )
    assert (output / "project/shot/plate_001001.tiff").is_file()
    assert (output / "project/shot/plate_001002.tiff").is_file()


def test_sidecar_node_reads_size_and_logs(output: Path):
    SmartSaveImage().save(
        _batch(1.0),
        "{shot}_{counter:04}",
        "project",
        "shot",
        1,
        1,
        "png",
        "fail",
        False,
    )
    result = MetadataSidecar().export(
        "shot_0001.png",
        "prompt text",
        "",
        7,
        20,
        7.5,
        "sampler",
        "model-name",
        0,
        0,
        "project",
        "shot",
        True,
        True,
        "comfy_utility_nodes/renders.csv",
        "fail",
    )
    json_path, txt_path, csv_path = result["result"]
    assert json_path == "shot_0001.json"
    assert txt_path == "shot_0001.txt"
    assert csv_path == "comfy_utility_nodes/renders.csv"
    text = (output / txt_path).read_text(encoding="utf-8")
    assert "resolution: 6x4" in text
    assert "prompt: prompt text" in text
    assert (output / csv_path).read_text(encoding="utf-8").count("\n") == 2


def test_template_and_counter_nodes(output: Path):
    assert math.isnan(StringTemplate.IS_CHANGED(template="{date}"))
    assert StringTemplate.IS_CHANGED(template="{project}") == "stable"
    text = StringTemplate().format_string(
        "{project}/{shot}/{date}_{counter:04}",
        "path",
        "project",
        "shot:01",
        "",
        "",
        0,
        4,
        0,
        0,
    )
    assert text == ("project/shot_01/2026-12-07_0004",)
    raw = StringTemplate().format_string("{shot}", "text", "project", "shot:01", "", "", 0, 1, 0, 0)
    assert raw == ("shot:01",)

    value, padded = FilenameCounter().next_count("main", 1, 1, 4, "increment", "comfy_utility_nodes/counters")
    assert (value, padded) == (1, "0001")
    assert math.isnan(FilenameCounter.IS_CHANGED(mode="increment"))
    read_a = FilenameCounter.IS_CHANGED(name="main", mode="read", subfolder="comfy_utility_nodes/counters")
    read_b = FilenameCounter.IS_CHANGED(name="main", mode="read", subfolder="comfy_utility_nodes/counters")
    assert read_a == read_b
    assert read_a != "missing"
