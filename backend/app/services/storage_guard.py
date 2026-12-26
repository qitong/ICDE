"""Confine read-only analysis inputs to the active upload tree."""

from pathlib import Path

from fastapi import HTTPException

from app import config


def resolve_confined_dataset_file(file_path: str | Path) -> Path:
    """Resolve symlinks before opening a dataset file; fail closed outside UPLOAD_DIR."""
    try:
        root = Path(config.UPLOAD_DIR).resolve(strict=True)
        resolved = Path(file_path).resolve(strict=True)
    except (OSError, RuntimeError) as exc:
        raise HTTPException(status_code=422, detail="DATASET_FILE_OUTSIDE_UPLOAD_DIR") from exc
    if not resolved.is_file() or not resolved.is_relative_to(root):
        raise HTTPException(status_code=422, detail="DATASET_FILE_OUTSIDE_UPLOAD_DIR")
    return resolved
