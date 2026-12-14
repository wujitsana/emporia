"""rel-fix3 item 3: a record of labeled files that cannot be read holds (as `autonomy-held.json` does) instead of reading as empty.

Red before: `_load` answered `{}` for a corrupt record, so every file the agent had written after sealed text was opened read as
unlabeled, and the next `note` rewrote the record with only the new file (the old notes were lost, silently).
"""
from __future__ import annotations

import time

import pytest
from tests.helpers.plugin import load_plugin_module

lf = load_plugin_module("labeled_files")
HELD = {"readers": ["f"], "places": ["dm:t1"], "more": False, "n": 1}
JUNK = ("not json", "[]", "", '{"files": 3}', '{"files": {"/a": 5}}', '{"files": {"/a": {"held": 1, "at": 2}}}',
        '{"files": {}, "lost_at": "x"}')


def test_a_missing_record_is_no_label_and_a_noted_file_carries_its_label(tmp_path):
    assert lf.label_of(tmp_path, ["/a"]) is None
    lf.note(tmp_path, ["/a"], HELD)
    assert lf.label_of(tmp_path, ["/a"]) == HELD and lf.label_of(tmp_path, ["/b"]) is None


@pytest.mark.parametrize("junk", JUNK)
def test_a_record_that_cannot_be_read_labels_every_file_named_as_the_unknown_label(tmp_path, junk):
    (tmp_path / lf.FILE).write_text(junk)
    assert lf.label_of(tmp_path, ["/b"]) == lf.UNKNOWN
    assert lf.label_of(tmp_path, []) is None, "a call that names no file is not held by it"


@pytest.mark.parametrize("junk", JUNK)
def test_a_later_note_does_not_make_a_lost_record_read_again_as_complete(tmp_path, junk):
    (tmp_path / lf.FILE).write_text(junk)
    lf.note(tmp_path, ["/c"], HELD)
    assert lf.label_of(tmp_path, ["/b"]) == lf.UNKNOWN, "the notes that were lost may have named /b"
    assert lf.label_of(tmp_path, ["/c"]) == lf.UNKNOWN


def test_the_loss_lapses_when_the_longest_lived_note_would_have(tmp_path):
    (tmp_path / lf.FILE).write_text("not json")
    assert lf.label_of(tmp_path, ["/b"], now=time.time() + lf.TTL + 60) is None
