"""
End-to-end tests for merge/split operations (report proposal #1).

Covers the /api/merge-split surface against a live test server and the
real BaseX-backed dictionary: entry split, entry merge, intra-entry
sense merge, validation errors, operation history and sense-transfer
records.

Design notes:
- API-level tests via ``requests`` against ``flask_test_server`` (same
  pattern as test_delete_entry.py); no browser needed for data integrity.
- Every test creates its own entries with unique IDs for isolation.
- Assertions are content/count based and tolerate the service's internal
  sense-id rewriting on transfer (see _transfer_senses_to_entry).

Service semantics verified against app/services/merge_split_service.py:
- split_entry: moves senses to a NEW entry (id generated server-side,
  reported as operation.target_id); source keeps the remaining senses.
- merge_entries: moves senses into the target; when the source entry is
  left without senses it is deleted (GET source -> 404).
- merge_senses: merges senses within one entry (combine_all default).
"""

import uuid

import pytest
import requests

pytestmark = pytest.mark.integration


def _base_url(flask_test_server):
    """flask_test_server returns (base_url, project_id) — unwrap it."""
    if isinstance(flask_test_server, tuple):
        return flask_test_server[0]
    return flask_test_server


def _uid(prefix):
    return f"{prefix}_{uuid.uuid4().hex[:10]}"


def _sense(sid, definition, gloss):
    return {
        "id": sid,
        "definition": {"en": definition},
        "gloss": {"en": gloss},
    }


def _create_entry(base_url, lexical_unit, senses, entry_id=None):
    entry_id = entry_id or _uid("e2e_entry")
    payload = {
        "id": entry_id,
        "lexical_unit": {"en": lexical_unit},
        "senses": senses,
    }
    resp = requests.post(
        f"{base_url}/api/entries/",
        json=payload,
        headers={"Content-Type": "application/json"},
    )
    assert resp.status_code in (200, 201), (
        f"entry creation failed ({resp.status_code}): {resp.text}"
    )
    return entry_id


def _get_entry(base_url, entry_id):
    return requests.get(f"{base_url}/api/entries/{entry_id}")


def _entry_senses(entry_json):
    senses = entry_json.get("senses")
    return senses if isinstance(senses, list) else []


def _sense_ids(entry_json):
    return [s.get("id") for s in _entry_senses(entry_json)]


def _sense_texts(entry_json):
    """All definition/gloss text of an entry, flattened (shape-tolerant)."""
    texts = []
    for sense in _entry_senses(entry_json):
        for key in ("definition", "gloss"):
            value = sense.get(key)
            if isinstance(value, dict):
                texts.extend(str(v) for v in value.values())
            elif isinstance(value, str):
                texts.append(value)
    return texts


# ---------------------------------------------------------------------------
# Split
# ---------------------------------------------------------------------------

class TestSplitEntryE2E:
    def test_split_moves_senses_to_new_entry(self, flask_test_server):
        base_url = _base_url(flask_test_server)
        entry_id = _create_entry(
            base_url,
            "splitword",
            [
                _sense("sense_1", "first meaning", "first"),
                _sense("sense_2", "second meaning", "second"),
                _sense("sense_3", "third meaning", "third"),
            ],
        )

        resp = requests.post(
            f"{base_url}/api/merge-split/entries/{entry_id}/split",
            json={
                "sense_ids": ["sense_2", "sense_3"],
                "new_entry_data": {"lexical_unit": {"en": "splitoff"}},
            },
        )
        assert resp.status_code == 201, resp.text
        body = resp.json()
        assert body["success"] is True
        operation = body["operation"]
        assert operation["operation_type"] == "split_entry"
        new_entry_id = operation.get("target_id")
        assert new_entry_id, f"split must report the new entry id: {body}"

        # Source keeps only the untouched sense.
        src = _get_entry(base_url, entry_id)
        assert src.status_code == 200, src.text
        src_ids = _sense_ids(src.json())
        assert "sense_1" in src_ids
        assert len(src_ids) == 1, f"source should keep 1 sense, got {src_ids}"

        # New entry carries the moved senses (content preserved, no loss).
        new_resp = _get_entry(base_url, new_entry_id)
        assert new_resp.status_code == 200, new_resp.text
        new_json = new_resp.json()
        moved_texts = " ".join(_sense_texts(new_json))
        assert "second meaning" in moved_texts
        assert "third meaning" in moved_texts
        assert len(_entry_senses(new_json)) == 2

    def test_split_validation_requires_sense_ids(self, flask_test_server):
        base_url = _base_url(flask_test_server)
        entry_id = _create_entry(
            base_url, "nosplit", [_sense("sense_1", "d", "g")]
        )
        resp = requests.post(
            f"{base_url}/api/merge-split/entries/{entry_id}/split",
            json={"new_entry_data": {"lexical_unit": {"en": "x"}}},
        )
        assert resp.status_code == 400
        assert "sense_ids" in resp.json().get("error", "")

    def test_split_unknown_entry_returns_404(self, flask_test_server):
        base_url = _base_url(flask_test_server)
        resp = requests.post(
            f"{base_url}/api/merge-split/entries/{_uid('missing')}/split",
            json={
                "sense_ids": ["sense_1"],
                "new_entry_data": {"lexical_unit": {"en": "x"}},
            },
        )
        assert resp.status_code == 404


