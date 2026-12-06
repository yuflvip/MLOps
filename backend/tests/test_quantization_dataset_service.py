from pathlib import Path

import pytest

from app.application.services import QuantizationDatasetService
from app.domain.common.exceptions import (
    QuantizationDatasetConflictError,
    QuantizationDatasetValidationError,
)
from app.infrastructure.db import Base, build_session_factory
from app.infrastructure.repositories import QuantizationDatasetRepository


def _build_service(tmp_path: Path):
    session_factory = build_session_factory("sqlite+pysqlite:///:memory:")
    Base.metadata.create_all(session_factory.kw["bind"])
    session = session_factory()
    service = QuantizationDatasetService(
        QuantizationDatasetRepository(session),
        storage_root=tmp_path / "quantization",
        max_image_size_mb=1,
    )
    return service, session


def test_upload_and_delete_images_rewrites_ref_img_list(tmp_path: Path) -> None:
    service, session = _build_service(tmp_path)
    try:
        dataset = service.create_dataset(
            name="3403 calibration",
            directory_name="hisi3403_calibration",
            description=None,
        )

        assert Path(dataset["storage_path"]).name == "hisi3403_calibration"

        first = service.upload_image(
            dataset["id"], filename="sample.jpg", content=b"first-image"
        )
        second = service.upload_image(
            dataset["id"], filename="sample.jpg", content=b"second-image"
        )

        assert first["image"]["name"] == "sample.jpg"
        assert second["image"]["name"] == "sample.jpg"
        assert second["dataset"]["image_count"] == 1
        assert (
            Path(dataset["storage_path"]) / "images" / "sample.jpg"
        ).read_bytes() == b"second-image"

        image_list_path = Path(second["dataset"]["image_list_path"])
        lines = image_list_path.read_text(encoding="utf-8").splitlines()
        assert lines == [
            str(Path(dataset["storage_path"]) / "images" / "sample.jpg"),
        ]

        updated = service.delete_images(dataset["id"], ["sample.jpg"])
        assert updated["image_count"] == 0
        assert image_list_path.read_text(encoding="utf-8") == ""
    finally:
        session.close()


def test_delete_dataset_removes_managed_directory(tmp_path: Path) -> None:
    service, session = _build_service(tmp_path)
    try:
        dataset = service.create_dataset(
            name="temporary", directory_name="temporary_dataset", description=None
        )
        storage_path = Path(dataset["storage_path"])
        assert storage_path.is_dir()

        assert service.delete_dataset(dataset["id"]) is True
        assert not storage_path.exists()
    finally:
        session.close()


def test_create_dataset_rejects_invalid_or_duplicate_directory_name(
    tmp_path: Path,
) -> None:
    service, session = _build_service(tmp_path)
    try:
        with pytest.raises(QuantizationDatasetValidationError, match="目录名称"):
            service.create_dataset(
                name="invalid", directory_name="../outside", description=None
            )

        service.create_dataset(
            name="first", directory_name="readable_dataset", description=None
        )
        with pytest.raises(QuantizationDatasetConflictError, match="目录"):
            service.create_dataset(
                name="second", directory_name="readable_dataset", description=None
            )
    finally:
        session.close()


def test_regenerate_image_list_scans_current_images(tmp_path: Path) -> None:
    service, session = _build_service(tmp_path)
    try:
        dataset = service.create_dataset(
            name="regenerate", directory_name="regenerate_dataset", description=None
        )
        storage_path = Path(dataset["storage_path"])
        image_path = storage_path / "images" / "manual.jpg"
        image_path.write_bytes(b"manual-image")

        updated = service.regenerate_image_list(dataset["id"])

        assert updated["image_count"] == 1
        assert updated["size_bytes"] == len(b"manual-image")
        assert (storage_path / "ref_img_list.txt").read_text(
            encoding="utf-8"
        ).splitlines() == [str(image_path)]
    finally:
        session.close()


def test_relative_storage_and_relocation_refreshes_image_list(tmp_path):
    import shutil
    from app.infrastructure.db.models import QuantizationDatasetModel
    service, session = _build_service(tmp_path)
    try:
        dataset = service.create_dataset(name="move", directory_name="move", description=None)
        service.upload_image(dataset["id"], filename="a.jpg", content=b"image")
        row = session.get(QuantizationDatasetModel, dataset["id"])
        assert row.storage_path == "move"
        old = Path(dataset["storage_path"])
        new_root = tmp_path / "new" / "quantization"
        shutil.copytree(old, new_root / "move")
        # Legacy absolute record and both copies present: current root must win.
        row.storage_path = str(old)
        session.commit()
        moved = QuantizationDatasetService(QuantizationDatasetRepository(session), storage_root=new_root, max_image_size_mb=1)
        assert moved.get_dataset(row.id)["storage_path"] == str(new_root / "move")
        image_list = moved.resolve_image_list(row.id)
        assert image_list.read_text().splitlines() == [str(new_root / "move/images/a.jpg")]
        moved.upload_image(row.id, filename="b.jpg", content=b"new")
        assert not (old / "images/b.jpg").exists()
    finally:
        session.close()


