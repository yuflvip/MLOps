"""store portable paths relative to the configured package storage root"""
from alembic import op
import sqlalchemy as sa
import re

revision = "f02b4367cd85"
down_revision = "e91a3256bc74"
branch_labels = None
depends_on = None


def upgrade():
    connection = op.get_bind()
    rows = connection.execute(sa.text("SELECT id, project_key, package_name, local_path, unpacked_path FROM weight_packages")).fetchall()
    for row in rows:
        if not re.fullmatch(r"[A-Za-z0-9_-]+", row.project_key or ""):
            continue
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*\.tgz", row.package_name or "") or ".." in row.package_name:
            continue
        archive = row.project_key + "/" + row.package_name
        unpacked = archive[:-4]
        def matches(value, relative):
            normalized = (value or "").replace("\\", "/").rstrip("/")
            return normalized == relative or normalized.endswith("/" + relative)
        # Only convert known generated directory layouts, never arbitrary paths.
        if matches(row.local_path, archive) and matches(row.unpacked_path, unpacked):
            connection.execute(sa.text("UPDATE weight_packages SET local_path=:archive, unpacked_path=:unpacked WHERE id=:id"),
                               {"id": row.id, "archive": archive, "unpacked": unpacked})


def downgrade():
    # Relative paths remain valid and cannot recover the old machine's mount.
    pass