# ---------------------------------------------------------------------------
# Merge (entry -> entry)
# ---------------------------------------------------------------------------

class TestMergeEntriesE2E:
    def test_merge_moves_senses_and_deletes_emptied_source(
        self, flask_test_server
    ):
        base_url = _base_url(flask_test_server)
        target = _create_entry(
            base_url, "mergetarget", [_sense("sense_1", "target def", "tg")]
        )
        source = _create_entry(
            base_url,
            "mergesource",
            [
                _sense("sense_9", "source def one", "s1"),
                _sense("sense_10", "source def two", "s2"),
            ],
        )

        resp = requests.post(
            f"{base_url}/api/merge-split/entries/{target}/merge",
            json={
                "source_entry_id": source,
                "sense_ids": ["sense_9", "sense_10"],
                "conflict_resolution": {"duplicate_senses": "rename"},
            },
        )
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["success"] is True
        assert body["operation"]["operation_type"] == "merge_entries"

        tgt = _get_entry(base_url, target)
        assert tgt.status_code == 200, tgt.text
        tgt_json = tgt.json()
        assert len(_entry_senses(tgt_json)) == 3, (
            f"target should hold all 3 senses, got {_sense_ids(tgt_json)}"
        )
        tgt_texts = " ".join(_sense_texts(tgt_json))
        assert "source def one" in tgt_texts
        assert "source def two" in tgt_texts

        # Source left without senses is deleted by the service.
        src = _get_entry(base_url, source)
        assert src.status_code == 404, (
            f"emptied source should be gone, got {src.status_code}: {src.text}"
        )

    def test_merge_partial_leaves_source_alive(self, flask_test_server):
        base_url = _base_url(flask_test_server)
        target = _create_entry(
            base_url, "partialtarget", [_sense("sense_1", "target def", "tg")]
        )
        source = _create_entry(
            base_url,
            "partialsource",
            [
                _sense("sense_9", "moving def", "m"),
                _sense("sense_10", "staying def", "s"),
            ],
        )

        resp = requests.post(
            f"{base_url}/api/merge-split/entries/{target}/merge",
            json={"source_entry_id": source, "sense_ids": ["sense_9"]},
        )
        assert resp.status_code == 200, resp.text

        src = _get_entry(base_url, source)
        assert src.status_code == 200, src.text
        src_ids = _sense_ids(src.json())
        assert len(src_ids) == 1, f"source should keep 1 sense, got {src_ids}"
        assert "staying def" in " ".join(_sense_texts(src.json()))

        tgt = _get_entry(base_url, target)
        assert tgt.status_code == 200, tgt.text
        assert len(_entry_senses(tgt.json())) == 2

    def test_merge_validation_errors(self, flask_test_server):
        base_url = _base_url(flask_test_server)
        a = _create_entry(base_url, "mergea", [_sense("sense_1", "d", "g")])
        b = _create_entry(base_url, "mergeb", [_sense("sense_2", "d", "g")])

        r1 = requests.post(
            f"{base_url}/api/merge-split/entries/{a}/merge",
            json={"sense_ids": ["sense_2"]},
        )
        assert r1.status_code == 400
        assert "source_entry_id" in r1.json().get("error", "")

        r2 = requests.post(
            f"{base_url}/api/merge-split/entries/{a}/merge",
            json={"source_entry_id": b},
        )
        assert r2.status_code == 400
        assert "sense_ids" in r2.json().get("error", "")

    def test_merge_unknown_entries_return_404(self, flask_test_server):
        base_url = _base_url(flask_test_server)
        resp = requests.post(
            f"{base_url}/api/merge-split/entries/{_uid('missing_t')}/merge",
            json={"source_entry_id": _uid("missing_s"), "sense_ids": ["s1"]},
        )
        assert resp.status_code == 404


