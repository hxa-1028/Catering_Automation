"""What changed between two catalog versions, record by record.

A new import never edits an earlier catalog version; it adds a complete new
one. This report only *describes* the difference so a content owner can check
it: records are matched by their stable key (never by position in the source
file), and each changed field shows its value before and after. Moving a
record within the source file is not a change.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Any, Literal

from sqlalchemy import select
from sqlalchemy.orm import Session

from catering_agent.db.base import Base
from catering_agent.db.models import (
    BusinessRuleRecord,
    MenuItemRecord,
    MenuRecord,
    PriceListItemRecord,
    RegionalSpecificationRecord,
    VenueRecord,
)

# The fields that identify one record within its collection.
RECORD_KEY_FIELDS: dict[str, tuple[str, ...]] = {
    "regional_specifications": ("region_spec_id", "version"),
    "venues": ("venue_id",),
    "menus": ("menu_id",),
    "menu_items": ("item_id",),
    "price_list_items": ("region_spec_id", "region_spec_version", "sku"),
    "business_rules": ("region_spec_id", "region_spec_version", "rule_id"),
}

_RECORD_TYPES: dict[str, type[Base]] = {
    "regional_specifications": RegionalSpecificationRecord,
    "venues": VenueRecord,
    "menus": MenuRecord,
    "menu_items": MenuItemRecord,
    "price_list_items": PriceListItemRecord,
    "business_rules": BusinessRuleRecord,
}

# Bookkeeping columns that differ between every two versions by design.
_NOT_COMPARED = frozenset({"catalog_version", "source_ref_id"})

ChangeKind = Literal["added", "removed", "changed"]


@dataclass(frozen=True)
class FieldChange:
    field: str
    before: Any
    after: Any


@dataclass(frozen=True)
class RecordChange:
    collection: str
    key: str
    change: ChangeKind
    fields: tuple[FieldChange, ...] = ()


@dataclass(frozen=True)
class CatalogChangeReport:
    previous_catalog_version: str | None
    catalog_version: str
    changes: tuple[RecordChange, ...]

    @property
    def summary(self) -> dict[str, int]:
        counts = {"added": 0, "removed": 0, "changed": 0}
        for change in self.changes:
            counts[change.change] += 1
        return counts

    def to_json(self) -> dict[str, Any]:
        return {
            "previous_catalog_version": self.previous_catalog_version,
            "catalog_version": self.catalog_version,
            "summary": self.summary,
            "changes": [
                {
                    "collection": change.collection,
                    "key": change.key,
                    "change": change.change,
                    "fields": [
                        {
                            "field": item.field,
                            "before": item.before,
                            "after": item.after,
                        }
                        for item in change.fields
                    ],
                }
                for change in self.changes
            ],
        }

    def lines(self) -> list[str]:
        """Plain-text lines for the person running the import."""

        if self.previous_catalog_version is None:
            return [f"First catalog: {len(self.changes)} records added."]
        summary = self.summary
        lines = [
            f"Changes from {self.previous_catalog_version} to "
            f"{self.catalog_version}: {summary['added']} added, "
            f"{summary['removed']} removed, {summary['changed']} changed."
        ]
        for change in self.changes:
            if change.change != "changed":
                lines.append(f"  {change.change.upper()}  {change.key}")
                continue
            for item in change.fields:
                lines.append(
                    f"  CHANGED  {change.key}  {item.field}: "
                    f"{_display(item.before)} -> {_display(item.after)}"
                )
        return lines


def build_change_report(
    session: Session, previous_catalog_version: str | None, catalog_version: str
) -> CatalogChangeReport:
    """Compare two catalog versions already stored in this session."""

    changes: list[RecordChange] = []
    for collection, record_type in _RECORD_TYPES.items():
        after = _records(session, collection, record_type, catalog_version)
        before = (
            {}
            if previous_catalog_version is None
            else _records(session, collection, record_type, previous_catalog_version)
        )
        for key in sorted(after.keys() - before.keys()):
            changes.append(RecordChange(collection, key, "added"))
        for key in sorted(before.keys() - after.keys()):
            changes.append(RecordChange(collection, key, "removed"))
        for key in sorted(before.keys() & after.keys()):
            # Compare raw values so Decimal("32") equals Decimal("32.00").
            fields = tuple(
                FieldChange(
                    name,
                    _json_safe(before[key].get(name)),
                    _json_safe(after[key][name]),
                )
                for name in sorted(after[key])
                if before[key].get(name) != after[key][name]
            )
            if fields:
                changes.append(RecordChange(collection, key, "changed", fields))
    return CatalogChangeReport(
        previous_catalog_version=previous_catalog_version,
        catalog_version=catalog_version,
        changes=tuple(changes),
    )


def _records(
    session: Session, collection: str, record_type: type[Base], catalog_version: str
) -> dict[str, dict[str, Any]]:
    table = record_type.__table__
    key_fields = RECORD_KEY_FIELDS[collection]
    compared = [
        column.name
        for column in table.columns
        if column.name not in _NOT_COMPARED and column.name not in key_fields
    ]
    rows = session.execute(
        select(table).where(table.c.catalog_version == catalog_version)
    ).mappings()
    return {
        "/".join((collection, *(str(row[name]) for name in key_fields))): {
            name: row[name] for name in compared
        }
        for row in rows
    }


def _json_safe(value: object) -> Any:
    # Decimal keeps its exact text; floats are never produced for money.
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, Mapping):
        return {str(key): _json_safe(item) for key, item in value.items()}
    if isinstance(value, list | tuple):
        return [_json_safe(item) for item in value]
    return value


def _display(value: object) -> str:
    return "(none)" if value is None else str(value)
