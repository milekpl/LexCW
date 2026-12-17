"""Regression tests for A8: sense sanitization in the entry-update route.

The old inline sanitize kept a sense only when it carried a non-empty
``definition`` or ``gloss`` (singular). That silently dropped:

* senses whose text lives under the plural keys ``definitions`` / ``glosses``,
* legitimate senses carrying content (examples, notes, grammatical info, ...)
  but no definition/gloss,

which is data loss on every entry update. These tests lock in the fixed
behaviour: only truly empty (ghost/template) senses are dropped.
"""

import pytest

from app.utils.sense_sanitize import (
    sanitize_submitted_senses,
    sense_has_meaningful_content,
)


class TestSenseHasMeaningfulContent:
    def test_definition_singular_counts(self):
        assert sense_has_meaningful_content({"definition": {"en": {"text": "a thing"}}})

    def test_definition_plural_counts(self):
        # Old code only checked singular 'definition'/'gloss' -> would drop this.
        assert sense_has_meaningful_content({"definitions": {"en": {"text": "a thing"}}})

    def test_gloss_plural_counts(self):
        # Old code read s.get("gloss") (singular) -> missed 'glosses' entirely.
        assert sense_has_meaningful_content({"glosses": {"fr": {"text": "une chose"}}})

    def test_examples_only_counts(self):
        # A sense with an example but no definition/gloss is legitimate content.
        assert sense_has_meaningful_content({"examples": [{"text": "foo bar"}]})

    def test_notes_only_counts(self):
        assert sense_has_meaningful_content({"notes": {"usage": "informal"}})

    def test_grammatical_info_only_counts(self):
        assert sense_has_meaningful_content({"grammatical_info": "noun"})

    def test_subsenses_only_counts(self):
        assert sense_has_meaningful_content({"subsenses": [{"definition": {"en": {"text": "x"}}}]})

    def test_empty_shell_does_not_count(self):
        assert not sense_has_meaningful_content({})

    def test_empty_definition_shell_does_not_count(self):
        # A present-but-empty definition must NOT count as content (ghost).
        assert not sense_has_meaningful_content({"definition": {"en": {"text": ""}}})

    def test_empty_lists_do_not_count(self):
        assert not sense_has_meaningful_content({"examples": [], "notes": {}, "relations": []})

    def test_id_only_does_not_count(self):
        # The sense id alone is not meaningful content.
        assert not sense_has_meaningful_content({"id": "sense-1"})

    def test_none_does_not_count(self):
        assert not sense_has_meaningful_content(None)

    def test_non_dict_does_not_count(self):
        assert not sense_has_meaningful_content("not a sense")


class TestSanitizeSubmittedSenses:
    def test_none_returns_empty_list(self):
        assert sanitize_submitted_senses(None) == []

    def test_empty_list_returns_empty_list(self):
        assert sanitize_submitted_senses([]) == []

    def test_keeps_sense_with_definition(self):
        senses = [{"id": "s1", "definition": {"en": {"text": "meaning"}}}]
        assert sanitize_submitted_senses(senses) == senses

    def test_keeps_sense_with_plural_definitions(self):
        # Regression: old code dropped this (only checked singular 'definition').
        senses = [{"id": "s1", "definitions": {"en": {"text": "meaning"}}}]
        assert sanitize_submitted_senses(senses) == senses

    def test_keeps_sense_with_examples_but_no_definition(self):
        # Regression: old code dropped this (no definition/gloss).
        senses = [{"id": "s1", "examples": [{"text": "an example sentence"}]}]
        assert len(sanitize_submitted_senses(senses)) == 1

    def test_keeps_sense_with_glosses_plural(self):
        senses = [{"id": "s1", "glosses": {"fr": {"text": "traduction"}}}]
        assert len(sanitize_submitted_senses(senses)) == 1

    def test_drops_completely_empty_sense(self):
        senses = [{"id": "ghost"}]
        assert sanitize_submitted_senses(senses) == []

    def test_drops_empty_definition_shell(self):
        senses = [{"id": "ghost", "definition": {"en": {"text": "   "}}}]
        assert sanitize_submitted_senses(senses) == []

    def test_mixed_keeps_real_drops_ghost(self):
        senses = [
            {"id": "real", "definition": {"en": {"text": "meaning"}}},
            {"id": "ghost"},
            {"id": "example-only", "examples": [{"text": "x"}]},
            {"id": "empty-shell", "definition": {"en": {"text": ""}}, "notes": {}},
        ]
        result = sanitize_submitted_senses(senses)
        ids = [s["id"] for s in result]
        assert ids == ["real", "example-only"]

    def test_does_not_mutate_input(self):
        senses = [{"id": "s1", "definition": {"en": {"text": "x"}}}, {"id": "ghost"}]
        original = [dict(s) for s in senses]
        sanitize_submitted_senses(senses)
        assert senses == original

    def test_order_preserved(self):
        senses = [
            {"id": "a", "examples": [{"text": "1"}]},
            {"id": "b", "definition": {"en": {"text": "2"}}},
            {"id": "c", "notes": {"n": "3"}},
        ]
        result = sanitize_submitted_senses(senses)
        assert [s["id"] for s in result] == ["a", "b", "c"]


class TestMergePreservesSensesWhenOmitted:
    """A partial update that omits 'senses' must not drop existing senses.

    This locks in the merge safety-net behaviour of the dict path so a future
    refactor cannot silently reintroduce sense loss on partial updates.
    """

    def test_omitted_senses_preserved(self):
        from app.utils.multilingual_form_processor import (
            merge_form_data_with_entry_data,
        )

        existing = {
            "id": "e1",
            "lexical_unit": {"en": "word"},
            "senses": [
                {"id": "s1", "definition": {"en": {"text": "first"}}},
                {"id": "s2", "definition": {"en": {"text": "second"}}},
            ],
        }
        # Partial payload touches only the headword; no 'senses' key at all.
        form = {"lexical_unit": {"en": "updated word"}}
        merged = merge_form_data_with_entry_data(form, existing)
        assert merged.get("senses") == existing["senses"]

    def test_explicit_empty_sense_list_is_client_choice(self):
        # Documented behaviour: an explicit empty list is a full-replacement
        # choice by the client. This test pins the current semantics so any
        # change is a conscious decision, not an accidental regression.
        from app.utils.multilingual_form_processor import (
            merge_form_data_with_entry_data,
        )

        existing = {
            "id": "e1",
            "senses": [{"id": "s1", "definition": {"en": {"text": "first"}}}],
        }
        form = {"senses": []}
        merged = merge_form_data_with_entry_data(form, existing)
        # _merge_senses_data over an empty form list yields [] (explicit clear).
        assert merged.get("senses") == []