"""Confine read-only analysis inputs to the active upload tree."""

from pathlib import Path

from fastapi import HTTPException

from app import config


def resolve_active_upload_dir() -> Path:
    """Match the active upload directory used by the projects and cohorts routers."""
    from app.routers import datasets as datasets_router_mod

    cfg_dir = Path(config.UPLOAD_DIR)
    ds_dir = Path(datasets_router_mod.UPLOAD_DIR)
    default_dir = config.BASE_DIR / "uploads"
    if ds_dir != default_dir and cfg_dir == default_dir:
        return ds_dir
    return cfg_dir


def resolve_confined_dataset_file(
    file_path: str | Path, *, upload_dir: Path | str | None = None,
) -> Path:
    """Resolve symlinks before opening a dataset file; fail closed outside its upload root."""
    try:
        candidate = Path(file_path)
        if ".." in candidate.parts:
            raise ValueError("Dataset file path contains traversal")
        root = Path(upload_dir if upload_dir is not None else resolve_active_upload_dir()).resolve(strict=True)
        resolved = candidate.resolve(strict=True)
    except (OSError, RuntimeError, ValueError) as exc:
        raise HTTPException(status_code=422, detail="DATASET_FILE_OUTSIDE_UPLOAD_DIR") from exc
    if not root.is_dir() or not resolved.is_file() or not resolved.is_relative_to(root):
        raise HTTPException(status_code=422, detail="DATASET_FILE_OUTSIDE_UPLOAD_DIR")
    return resolved
