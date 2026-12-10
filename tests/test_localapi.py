import pytest

from zoresearch.localapi import LocalAPIError, collection_paths, resolve_collection


def _col(key, name, parent=False):
    return {"key": key, "data": {"name": name, "parentCollection": parent}}


COLS = [
    _col("A", "02_OS"),
    _col("B", "202612_02", "A"),
    _col("C", "papers"),
    _col("D", "papers", "A"),
]


def test_paths_include_parents():
    assert collection_paths(COLS) == {"A": "02_OS", "B": "02_OS/202612_02", "C": "papers", "D": "02_OS/papers"}


def test_resolve_by_key_name_and_path():
    assert resolve_collection(COLS, "B") == "B"
    assert resolve_collection(COLS, "202612_02") == "B"
    assert resolve_collection(COLS, "02_OS/papers") == "D"
    # A full top-level path wins over a same-named child.
    assert resolve_collection(COLS, "papers") == "C"


def test_resolve_reports_missing_and_ambiguous():
    with pytest.raises(LocalAPIError, match="no collection"):
        resolve_collection(COLS, "nope")
    cols = [_col("X", "dup", "A"), _col("Y", "dup", "C"), *COLS]
    with pytest.raises(LocalAPIError, match="ambiguous"):
        resolve_collection(cols, "dup")
