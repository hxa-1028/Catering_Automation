"""Make audit_events append-only in the database.

Revision ID: 20261222_0006
Revises: 20261210_0005
Create Date: 2026-12-22

Triggers reject UPDATE, DELETE, and TRUNCATE so no application path can
rewrite or remove audit history. AGENTS.md section 10 also asks for a database
role without UPDATE/DELETE on this table; that role belongs with the installer's
credential provisioning and is tracked separately. The triggers apply to every
role except a superuser who explicitly disables them.
"""

from collections.abc import Sequence

from alembic import op

revision: str = "20261222_0006"
down_revision: str | Sequence[str] | None = "20261210_0005"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        """
        CREATE FUNCTION reject_audit_event_change() RETURNS trigger
        LANGUAGE plpgsql AS $$
        BEGIN
            RAISE EXCEPTION 'audit_events is append-only: % is not allowed', TG_OP
                USING ERRCODE = 'insufficient_privilege';
        END;
        $$
        """
    )
    op.execute(
        """
        CREATE TRIGGER audit_events_no_update_or_delete
        BEFORE UPDATE OR DELETE ON audit_events
        FOR EACH ROW EXECUTE FUNCTION reject_audit_event_change()
        """
    )
    op.execute(
        """
        CREATE TRIGGER audit_events_no_truncate
        BEFORE TRUNCATE ON audit_events
        FOR EACH STATEMENT EXECUTE FUNCTION reject_audit_event_change()
        """
    )


def downgrade() -> None:
    op.execute("DROP TRIGGER IF EXISTS audit_events_no_truncate ON audit_events")
    op.execute(
        "DROP TRIGGER IF EXISTS audit_events_no_update_or_delete ON audit_events"
    )
    op.execute("DROP FUNCTION IF EXISTS reject_audit_event_change()")
