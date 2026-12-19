"""Key regional specifications by their immutable catalog version.

Revision ID: 20261210_0005
Revises: 20261128_0004
Create Date: 2026-12-10
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "20261210_0005"
down_revision: str | Sequence[str] | None = "20261128_0004"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_REGIONAL_CHILD_TABLES = (
    "venues",
    "menus",
    "price_list_items",
    "business_rules",
    "proposals",
)


def _drop_primary_key(table_name: str) -> None:
    op.execute(
        sa.text(
            f"""
            DO $$
            DECLARE primary_key_name text;
            BEGIN
              SELECT conname INTO primary_key_name
              FROM pg_constraint
              WHERE conrelid = '{table_name}'::regclass AND contype = 'p';
              IF primary_key_name IS NOT NULL THEN
                EXECUTE format('ALTER TABLE %s DROP CONSTRAINT %I',
                  '{table_name}', primary_key_name);
              END IF;
            END $$;
            """
        )
    )


def _drop_regional_specification_foreign_keys() -> None:
    for table_name in _REGIONAL_CHILD_TABLES:
        op.execute(
            sa.text(
                f"""
                DO $$
                DECLARE foreign_key_name text;
                BEGIN
                  FOR foreign_key_name IN
                    SELECT conname
                    FROM pg_constraint
                    WHERE conrelid = '{table_name}'::regclass
                      AND confrelid = 'regional_specifications'::regclass
                      AND contype = 'f'
                  LOOP
                    EXECUTE format('ALTER TABLE {table_name} DROP CONSTRAINT %I',
                      foreign_key_name);
                  END LOOP;
                END $$;
                """
            )
        )


def _create_regional_specification_foreign_keys() -> None:
    for table_name in _REGIONAL_CHILD_TABLES:
        op.create_foreign_key(
            f"fk_{table_name}_regional_specification_catalog_version",
            table_name,
            "regional_specifications",
            ["region_spec_id", "region_spec_version", "catalog_version"],
            ["region_spec_id", "version", "catalog_version"],
        )


def upgrade() -> None:
    _drop_regional_specification_foreign_keys()
    _drop_primary_key("regional_specifications")
    op.create_primary_key(
        "pk_regional_specifications",
        "regional_specifications",
        ["region_spec_id", "version", "catalog_version"],
    )
    _create_regional_specification_foreign_keys()


def downgrade() -> None:
    op.execute(
        sa.text(
            """
            DO $$
            BEGIN
              IF EXISTS (
                SELECT 1 FROM regional_specifications
                GROUP BY region_spec_id, version HAVING count(*) > 1
              ) THEN
                RAISE EXCEPTION
                  'cannot downgrade regional specification versioning: '
                  'multiple catalog snapshots exist';
              END IF;
            END $$;
            """
        )
    )
    _drop_regional_specification_foreign_keys()
    _drop_primary_key("regional_specifications")
    op.create_primary_key(
        "pk_regional_specifications",
        "regional_specifications",
        ["region_spec_id", "version"],
    )
    for table_name in _REGIONAL_CHILD_TABLES:
        op.create_foreign_key(
            f"fk_{table_name}_regional_specification",
            table_name,
            "regional_specifications",
            ["region_spec_id", "region_spec_version"],
            ["region_spec_id", "version"],
        )
