"""Portable managed calibration directories and regenerated absolute image lists."""
import os
from pathlib import Path
import re
import tempfile

SUPPORTED_IMAGE_SUFFIXES = {'.jpg', '.jpeg', '.png', '.bmp', '.webp'}
IMAGE_LIST_FILENAME = 'ref_img_list.txt'


def dataset_directory_name(stored: str, storage_root: Path) -> str:
    path = Path(stored)
    if '\\' in stored or '\x00' in stored or '..' in path.parts:
        raise ValueError('量化数据集存储路径不安全')
    if path.is_absolute():
        # Legacy records: rebase to the configured root even if the old copy exists.
        if path.parent.name != storage_root.resolve().name:
            raise ValueError('量化数据集路径超出配置的存储根目录')
        name = path.name
    else:
        name = stored
    if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_-]{0,127}', name):
        raise ValueError('量化数据集目录名称不合法')
    return name


def resolve_dataset_directory(stored: str, storage_root: Path) -> Path:
    root = storage_root.resolve()
    path = (root / dataset_directory_name(stored, root)).resolve()
    if path.parent != root:
        raise ValueError('量化数据集路径超出配置的存储根目录')
    return path


def images_directory(storage_path: Path) -> Path:
    path = (storage_path / 'images').resolve()
    if path.parent != storage_path.resolve():
        raise ValueError('量化图片目录超出数据集目录')
    return path


def image_files(storage_path: Path) -> list[Path]:
    images = images_directory(storage_path)
    if not images.is_dir():
        raise ValueError('量化图片目录不存在')
    files = [p for p in sorted(images.iterdir(), key=lambda p: p.name.lower())
             if p.is_file() and p.suffix.lower() in SUPPORTED_IMAGE_SUFFIXES]
    if any(not p.resolve().is_relative_to(images) for p in files):
        raise ValueError('量化图片路径超出数据集目录')
    return files


def ensure_image_list(storage_path: Path) -> Path:
    """Refresh stale absolute paths after relocation; do not rewrite identical lists."""
    text = ''.join(str(p.resolve()) + '\n' for p in image_files(storage_path))
    target = storage_path / IMAGE_LIST_FILENAME
    if target.is_file() and not target.is_symlink() and target.read_text(encoding='utf-8') == text:
        return target
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=storage_path,
                                         prefix='.ref_img_list-', delete=False) as handle:
            temporary = Path(handle.name)
            handle.write(text)
        os.replace(temporary, target)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
    return target