# ---------------------------------------------------------------------------
# Merge senses within one entry
# ---------------------------------------------------------------------------

class TestMergeSensesE2E:
    def test_merge_senses_combines_into_target(self, flask_test_server):
        base_url = _base_url(flask_test_server)
        entry_id = _create_entry(
            base_url,
            "senses",
            [
                _sense("sense_1", "first def", "one"),
                _sense("sense_2", "second def", "two"),
                _sense("sense_3", "third def", "three"),
            ],
        )

        resp = requests.post(
            f"{base_url}/api/merge-split/entries/{entry_id}/senses/sense_1/merge",
            json={
                "source_sense_ids": ["sense_2", "sense_3"],
                "merge_strategy": "combine_all",
            },
        )
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["success"] is True
        assert body["operation"]["operation_type"] == "merge_senses"

        entry = _get_entry(base_url, entry_id)
        assert entry.status_code == 200, entry.text
        entry_json = entry.json()
        senses = _entry_senses(entry_json)
        assert len(senses) == 1, (
            f"entry should hold a single merged sense, got {_sense_ids(entry_json)}"
        )
        assert senses[0].get("id") == "sense_1"

    def test_merge_senses_requires_source_sense_ids(self, flask_test_server):
        base_url = _base_url(flask_test_server)
        entry_id = _create_entry(
            base_url, "sensevals", [_sense("sense_1", "d", "g")]
        )
        resp = requests.post(
            f"{base_url}/api/merge-split/entries/{entry_id}/senses/sense_1/merge",
            json={"merge_strategy": "combine_all"},
        )
        assert resp.status_code == 400
        assert "source_sense_ids" in resp.json().get("error", "")


# ---------------------------------------------------------------------------
# Operation history / transfers
# ---------------------------------------------------------------------------

class TestMergeSplitHistoryE2E:
    def test_operation_retrievable_and_listed(self, flask_test_server):
        base_url = _base_url(flask_test_server)
        entry_id = _create_entry(
            base_url,
            "opshist",
            [
                _sense("sense_1", "a def", "a"),
                _sense("sense_2", "b def", "b"),
            ],
        )
        split = requests.post(
            f"{base_url}/api/merge-split/entries/{entry_id}/split",
            json={
                "sense_ids": ["sense_2"],
                "new_entry_data": {"lexical_unit": {"en": "hist"}},
            },
        )
        assert split.status_code == 201, split.text
        op_id = split.json()["operation"].get("id")
        assert op_id, f"operation must carry an id: {split.json()}"

        fetched = requests.get(
            f"{base_url}/api/merge-split/operations/{op_id}"
        )
        assert fetched.status_code == 200, fetched.text
        op = fetched.json()
        assert op["operation_type"] == "split_entry"
        assert op["source_id"] == entry_id

        listed = requests.get(f"{base_url}/api/merge-split/operations")
        assert listed.status_code == 200, listed.text
        listed_ids = [o.get("id") for o in listed.json()]
        assert op_id in listed_ids

    def test_unknown_operation_returns_404(self, flask_test_server):
        base_url = _base_url(flask_test_server)
        resp = requests.get(
            f"{base_url}/api/merge-split/operations/{_uid('missing_op')}"
        )
        assert resp.status_code == 404

    def test_sense_transfer_recorded_after_split(self, flask_test_server):
        base_url = _base_url(flask_test_server)
        entry_id = _create_entry(
            base_url,
            "transfers",
            [
                _sense("sense_1", "keep def", "k"),
                _sense("sense_2", "move def", "m"),
            ],
        )
        split = requests.post(
            f"{base_url}/api/merge-split/entries/{entry_id}/split",
            json={
                "sense_ids": ["sense_2"],
                "new_entry_data": {"lexical_unit": {"en": "moved"}},
            },
        )
        assert split.status_code == 201, split.text

        resp = requests.get(
            f"{base_url}/api/merge-split/transfers/sense/sense_2"
        )
        assert resp.status_code == 200, resp.text
        transfers = resp.json()
        assert isinstance(transfers, list)
        assert transfers, "a sense transfer should have been recorded"
        origins = {t.get("original_entry_id") for t in transfers}
        assert entry_id in origins