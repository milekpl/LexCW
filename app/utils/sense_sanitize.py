"""Sense sanitization helpers for entry update submissions.

The entry-update route receives a (possibly partial) sense list from clients.
A defensive step drops "ghost"/template senses that leaked from client-side
template elements. The original implementation only kept senses carrying a
non-empty ``definition`` or ``gloss`` (singular), which silently discarded:

* senses whose translations live under the plural keys ``definitions`` /
  ``glosses`` (the singular lookup returned ``None``), and
* legitimate senses that carry real content (examples, notes, grammatical
  info, subsenses, ...) but happen to lack a definition/gloss.

Both cases are data loss. :func:`sanitize_submitted_senses` therefore keeps a
sense whenever it carries *any* meaningful content and drops it only when it is
an empty shell. Because the keep-set is a strict superset of the old one, this
change can only prevent data loss, never introduce it, while still filtering
completely empty template senses.
"""

from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)

# Fields whose presence with non-empty content marks a sense as "real".
# Multilingual text fields and list fields are handled uniformly by the
# recursive :func:`_has_content` check below.
_CONTENT_FIELDS = (
    # definitions / translations
    "definition",
    "definitions",
    "gloss",
    "glosses",
    "literal_meaning",
    # free text
    "notes",
    "pronunciation",
    "etymologies",
    "annotations",
    # grammatical / semantic classification
    "grammatical_info",
    "grammatical_traits",
    "semantic_domain",
    "semantic_domains",
    # nested / related structures
    "examples",
    "subsenses",
    "variants",
    "variant_relations",
    "relations",
    "illustrations",
)


def _has_content(value: Any) -> bool:
    """Return True if ``value`` carries any non-empty content (recursively).

    * ``None`` -> False
    * ``str``  -> True only if it has non-whitespace characters
    * ``dict`` -> True if any value has content
    * list/tuple/set -> True if any element has content
    * ``bool`` -> False (booleans are not dictionary content)
    * numbers -> True only if non-zero
    """
    if value is None:
        return False
    if isinstance(value, str):
        return bool(value.strip())
    if isinstance(value, dict):
        return any(_has_content(v) for v in value.values())
    if isinstance(value, (list, tuple, set)):
        return any(_has_content(v) for v in value)
    if isinstance(value, bool):
        return False
    if isinstance(value, (int, float)):
        return value != 0
    return True


def sense_has_meaningful_content(sense: Optional[Dict[str, Any]]) -> bool:
    """Return True if ``sense`` carries any meaningful content.

    An empty shell (no definition, gloss, examples, notes, ...) returns False
    and is treated as a ghost/template sense.
    """
    if not isinstance(sense, dict):
        return False
    for field in _CONTENT_FIELDS:
        if field in sense and _has_content(sense[field]):
            return True
    return False


def sanitize_submitted_senses(senses: Optional[List[Dict[str, Any]]]) -> List[Dict[str, Any]]:
    """Drop only truly empty (ghost/template) senses; preserve anything with content.

    Args:
        senses: The submitted sense list (may be None or empty).

    Returns:
        A new list containing only senses that carry meaningful content.
    """
    if not senses:
        return []
    sanitized: List[Dict[str, Any]] = []
    for s in senses:
        if sense_has_meaningful_content(s):
            sanitized.append(s)
        else:
            sid = s.get("id") if isinstance(s, dict) else None
            logger.info(
                "[SENSE SANITIZE] Dropping empty/template sense from submission: id=%s",
                sid,
            )
    return sanitized