def test_dataset_directory_cannot_escape_root(tmp_path):
    from app.infrastructure.quantization_paths import resolve_dataset_directory
    root = tmp_path / "quantization"
    root.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    (root / "escape").symlink_to(outside, target_is_directory=True)
    for value in ("../outside", "escape", str(outside)):
        with pytest.raises(ValueError):
            resolve_dataset_directory(value, root)


@pytest.mark.parametrize("legacy_path", [False, True])
def test_edit_directory_moves_images_and_refreshes_paths(tmp_path, legacy_path):
    from app.api.schemas.quantization_dataset import QuantizationDatasetUpdateRequest
    from app.infrastructure.db.models import QuantizationDatasetModel
    service, session = _build_service(tmp_path)
    try:
        dataset = service.create_dataset(name="original", directory_name="original", description=None)
        service.upload_image(dataset["id"], filename="a.jpg", content=b"first-image")
        old_path = Path(dataset["storage_path"])
        if legacy_path:
            session.get(QuantizationDatasetModel, dataset["id"]).storage_path = str(old_path)
            session.commit()
        payload = QuantizationDatasetUpdateRequest(
            name="renamed", directory_name=" renamed_samples ", description="new description")
        updated = service.update_dataset(dataset["id"], **payload.model_dump())
        new_path = old_path.with_name("renamed_samples")
        assert updated["id"] == dataset["id"]
        assert updated["name"] == "renamed" and updated["description"] == "new description"
        assert updated["directory_name"] == "renamed_samples"
        assert updated["storage_path"] == str(new_path)
        assert not old_path.exists()
        assert service.resolve_image(dataset["id"], "a.jpg").read_bytes() == b"first-image"
        assert Path(updated["image_list_path"]).read_text().splitlines() == [str(new_path / "images/a.jpg")]
        assert updated["image_count"] == 1 and updated["size_bytes"] == len(b"first-image")
        assert session.get(QuantizationDatasetModel, dataset["id"]).storage_path == "renamed_samples"
        # Clients omitting the optional directory field keep the existing directory.
        unchanged = service.update_dataset(dataset["id"], name="metadata only", description=None)
        assert unchanged["directory_name"] == "renamed_samples"
        service.upload_image(dataset["id"], filename="b.png", content=b"second-image")
        assert service.list_images(dataset["id"], page=1, page_size=10)["total"] == 2
    finally:
        session.close()


@pytest.mark.parametrize("directory_name", ["", "../outside", "/absolute", "bad name", "x" * 129])
def test_edit_rejects_invalid_directory_names(tmp_path, directory_name):
    service, session = _build_service(tmp_path)
    try:
        dataset = service.create_dataset(name="original", directory_name="original", description=None)
        with pytest.raises(QuantizationDatasetValidationError, match="目录名称"):
            service.update_dataset(dataset["id"], name="original", description=None, directory_name=directory_name)
        assert Path(dataset["storage_path"]).is_dir()
        assert service.get_dataset(dataset["id"])["directory_name"] == "original"
    finally:
        session.close()


@pytest.mark.parametrize("conflict", ["dataset", "missing_directory", "existing_directory", "symlink"])
def test_edit_rejects_directory_conflicts_without_overwriting(tmp_path, conflict):
    service, session = _build_service(tmp_path)
    try:
        dataset = service.create_dataset(name="original", directory_name="original", description=None)
        destination = Path(dataset["storage_path"]).with_name("taken")
        if conflict in {"dataset", "missing_directory"}:
            service.create_dataset(name="other", directory_name="taken", description=None)
            if conflict == "missing_directory":
                import shutil
                shutil.rmtree(destination)
        elif conflict == "symlink":
            destination.symlink_to(tmp_path / "missing", target_is_directory=True)
        else:
            destination.mkdir()
        with pytest.raises(QuantizationDatasetConflictError, match="目录"):
            service.update_dataset(dataset["id"], name="renamed", description=None, directory_name="taken")
        assert Path(dataset["storage_path"]).is_dir()
        assert service.get_dataset(dataset["id"])["name"] == "original"
    finally:
        session.close()


@pytest.mark.parametrize("failure", ["commit", "image_list"])
def test_failed_directory_rename_restores_files_and_database(tmp_path, monkeypatch, failure):
    service, session = _build_service(tmp_path)
    try:
        dataset = service.create_dataset(name="original", directory_name="original", description=None)
        service.upload_image(dataset["id"], filename="a.jpg", content=b"image")
        original_list = Path(dataset["image_list_path"]).read_bytes()
        original_sync = service._sync_dataset_files

        def fail(*args):
            if failure == "image_list":
                original_sync(*args)
            raise RuntimeError("simulated failure")

        if failure == "commit":
            monkeypatch.setattr(service._repository, "commit", fail)
        else:
            monkeypatch.setattr(service, "_sync_dataset_files", fail)
        with pytest.raises(RuntimeError, match="simulated failure"):
            service.update_dataset(dataset["id"], name="renamed", description=None, directory_name="renamed")
        restored = service.get_dataset(dataset["id"])
        assert restored["name"] == restored["directory_name"] == "original"
        assert restored["storage_path"] == dataset["storage_path"]
        assert Path(restored["image_list_path"]).read_bytes() == original_list
        assert service.resolve_image(dataset["id"], "a.jpg").read_bytes() == b"image"
        assert not Path(dataset["storage_path"]).with_name("renamed").exists()
    finally:
        session.close()
