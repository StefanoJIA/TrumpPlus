"""add controlled Bilibili publish attempts

Revision ID: 0014_bilibili_publish
Revises: 0013_phase_2_5
Create Date: 2026-09-04
"""

from alembic import op
import sqlalchemy as sa


revision = "0014_bilibili_publish"
down_revision = "0013_phase_2_5"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "platform_publish_attempts",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("workspace_id", sa.Integer(), sa.ForeignKey("workspaces.id"), nullable=True),
        sa.Column("brief_id", sa.Integer(), sa.ForeignKey("brief_scripts.id"), nullable=False),
        sa.Column("platform_package_id", sa.Integer(), sa.ForeignKey("platform_packages.id"), nullable=False),
        sa.Column("platform", sa.String(length=40), nullable=False, server_default="bilibili"),
        sa.Column("provider", sa.String(length=80), nullable=False, server_default="biliup_cli"),
        sa.Column("status", sa.String(length=40), nullable=False, server_default="pending"),
        sa.Column("external_id", sa.String(length=120), nullable=True),
        sa.Column("external_url", sa.String(length=1000), nullable=True),
        sa.Column("request_json", sa.JSON(), nullable=False),
        sa.Column("response_json", sa.JSON(), nullable=False),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column("requested_by", sa.String(length=120), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
    )
    op.create_index("ix_platform_publish_attempts_brief_platform", "platform_publish_attempts", ["brief_id", "platform"])


def downgrade() -> None:
    op.drop_index("ix_platform_publish_attempts_brief_platform", table_name="platform_publish_attempts")
    op.drop_table("platform_publish_attempts")
