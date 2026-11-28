"""Zotero base-field resolution.

Several Zotero item types store a *base* field under a type-specific key: a
statute's title is ``nameOfAct``, a case's is ``caseName``, an email's is
``subject``; likewise ``date`` -> ``dateEnacted`` for a statute, and so on.
The Web API writes the raw key, so a generic ``title=`` update has to be routed
to the type's actual field, and a field's validity has to be judged against the
type's declared field set rather than its presence on a fetched item.

The mapping lives in Zotero's global schema (``/schema``, the same document the
desktop client uses); pyzotero does not surface the ``baseField`` attribute, so
we carry a trimmed slice of it:

    {"version": N,
     "itemTypes": {type: {actualField: baseField, ...}, ...},
     "creatorTypes": {type: [creatorType, ...], ...},   # primary first
     "csl": <the schema's own CSL crosswalk: types, fields, names>}

``itemTypes[type]`` doubles as the type's valid-field set (its keys) and its
base->actual inverse (invert the mapping). ``creatorTypes`` and ``csl`` drive
the CSL JSON importer (see the CSL crosswalk section below).

The table is a copy (``data/zotero_basefields.json``) that ships with the
package. This module never downloads it: refresh the copy between releases.

Zotero has no user- or library-defined item types, so the global schema is
authoritative for every library.
"""

from __future__ import annotations

import json
from pathlib import Path

SCHEMA_URL = "https://api.zotero.org/schema"
DATA_FILE = Path(__file__).parent / "data" / "zotero_basefields.json"
REFRESH_TTL_SECONDS = 7 * 24 * 3600  # weekly; renames are structurally frozen
# Back-off after a failed refresh. Without it a machine that simply has no route
# to api.zotero.org — the local-only, offline case this server explicitly
# supports — retries on every single startup and prints a warning every time.
FAILED_REFRESH_BACKOFF_SECONDS = 24 * 3600

_table_cache: dict | None = None  # process memo for the active table


# ---------------------------------------------------------------------------
# Table loading
# ---------------------------------------------------------------------------



def _load_vendored() -> dict:
    return json.loads(DATA_FILE.read_text(encoding="utf-8"))














def get_table() -> dict:
    """Return the active table (on-disk cache if present, else vendored)."""
    global _table_cache
    if _table_cache is None:
        # This package never downloads the schema: the copy that ships with
        # it is the only source, so the server makes no network call of its own.
        _table_cache = _load_vendored()
    return _table_cache


def _fields(item_type: str) -> dict[str, str]:
    return get_table()["itemTypes"].get(item_type, {})


# ---------------------------------------------------------------------------
# Resolution / validation
# ---------------------------------------------------------------------------

def resolve_field(item_type: str, field: str) -> str:
    """Route a generic/base ``field`` to ``item_type``'s actual field key.

    ``title`` -> ``nameOfAct`` for a statute. A field that is already the
    type's actual key, or is unknown, is returned unchanged (the caller then
    validates it with :func:`valid_fields`).
    """
    for actual, base in _fields(item_type).items():
        if base == field:
            return actual
    return field


def valid_fields(item_type: str) -> set[str]:
    """The set of field keys valid for ``item_type`` (empty if unknown)."""
    return set(_fields(item_type).keys())


def base_field_of(item_type: str, field: str) -> str:
    """The Zotero base field for ``item_type``'s ``field`` — the inverse of
    :func:`resolve_field` (``nameOfAct`` -> ``title`` for a statute; a native
    field is its own base).

    ``update_item`` uses it on an item type change to carry a value from the
    old type's field to the new type's field that shares its base
    (``publicationTitle`` -> ``proceedingsTitle`` via ``publicationTitle``).
    """
    return _fields(item_type).get(field, field)


# ---------------------------------------------------------------------------
# CSL crosswalk
# ---------------------------------------------------------------------------
#
# Zotero's schema also carries its own CSL mapping (``csl``): each CSL text
# variable -> the Zotero base fields it fills, each CSL date variable -> its
# base field, each Zotero creator type -> its CSL name variable. Combined with
# the base-field resolution above, a CSL variable lands in whatever field an
# item type uses for it (``number`` -> ``reportNumber`` for a report, plain
# ``number`` for a standard; ``authority`` -> ``organization`` for a standard),
# and a type or field Zotero adds is covered by the next schema refresh instead
# of a code change.

def _slice(key: str) -> dict:
    """``key`` from the active table, or from the vendored floor when the
    active table is an on-disk cache written before that slice existed."""
    value = get_table().get(key)
    return value if isinstance(value, dict) and value else _load_vendored().get(key, {})


def csl_item_type(csl_type: str) -> str | None:
    """The Zotero item type Zotero imports CSL type ``csl_type`` as (its first
    listed one), or None for a CSL type the crosswalk does not know."""
    types = _slice("csl").get("types", {}).get(csl_type)
    return types[0] if types else None


def csl_text_fields() -> dict[str, list[str]]:
    """CSL text variable -> the Zotero base fields it maps to, in Zotero's order."""
    return _slice("csl").get("fields", {}).get("text", {})


def csl_date_fields() -> dict[str, str]:
    """CSL date variable -> its Zotero base field (``accessed`` -> ``accessDate``)."""
    return _slice("csl").get("fields", {}).get("date", {})


def csl_name_variables() -> list[str]:
    """Every CSL name variable Zotero maps a creator type to."""
    return list(dict.fromkeys(_slice("csl").get("names", {}).values()))


def creator_types(item_type: str) -> list[str]:
    """``item_type``'s valid creator types, its primary one first."""
    return _slice("creatorTypes").get(item_type, [])


def creator_type_for(item_type: str, csl_name: str) -> str | None:
    """The creator type ``item_type`` uses for CSL name variable ``csl_name``
    (``container-author`` -> ``bookAuthor`` for a book section), or None when
    the type has no creator type that maps to it."""
    valid = creator_types(item_type)
    for creator_type, name in _slice("csl").get("names", {}).items():
        if name == csl_name and creator_type in valid:
            return creator_type
    return None


# ---------------------------------------------------------------------------
# Refresh
# ---------------------------------------------------------------------------

