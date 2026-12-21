from __future__ import annotations

from catering_agent.catalog.change_report import (
    CatalogChangeReport,
    FieldChange,
    RecordChange,
)


def test_report_lines_are_readable_for_a_content_owner() -> None:
    report = CatalogChangeReport(
        previous_catalog_version="v1",
        catalog_version="v2",
        changes=(
            RecordChange("menus", "menus/sample-dinner", "added"),
            RecordChange(
                "price_list_items",
                "price_list_items/r/1/lunch",
                "changed",
                (
                    FieldChange("unit_price", "30.00", "32.50"),
                    FieldChange("min_qty", None, "10"),
                ),
            ),
            RecordChange("venues", "venues/old-hall", "removed"),
        ),
    )

    assert report.summary == {"added": 1, "removed": 1, "changed": 1}
    assert report.lines() == [
        "Changes from v1 to v2: 1 added, 1 removed, 1 changed.",
        "  ADDED  menus/sample-dinner",
        "  CHANGED  price_list_items/r/1/lunch  unit_price: 30.00 -> 32.50",
        "  CHANGED  price_list_items/r/1/lunch  min_qty: (none) -> 10",
        "  REMOVED  venues/old-hall",
    ]


def test_first_catalog_is_summarised_in_one_line() -> None:
    report = CatalogChangeReport(
        previous_catalog_version=None,
        catalog_version="v1",
        changes=(RecordChange("venues", "venues/hall", "added"),),
    )

    assert report.lines() == ["First catalog: 1 records added."]
