"""Store calibration dataset directories relative to the configured root."""
from pathlib import Path
from alembic import op
import sqlalchemy as sa
from app.infrastructure.quantization_paths import dataset_directory_name

revision = "f13c5478de96"
down_revision = "f02b4367cd85"
branch_labels = None
depends_on = None


def upgrade():
    connection = op.get_bind()
    root = Path(op.get_context().config.attributes["quantization_storage_root"])
    rows = connection.execute(sa.text("SELECT id, storage_path FROM quantization_datasets")).fetchall()
    updates = []
    names = set()
    for row in rows:
        name = dataset_directory_name(row.storage_path, root)
        if name in names:
            raise RuntimeError("Duplicate calibration dataset directory: " + name)
        names.add(name)
        updates.append({"id": row.id, "path": name})
    for values in updates:
        connection.execute(sa.text("UPDATE quantization_datasets SET storage_path=:path WHERE id=:id"), values)


def downgrade():
    # The previous machine's absolute mount cannot be reconstructed.
    pass
