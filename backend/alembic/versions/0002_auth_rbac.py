"""M02: users, organizations, memberships, invitations, sessions, projects, audit log.

Revision ID: 0002_auth_rbac
Revises: 0001_enable_postgis
Create Date: 2026-12-22
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql as pg

from alembic import op

revision: str = "0002_auth_rbac"
down_revision: str | None = "0001_enable_postgis"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

ROLES = ("administrator", "district_officer", "civil_engineer", "gis_analyst", "field_surveyor")


def _ts(name: str, nullable: bool = True, default: bool = False) -> sa.Column:
    return sa.Column(
        name, sa.DateTime(timezone=True), nullable=nullable,
        server_default=sa.func.now() if default else None,
    )


def _uuid_pk() -> sa.Column:
    return sa.Column("id", sa.Uuid(), primary_key=True)


def _fk(name: str, target: str, ondelete: str, nullable: bool = True) -> sa.Column:
    return sa.Column(name, sa.Uuid(), sa.ForeignKey(target, ondelete=ondelete), nullable=nullable)


def upgrade() -> None:
    role = pg.ENUM(*ROLES, name="user_role", create_type=False)
    pg.ENUM(*ROLES, name="user_role").create(op.get_bind(), checkfirst=True)

    op.create_table(
        "organizations",
        _uuid_pk(),
        sa.Column("name", sa.String(200), nullable=False),
        sa.Column("slug", sa.String(80), nullable=False, unique=True),
        sa.Column("kind", sa.String(50), nullable=False),
        sa.Column("district", sa.String(100)),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.true()),
        _ts("created_at", False, True),
        _ts("updated_at", False, True),
    )

    op.create_table(
        "users",
        _uuid_pk(),
        sa.Column("email", sa.String(320), nullable=False, unique=True),
        sa.Column("password_hash", sa.String(255), nullable=False),
        sa.Column("full_name", sa.String(200), nullable=False),
        sa.Column("phone", sa.String(30)),
        sa.Column("designation", sa.String(120)),
        sa.Column("department", sa.String(200)),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("is_platform_admin", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("failed_login_count", sa.Integer(), nullable=False, server_default="0"),
        _ts("locked_until"),
        _ts("last_login_at"),
        _ts("password_changed_at", False, True),
        _ts("created_at", False, True),
        _ts("updated_at", False, True),
    )

    op.create_table(
        "memberships",
        _uuid_pk(),
        _fk("user_id", "users.id", "CASCADE", False),
        _fk("organization_id", "organizations.id", "CASCADE", False),
        sa.Column("role", role, nullable=False),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.true()),
        _fk("invited_by_id", "users.id", "SET NULL"),
        _ts("created_at", False, True),
        _ts("updated_at", False, True),
        sa.UniqueConstraint("user_id", "organization_id"),
    )
    op.create_index("ix_memberships_organization_id", "memberships", ["organization_id"])

    op.create_table(
        "invitations",
        _uuid_pk(),
        _fk("organization_id", "organizations.id", "CASCADE", False),
        sa.Column("email", sa.String(320), nullable=False),
        sa.Column("role", role, nullable=False),
        sa.Column("token_hash", sa.String(64), nullable=False, unique=True),
        _fk("invited_by_id", "users.id", "SET NULL"),
        _ts("created_at", False, True),
        _ts("expires_at", False),
        _ts("accepted_at"),
        _fk("accepted_by_id", "users.id", "SET NULL"),
        _ts("revoked_at"),
    )
    op.create_index("ix_invitations_organization_id", "invitations", ["organization_id"])
    op.create_index("ix_invitations_email", "invitations", ["email"])

    op.create_table(
        "auth_sessions",
        _uuid_pk(),
        _fk("user_id", "users.id", "CASCADE", False),
        _ts("created_at", False, True),
        _ts("last_used_at", False, True),
        _ts("expires_at", False),
        _ts("revoked_at"),
        sa.Column("revoke_reason", sa.String(50)),
        sa.Column("user_agent", sa.String(400)),
        sa.Column("ip_address", pg.INET()),
    )
    op.create_index("ix_auth_sessions_user_id", "auth_sessions", ["user_id"])

    op.create_table(
        "refresh_tokens",
        _uuid_pk(),
        _fk("session_id", "auth_sessions.id", "CASCADE", False),
        sa.Column("token_hash", sa.String(64), nullable=False, unique=True),
        _ts("issued_at", False, True),
        _ts("expires_at", False),
        _ts("used_at"),
    )
    op.create_index("ix_refresh_tokens_session_id", "refresh_tokens", ["session_id"])

    op.create_table(
        "projects",
        _uuid_pk(),
        _fk("organization_id", "organizations.id", "RESTRICT", False),
        sa.Column("code", sa.String(40), nullable=False, unique=True),
        sa.Column("name", sa.String(200), nullable=False),
        sa.Column("description", sa.Text()),
        sa.Column("status", sa.String(20), nullable=False, server_default="active"),
        sa.Column("district", sa.String(100)),
        sa.Column("state", sa.String(100)),
        _fk("created_by_id", "users.id", "SET NULL"),
        _ts("created_at", False, True),
        _ts("updated_at", False, True),
    )
    op.create_index("ix_projects_organization_id", "projects", ["organization_id"])

    op.create_table(
        "project_members",
        _uuid_pk(),
        _fk("project_id", "projects.id", "CASCADE", False),
        _fk("user_id", "users.id", "CASCADE", False),
        sa.Column("role", role, nullable=False),
        _fk("added_by_id", "users.id", "SET NULL"),
        _ts("created_at", False, True),
        _ts("updated_at", False, True),
        sa.UniqueConstraint("project_id", "user_id"),
    )
    op.create_index("ix_project_members_project_id", "project_members", ["project_id"])
    op.create_index("ix_project_members_user_id", "project_members", ["user_id"])

    op.create_table(
        "audit_logs",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        _ts("occurred_at", False, True),
        _fk("actor_user_id", "users.id", "SET NULL"),
        sa.Column("actor_email", sa.String(320)),
        sa.Column("action", sa.String(80), nullable=False),
        sa.Column("outcome", sa.String(20), nullable=False, server_default="success"),
        sa.Column("entity_type", sa.String(60)),
        sa.Column("entity_id", sa.String(64)),
        _fk("organization_id", "organizations.id", "SET NULL"),
        _fk("project_id", "projects.id", "SET NULL"),
        sa.Column("ip_address", pg.INET()),
        sa.Column("user_agent", sa.String(400)),
        sa.Column("request_id", sa.String(64)),
        sa.Column("details", pg.JSONB(), nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("message", sa.Text()),
    )
    op.create_index("ix_audit_logs_occurred_at", "audit_logs", ["occurred_at"])
    op.create_index("ix_audit_logs_action", "audit_logs", ["action"])
    op.create_index("ix_audit_logs_actor_user_id", "audit_logs", ["actor_user_id"])
    op.create_index("ix_audit_logs_org_time", "audit_logs", ["organization_id", "occurred_at"])
    op.create_index("ix_audit_logs_project_time", "audit_logs", ["project_id", "occurred_at"])

    # The audit trail is append-only. The only UPDATE allowed is a foreign key being set to
    # NULL by ON DELETE SET NULL; actor_email keeps who acted after a user row is gone.
    op.execute("""
        CREATE FUNCTION audit_logs_immutable() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
          IF TG_OP = 'DELETE' THEN
            RAISE EXCEPTION 'audit_logs is append-only';
          END IF;
          IF ROW(NEW.id, NEW.occurred_at, NEW.actor_email, NEW.action, NEW.outcome,
                 NEW.entity_type, NEW.entity_id, NEW.ip_address, NEW.user_agent,
                 NEW.request_id, NEW.details, NEW.message)
             IS DISTINCT FROM
             ROW(OLD.id, OLD.occurred_at, OLD.actor_email, OLD.action, OLD.outcome,
                 OLD.entity_type, OLD.entity_id, OLD.ip_address, OLD.user_agent,
                 OLD.request_id, OLD.details, OLD.message)
             OR (NEW.actor_user_id IS DISTINCT FROM OLD.actor_user_id
                 AND NEW.actor_user_id IS NOT NULL)
             OR (NEW.organization_id IS DISTINCT FROM OLD.organization_id
                 AND NEW.organization_id IS NOT NULL)
             OR (NEW.project_id IS DISTINCT FROM OLD.project_id AND NEW.project_id IS NOT NULL)
          THEN
            RAISE EXCEPTION 'audit_logs is append-only';
          END IF;
          RETURN NEW;
        END $$;
    """)
    op.execute("""
        CREATE TRIGGER audit_logs_no_update_delete BEFORE UPDATE OR DELETE ON audit_logs
        FOR EACH ROW EXECUTE FUNCTION audit_logs_immutable();
    """)


def downgrade() -> None:
    op.execute("DROP TRIGGER IF EXISTS audit_logs_no_update_delete ON audit_logs")
    op.execute("DROP FUNCTION IF EXISTS audit_logs_immutable()")
    for table in ("audit_logs", "project_members", "projects", "refresh_tokens",
                  "auth_sessions", "invitations", "memberships", "users", "organizations"):
        op.drop_table(table)
    pg.ENUM(name="user_role").drop(op.get_bind(), checkfirst=True)
