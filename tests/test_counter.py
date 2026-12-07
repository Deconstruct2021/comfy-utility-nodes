"""The counter file is the source of truth after the first increment."""

import json
import threading
from pathlib import Path

import pytest

from comfy_utility_nodes.counter import CounterError, allocate_counter
from comfy_utility_nodes.filenames import PathSafetyError


def test_increment_read_and_reset(tmp_path: Path):
    value, padded, relative = allocate_counter(
        tmp_path, "comfy_utility_nodes/counters", "main", start=1, step=1, mode="increment", padding=4
    )
    assert (value, padded, relative) == (1, "0001", "comfy_utility_nodes/counters/main.json")
    stored = json.loads((tmp_path / relative).read_text(encoding="utf-8"))
    assert stored == {"version": 1, "value": 2}

    value, padded, _ = allocate_counter(
        tmp_path, "comfy_utility_nodes/counters", "main", start=99, step=1, mode="increment", padding=4
    )
    assert (value, padded) == (2, "0002")

    value, _, _ = allocate_counter(
        tmp_path, "comfy_utility_nodes/counters", "main", start=99, step=5, mode="read", padding=4
    )
    assert value == 3
    assert json.loads((tmp_path / relative).read_text(encoding="utf-8"))["value"] == 3

    value, padded, _ = allocate_counter(
        tmp_path, "comfy_utility_nodes/counters", "main", start=10, step=1, mode="reset", padding=4
    )
    assert (value, padded) == (10, "0010")


def test_names_and_bad_values(tmp_path: Path):
    _, _, relative = allocate_counter(
        tmp_path, "counters", "take:01", start=0, step=2, mode="increment", padding=2
    )
    assert relative == "counters/take_01.json"
    with pytest.raises(CounterError):
        allocate_counter(tmp_path, "counters", "main", start=-1, step=1, mode="increment", padding=4)
    with pytest.raises(CounterError):
        allocate_counter(tmp_path, "counters", "main", start=0, step=0, mode="increment", padding=4)
    with pytest.raises(CounterError, match="does not fit"):
        allocate_counter(tmp_path, "counters", "wide", start=1000, step=1, mode="increment", padding=3)
    assert not (tmp_path / "counters" / "wide.json").exists()
    with pytest.raises(PathSafetyError):
        allocate_counter(tmp_path, "../counters", "main", start=1, step=1, mode="increment", padding=4)
    with pytest.raises(CounterError):
        allocate_counter(tmp_path, "counters", "a/b", start=1, step=1, mode="increment", padding=4)


def test_concurrent_increments(tmp_path: Path):
    errors = []

    def work():
        try:
            for _ in range(20):
                allocate_counter(
                    tmp_path, "counters", "shared", start=1, step=1, mode="increment", padding=4
                )
        except Exception as exc:  # pragma: no cover - asserted below
            errors.append(exc)

    threads = [threading.Thread(target=work) for _ in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert errors == []
    value, _, _ = allocate_counter(
        tmp_path, "counters", "shared", start=1, step=1, mode="read", padding=4
    )
    assert value == 81
