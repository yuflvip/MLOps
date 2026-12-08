"""Durable, manually confirmed CORENOC catalog releases."""
from alembic import op
import sqlalchemy as sa

revision = "f24d6980ab17"
down_revision = "f13c5478de96"
branch_labels = None
depends_on = None


def upgrade():
    tables = set(sa.inspect(op.get_bind()).get_table_names())
    if "corenoc_previews" not in tables:
        op.create_table("corenoc_previews",
            sa.Column("token", sa.String(64), primary_key=True),
            sa.Column("package_id", sa.Integer(), nullable=False, index=True),
            sa.Column("package_sha256", sa.String(64), nullable=False),
            sa.Column("snapshot_json", sa.Text(), nullable=False),
            sa.Column("expires_at", sa.DateTime(), nullable=False),
            sa.Column("confirmed_at", sa.DateTime(), nullable=True),
        )
    if "corenoc_releases" not in tables:
        op.create_table("corenoc_releases",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("preview_token", sa.String(64), nullable=False, index=True),
            sa.Column("request_id", sa.String(64), nullable=False, unique=True),
            sa.Column("dedupe_key", sa.String(64), nullable=False, unique=True),
            sa.Column("package_id", sa.Integer(), nullable=False, index=True),
            sa.Column("family_id", sa.Integer(), nullable=False, index=True),
            sa.Column("package_name", sa.String(255), nullable=False),
            sa.Column("package_sha256", sa.String(64), nullable=False),
            sa.Column("target_key", sa.String(64), nullable=False),
            sa.Column("target_name", sa.String(100), nullable=False),
            sa.Column("base_url", sa.Text(), nullable=False),
            sa.Column("token_env", sa.String(128), nullable=False),
            sa.Column("payload_json", sa.Text(), nullable=False),
            sa.Column("confirmation_json", sa.Text(), nullable=False),
            sa.Column("status", sa.String(32), nullable=False, index=True),
            sa.Column("attempt_count", sa.Integer(), nullable=False),
            sa.Column("cycle_attempts", sa.Integer(), nullable=False),
            sa.Column("next_attempt_at", sa.DateTime(), nullable=True),
            sa.Column("lease_until", sa.DateTime(), nullable=True),
            sa.Column("lease_token", sa.String(32), nullable=True),
            sa.Column("error_code", sa.String(80), nullable=True),
            sa.Column("error_message", sa.Text(), nullable=True),
            sa.Column("response_json", sa.Text(), nullable=True),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.Column("updated_at", sa.DateTime(), nullable=False),
        )
    if "corenoc_attempts" not in tables:
        op.create_table("corenoc_attempts",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("release_id", sa.Integer(), sa.ForeignKey("corenoc_releases.id"), nullable=False, index=True),
            sa.Column("attempt_number", sa.Integer(), nullable=False),
            sa.Column("started_at", sa.DateTime(), nullable=False),
            sa.Column("finished_at", sa.DateTime(), nullable=True),
            sa.Column("http_status", sa.Integer(), nullable=True),
            sa.Column("error_code", sa.String(80), nullable=True),
            sa.Column("error_message", sa.Text(), nullable=True),
        )


def downgrade():
    for table in ("corenoc_attempts", "corenoc_releases", "corenoc_previews"):
        op.drop_table(table)
