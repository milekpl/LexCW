"""Regression guard: SQLAlchemy 2.x annotation-induced relationship degradation.

Mechanism (SQLAlchemy 2.0.45, reproduced in isolation): with
``from __future__ import annotations`` + ``__allow_unmapped__ = True``, an
UNQUOTED ``List[Class]`` annotation on a relationship attribute makes the
one-to-many silently configure as SCALAR (``uselist=False``): the attribute
reads as ``None`` instead of ``[]`` and ``.append()`` raises
``AttributeError: 'NoneType' object has no attribute 'append'``. Quoted
forward references (``List["Class"]``) or no annotation keep ``uselist=True``.

This had broken ``ImportMappingService.create()`` (and the
``/import/mappings/new`` UI flow that calls it) and degraded
``Workset.entries``. Fixed by quoting the forward refs in
``app/models/import_mapping.py`` and ``app/models/workset_models.py``.
Do not "clean up" the quotes in those annotations.
"""

import pytest

from app.models.import_mapping import ImportMapping
from app.models.workset_models import Workset

COLLECTION_RELS = (
    (ImportMapping, "field_mappings"),
    (ImportMapping, "language_mappings"),
    (ImportMapping, "pos_mappings"),
    (Workset, "entries"),
)


def _transient(cls):
    if cls is ImportMapping:
        return ImportMapping(name="t", file_type="csv")
    return Workset(name="t", query={})


@pytest.mark.parametrize("cls,key", COLLECTION_RELS)
def test_one_to_many_stays_a_collection(cls, key):
    rel = cls.__mapper__.relationships[key]
    assert rel.direction.name == "ONETOMANY"
    assert rel.uselist is True, (
        f"{cls.__name__}.{key} degraded to scalar (uselist=False) — "
        "did the List[...] annotation lose its quotes?"
    )


@pytest.mark.parametrize("cls,key", COLLECTION_RELS)
def test_transient_access_returns_empty_list(cls, key):
    value = getattr(_transient(cls), key)
    assert isinstance(value, list)
    assert value == []


def test_service_create_populates_child_collections(db_app):
    from app.services.import_mapping_service import ImportMappingService

    svc = ImportMappingService()
    mapping = svc.create(
        name="regression-csv-map",
        file_type="csv",
        field_mappings=[
            {
                "field_marker": "\\lx",
                "lift_element": "lexical-unit",
                "level": "entry",
                "is_key": True,
            },
            {"field_marker": "\\gx", "lift_element": "gloss", "level": "sense"},
        ],
        language_mappings=[{"source_lang": "en", "target_lang": "de"}],
        pos_mappings=[{"source_value": "N", "target_value": "noun"}],
    )

    assert len(mapping.field_mappings) == 2
    assert {fm.field_marker for fm in mapping.field_mappings} == {"\\lx", "\\gx"}
    assert mapping.field_mappings[0].is_key is True
    assert len(mapping.language_mappings) == 1
    assert mapping.language_mappings[0].source_lang == "en"
    assert len(mapping.pos_mappings) == 1
    assert mapping.pos_mappings[0].target_value == "noun"

    payload = mapping.to_dict()
    assert len(payload["field_mappings"]) == 2
    assert isinstance(payload["language_mappings"], list)
    assert isinstance(payload["pos_mappings"], list)