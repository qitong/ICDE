"""Read-only enforcement and integrity verification for `DatasetType.RAW` files."""

from __future__ import annotations

import hashlib
import os
import stat
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Set, Tuple, Union

from sqlalchemy.orm import Session

from app.models.dataset import Dataset, DatasetFile, DatasetType

RAW_FILE_READONLY_MODE: int = stat.S_IRUSR | stat.S_IRGRP | stat.S_IROTH  # 0o444
RAW_DIR_READONLY_MODE: int = (
    stat.S_IRUSR
    | stat.S_IXUSR
    | stat.S_IRGRP
    | stat.S_IXGRP
    | stat.S_IROTH
    | stat.S_IXOTH
)  # 0o555


class ReadOnlyDatasetViolationError(PermissionError):
    """Raised when any operation attempts to mutate or tamper with a `RAW` dataset."""

    def __init__(
        self,
        message: str,
        *,
        target_path: Optional[str] = None,
        dataset_id: Optional[str] = None,
    ) -> None:
        super().__init__(message)
        self.target_path = target_path
        self.dataset_id = dataset_id


@dataclass(frozen=True)
class RawFileDigest:
    """Cryptographic fingerprint of a protected `RAW` file."""

    dataset_id: str
    file_path: str
    sha256: str
    size: int
    mode: Optional[int] = None


@dataclass(frozen=True)
class RawSnapshot:
    """Snapshot of all `RAW` files, folder inventories, and optional POSIX read-only modes."""

    files: Dict[str, RawFileDigest]
    folder_inventories: Dict[str, Tuple[str, Set[str]]]
    dir_modes: Dict[str, Tuple[str, int]] = field(default_factory=dict)
    enforce_readonly_modes: bool = False


class WorkspaceGuard:
    """
    Enforces strict read-only immutability on all `DatasetType.RAW` folders and files.

    Defense-in-depth mechanisms:
    1. Canonical `Path.resolve()` + symlink & `../` traversal checks rejecting writes/deletes.
    2. Pre/post-turn cryptographic SHA-256 verification (`snapshot_raw_files` /
       `verify_raw_files_unchanged`).
    3. POSIX file mode helper (`0o444` lock on `RAW` files, safely restored only for
       explicit user-initiated dataset deletion).
    """

    def __init__(self, db: Session, workspace_root: Optional[Union[str, Path]] = None) -> None:
        self.db = db
        self._raw_workspace_root = Path(workspace_root).expanduser() if workspace_root else None
        self.workspace_root = (
            self._raw_workspace_root.resolve() if self._raw_workspace_root else None
        )

    def list_raw_datasets(self, project_id: Optional[str] = None) -> List[Dataset]:
        """Return `DatasetType.RAW` datasets (all projects by default for write safety)."""
        query = self.db.query(Dataset).filter(Dataset.type == DatasetType.RAW)
        if project_id is not None:
            query = query.filter(Dataset.project_id == project_id)
        return query.all()

    @staticmethod
    def _verify_confined_nonsymlink_path(
        raw_candidate: Path,
        resolved_anchor: Path,
    ) -> Optional[Path]:
        """
        Verify that `raw_candidate` contains no `..` traversal segments, exists inside
        `resolved_anchor` (`resolved != resolved_anchor` and `is_relative_to(resolved_anchor)`),
        and has zero symlink components at every level from `raw_candidate` up to `resolved_anchor`
        (and downward along `resolved.relative_to(resolved_anchor)`).
        """
        if ".." in raw_candidate.parts:
            return None

        cur = raw_candidate
        reached_anchor = False
        while True:
            try:
                st = os.lstat(cur)
            except OSError:
                return None
            if stat.S_ISLNK(st.st_mode):
                return None
            try:
                cur_resolved = cur.resolve(strict=True)
            except OSError:
                return None
            if cur_resolved == resolved_anchor:
                reached_anchor = True
                break
            if cur.parent == cur:
                break
            cur = cur.parent

        if not reached_anchor:
            return None

        try:
            resolved_target = raw_candidate.resolve(strict=True)
        except OSError:
            return None

        if resolved_target == resolved_anchor or not resolved_target.is_relative_to(resolved_anchor):
            return None

        rel_parts = resolved_target.relative_to(resolved_anchor).parts
        probe = resolved_anchor
        for part in rel_parts:
            probe = probe / part
            try:
                st = os.lstat(probe)
            except OSError:
                return None
            if stat.S_ISLNK(st.st_mode):
                return None

        return resolved_target

    def count_verified_protected_raw_datasets(self, project_id: Optional[str] = None) -> int:
        """
        Count `DatasetType.RAW` datasets whose folder and registered files:
        1. Have a non-empty existing `dataset.folder_path` confined strictly inside `workspace_root`;
        2. Contain zero symlink components at every path level from `workspace_root` to the dataset
           folder and to every registered `DatasetFile.file_path` (each confined inside `folder_path`);
        3. Enforce actual POSIX read-only permissions (zero write bits, e.g. `0o444` files / `0o555` dirs).
        """
        import app.config as app_config

        raw_root = (
            self._raw_workspace_root
            if self._raw_workspace_root is not None
            else Path(app_config.UPLOAD_DIR).expanduser()
        )
        try:
            root_lstat = os.lstat(raw_root)
        except OSError:
            return 0
        if stat.S_ISLNK(root_lstat.st_mode) or not stat.S_ISDIR(root_lstat.st_mode):
            return 0
        try:
            resolved_root = raw_root.resolve(strict=True)
        except OSError:
            return 0

        write_bits = stat.S_IWUSR | stat.S_IWGRP | stat.S_IWOTH  # 0o222
        verified = 0
        for ds in self.list_raw_datasets(project_id=project_id):
            if not ds.folder_path or not ds.folder_path.strip():
                continue

            raw_folder = Path(ds.folder_path).expanduser()
            resolved_folder = self._verify_confined_nonsymlink_path(raw_folder, resolved_root)
            if resolved_folder is None or not resolved_folder.is_dir():
                continue
            if (resolved_folder.stat().st_mode & write_bits) != 0:
                continue

            if not ds.files:
                continue

            registered_files: List[Path] = []
            files_valid = True
            for ds_file in ds.files:
                if not ds_file.file_path or not ds_file.file_path.strip():
                    files_valid = False
                    break
                raw_file = Path(ds_file.file_path).expanduser()
                resolved_file = self._verify_confined_nonsymlink_path(raw_file, resolved_folder)
                if resolved_file is None or not resolved_file.is_file():
                    files_valid = False
                    break
                if (resolved_file.stat().st_mode & write_bits) != 0:
                    files_valid = False
                    break
                registered_files.append(resolved_file)

            if not files_valid or not registered_files:
                continue

            tree_valid = True
            discovered_files: List[Path] = []
            for root_str, subdirs, files in os.walk(resolved_folder, followlinks=False):
                root_path = Path(root_str)
                for dname in subdirs:
                    dpath = root_path / dname
                    try:
                        dst = os.lstat(dpath)
                    except OSError:
                        tree_valid = False
                        break
                    if stat.S_ISLNK(dst.st_mode) or (dst.st_mode & write_bits) != 0:
                        tree_valid = False
                        break
                if not tree_valid:
                    break
                for fname in files:
                    fpath = root_path / fname
                    try:
                        fst = os.lstat(fpath)
                    except OSError:
                        tree_valid = False
                        break
                    if (
                        stat.S_ISLNK(fst.st_mode)
                        or not stat.S_ISREG(fst.st_mode)
                        or (fst.st_mode & write_bits) != 0
                    ):
                        tree_valid = False
                        break
                    discovered_files.append(fpath)
                if not tree_valid:
                    break

            if tree_valid and discovered_files:
                verified += 1

        return verified

    def get_protected_raw_roots(self, project_id: Optional[str] = None) -> List[Tuple[str, Path]]:
        """
        Return `(dataset_id, canonical_path)` pairs for RAW folders and files.

        With no project_id, include every project and unowned dataset for write safety.
        An explicit project_id limits results to that exact project.
        """
        protected: List[Tuple[str, Path]] = []
        seen: Set[Tuple[str, str]] = set()

        for ds in self.list_raw_datasets(project_id=project_id):
            if ds.folder_path:
                resolved_folder = Path(ds.folder_path).expanduser().resolve(strict=False)
                key = (ds.id, str(resolved_folder))
                if key not in seen:
                    seen.add(key)
                    protected.append((ds.id, resolved_folder))

            for ds_file in ds.files:
                if ds_file.file_path:
                    resolved_file = Path(ds_file.file_path).expanduser().resolve(strict=False)
                    key = (ds.id, str(resolved_file))
                    if key not in seen:
                        seen.add(key)
                        protected.append((ds.id, resolved_file))

        return protected

    def assert_writable(
        self,
        target_path: Union[str, Path],
        *,
        base_dir: Optional[Union[str, Path]] = None,
        is_directory_delete: bool = False,
    ) -> Path:
        """
        Validate that `target_path` does not target, traverse into, or symlink to any `RAW`
        dataset folder or file. Raises `ReadOnlyDatasetViolationError` on violation.
        """
        raw_candidate = Path(target_path).expanduser()
        if not raw_candidate.is_absolute():
            anchor = Path(base_dir).resolve(strict=False) if base_dir else (
                self.workspace_root or Path.cwd().resolve(strict=False)
            )
            candidate = anchor / raw_candidate
        else:
            candidate = raw_candidate

        resolved_target = candidate.resolve(strict=False)
        protected_roots = self.get_protected_raw_roots()

        # Check every symlink component along candidate path as well
        symlink_targets: List[Path] = []
        probe = candidate
        for part_parent in [probe, *probe.parents]:
            try:
                if part_parent.is_symlink():
                    symlink_targets.append(part_parent.resolve(strict=False))
            except OSError:
                continue

        paths_to_check = [resolved_target, *symlink_targets]

        for dataset_id, protected_path in protected_roots:
            for checked_path in paths_to_check:
                if checked_path == protected_path or protected_path in checked_path.parents:
                    raise ReadOnlyDatasetViolationError(
                        f"Write/modify/delete denied: '{target_path}' resolves inside read-only "
                        f"RAW dataset '{dataset_id}' ({protected_path}).",
                        target_path=str(resolved_target),
                        dataset_id=dataset_id,
                    )
                if is_directory_delete and checked_path in protected_path.parents:
                    raise ReadOnlyDatasetViolationError(
                        f"Directory delete denied: '{target_path}' contains read-only "
                        f"RAW dataset '{dataset_id}' ({protected_path}).",
                        target_path=str(resolved_target),
                        dataset_id=dataset_id,
                    )

        return resolved_target

    @staticmethod
    def compute_sha256(file_path: Path) -> str:
        """Compute hex SHA-256 digest of a file without modifying timestamps or data."""
        hasher = hashlib.sha256()
        with open(file_path, "rb") as handle:
            for block in iter(lambda: handle.read(65536), b""):
                hasher.update(block)
        return hasher.hexdigest()

    def _resolve_verified_workspace_root(self) -> Optional[Path]:
        """Resolve `workspace_root` while rejecting missing, symlinked, or non-directory roots."""
        if self._raw_workspace_root is None:
            return None
        try:
            root_st = os.lstat(self._raw_workspace_root)
        except OSError as exc:
            raise ReadOnlyDatasetViolationError(
                f"RAW workspace root '{self._raw_workspace_root}' is unavailable.",
                target_path=str(self._raw_workspace_root),
            ) from exc
        if stat.S_ISLNK(root_st.st_mode) or not stat.S_ISDIR(root_st.st_mode):
            raise ReadOnlyDatasetViolationError(
                f"RAW workspace root '{self._raw_workspace_root}' must be a real non-symlink directory.",
                target_path=str(self._raw_workspace_root),
            )
        return self._raw_workspace_root.resolve(strict=True)

    def _verify_confined_raw_target(
        self,
        raw_path: Path,
        *,
        resolved_root: Optional[Path],
        dataset_id: str,
        expect_dir: bool,
    ) -> Tuple[Path, os.stat_result]:
        """
        Verify via `os.lstat` (and `workspace_root` confinement when configured) that `raw_path`
        exists, contains zero symlinks, does not reside inside `.deleting`/`.staging`, and matches
        the required POSIX read-only mode (`0o555` for directories, `0o444` for regular files).
        """
        expanded = raw_path.expanduser()
        if resolved_root is not None:
            confined = self._verify_confined_nonsymlink_path(expanded, resolved_root)
            if confined is None:
                raise ReadOnlyDatasetViolationError(
                    f"RAW dataset path '{expanded}' (dataset '{dataset_id}') is missing, symlinked, "
                    f"or escapes workspace root '{resolved_root}'.",
                    target_path=str(expanded),
                    dataset_id=dataset_id,
                )
            rel_parts = confined.relative_to(resolved_root).parts
            if not rel_parts or rel_parts[0] in (".deleting", ".staging"):
                raise ReadOnlyDatasetViolationError(
                    f"RAW dataset path '{expanded}' (dataset '{dataset_id}') resolves into staging/deletion space.",
                    target_path=str(expanded),
                    dataset_id=dataset_id,
                )
            resolved_target = confined
        else:
            resolved_target = expanded

        try:
            st = os.lstat(resolved_target)
        except OSError as exc:
            raise ReadOnlyDatasetViolationError(
                f"RAW dataset path '{resolved_target}' (dataset '{dataset_id}') is missing on disk.",
                target_path=str(resolved_target),
                dataset_id=dataset_id,
            ) from exc

        if stat.S_ISLNK(st.st_mode):
            raise ReadOnlyDatasetViolationError(
                f"RAW dataset path '{resolved_target}' (dataset '{dataset_id}') must not be a symlink.",
                target_path=str(resolved_target),
                dataset_id=dataset_id,
            )

        actual_mode = stat.S_IMODE(st.st_mode)
        if expect_dir:
            if not stat.S_ISDIR(st.st_mode):
                raise ReadOnlyDatasetViolationError(
                    f"RAW dataset directory '{resolved_target}' (dataset '{dataset_id}') is not a directory.",
                    target_path=str(resolved_target),
                    dataset_id=dataset_id,
                )
            if actual_mode != RAW_DIR_READONLY_MODE:
                raise ReadOnlyDatasetViolationError(
                    f"RAW dataset directory '{resolved_target}' (dataset '{dataset_id}') has mode "
                    f"{oct(actual_mode)} (expected read-only 0o555).",
                    target_path=str(resolved_target),
                    dataset_id=dataset_id,
                )
        else:
            if not stat.S_ISREG(st.st_mode):
                raise ReadOnlyDatasetViolationError(
                    f"RAW dataset file '{resolved_target}' (dataset '{dataset_id}') is not a regular file.",
                    target_path=str(resolved_target),
                    dataset_id=dataset_id,
                )
            if actual_mode != RAW_FILE_READONLY_MODE:
                raise ReadOnlyDatasetViolationError(
                    f"RAW dataset file '{resolved_target}' (dataset '{dataset_id}') has mode "
                    f"{oct(actual_mode)} (expected read-only 0o444).",
                    target_path=str(resolved_target),
                    dataset_id=dataset_id,
                )

        return resolved_target.resolve(strict=False), st

    def snapshot_raw_files(
        self,
        dataset_ids: Optional[Iterable[str]] = None,
        *,
        enforce_readonly_modes: bool = False,
    ) -> RawSnapshot:
        """
        Capture SHA-256 digests and folder file inventories for `RAW` datasets.
        When `enforce_readonly_modes=True`, strictly validates `0o444` file modes, `0o555`
        directory modes, non-symlink paths, and `workspace_root` confinement fail-closed.
        """
        allowed_ids = set(dataset_ids) if dataset_ids is not None else None
        digests: Dict[str, RawFileDigest] = {}
        folder_inventories: Dict[str, Tuple[str, Set[str]]] = {}
        dir_modes: Dict[str, Tuple[str, int]] = {}
        resolved_root = self._resolve_verified_workspace_root() if enforce_readonly_modes else None

        for ds in self.list_raw_datasets():
            if allowed_ids is not None and ds.id not in allowed_ids:
                continue

            candidate_files: Set[Path] = set()
            file_modes: Dict[str, int] = {}
            folder_raw = (ds.folder_path or "").strip()

            if enforce_readonly_modes:
                if not folder_raw and (len(ds.files) > 0 or (ds.file_count or 0) > 0):
                    raise ReadOnlyDatasetViolationError(
                        f"RAW dataset '{ds.id}' is missing folder_path while files are registered.",
                        dataset_id=ds.id,
                    )
                if (ds.file_count or 0) > 0 and len(ds.files) == 0:
                    raise ReadOnlyDatasetViolationError(
                        f"RAW dataset '{ds.id}' has file_count={ds.file_count} with zero file rows.",
                        dataset_id=ds.id,
                    )
                if folder_raw:
                    folder, folder_st = self._verify_confined_raw_target(
                        Path(folder_raw),
                        resolved_root=resolved_root,
                        dataset_id=ds.id,
                        expect_dir=True,
                    )
                    dir_modes[str(folder)] = (ds.id, stat.S_IMODE(folder_st.st_mode))
                    inventory: Set[str] = set()
                    for root_str, subdirs, files in os.walk(folder, topdown=True, followlinks=False):
                        root_path = Path(root_str)
                        for dname in subdirs:
                            dpath = root_path / dname
                            resolved_sub, sub_st = self._verify_confined_raw_target(
                                dpath,
                                resolved_root=resolved_root,
                                dataset_id=ds.id,
                                expect_dir=True,
                            )
                            dir_modes[str(resolved_sub)] = (ds.id, stat.S_IMODE(sub_st.st_mode))
                        for fname in files:
                            fpath = root_path / fname
                            resolved_child, child_st = self._verify_confined_raw_target(
                                fpath,
                                resolved_root=resolved_root,
                                dataset_id=ds.id,
                                expect_dir=False,
                            )
                            candidate_files.add(resolved_child)
                            inventory.add(str(resolved_child))
                            file_modes[str(resolved_child)] = stat.S_IMODE(child_st.st_mode)
                    folder_inventories[str(folder)] = (ds.id, inventory)

                for ds_file in ds.files:
                    file_raw = (ds_file.file_path or "").strip()
                    if not file_raw:
                        raise ReadOnlyDatasetViolationError(
                            f"RAW dataset '{ds.id}' has a DatasetFile record with empty file_path.",
                            dataset_id=ds.id,
                        )
                    resolved_file, file_st = self._verify_confined_raw_target(
                        Path(file_raw),
                        resolved_root=resolved_root,
                        dataset_id=ds.id,
                        expect_dir=False,
                    )
                    parent_path = resolved_file.parent
                    if resolved_root is None or parent_path != resolved_root:
                        resolved_parent, parent_st = self._verify_confined_raw_target(
                            parent_path,
                            resolved_root=resolved_root,
                            dataset_id=ds.id,
                            expect_dir=True,
                        )
                        dir_modes[str(resolved_parent)] = (ds.id, stat.S_IMODE(parent_st.st_mode))
                    candidate_files.add(resolved_file)
                    file_modes[str(resolved_file)] = stat.S_IMODE(file_st.st_mode)
            else:
                if folder_raw:
                    folder = Path(folder_raw).expanduser().resolve(strict=False)
                    if folder.exists() and folder.is_dir():
                        inventory = set()
                        for child in folder.rglob("*"):
                            if child.is_file():
                                resolved_child = child.resolve(strict=False)
                                candidate_files.add(resolved_child)
                                inventory.add(str(resolved_child))
                        folder_inventories[str(folder)] = (ds.id, inventory)

                for ds_file in ds.files:
                    if ds_file.file_path:
                        resolved_file = Path(ds_file.file_path).expanduser().resolve(strict=False)
                        if resolved_file.exists() and resolved_file.is_file():
                            candidate_files.add(resolved_file)

            for file_path in sorted(candidate_files):
                key = str(file_path)
                st = os.lstat(file_path)
                digests[key] = RawFileDigest(
                    dataset_id=ds.id,
                    file_path=key,
                    sha256=self.compute_sha256(file_path),
                    size=st.st_size,
                    mode=file_modes.get(key, stat.S_IMODE(st.st_mode)),
                )

        return RawSnapshot(
            files=digests,
            folder_inventories=folder_inventories,
            dir_modes=dir_modes,
            enforce_readonly_modes=enforce_readonly_modes,
        )

    def verify_raw_files_unchanged(self, snapshot: RawSnapshot) -> bool:
        """
        Verify that zero `RAW` files were modified, deleted, or injected since `snapshot`,
        and (when `snapshot.enforce_readonly_modes` is enabled) that `0o444` file modes and
        `0o555` directory modes remain intact with zero symlinks.
        Raises `ReadOnlyDatasetViolationError` on any discrepancy.
        """
        resolved_root = (
            self._resolve_verified_workspace_root() if snapshot.enforce_readonly_modes else None
        )

        if snapshot.enforce_readonly_modes:
            for dir_key, (dataset_id, expected_dir_mode) in snapshot.dir_modes.items():
                _, dir_st = self._verify_confined_raw_target(
                    Path(dir_key),
                    resolved_root=resolved_root,
                    dataset_id=dataset_id,
                    expect_dir=True,
                )
                actual_dir_mode = stat.S_IMODE(dir_st.st_mode)
                if actual_dir_mode != expected_dir_mode:
                    raise ReadOnlyDatasetViolationError(
                        f"RAW dataset directory '{dir_key}' (dataset '{dataset_id}') mode drifted "
                        f"(expected {oct(expected_dir_mode)}, got {oct(actual_dir_mode)}).",
                        target_path=dir_key,
                        dataset_id=dataset_id,
                    )

        for file_key, expected in snapshot.files.items():
            path = Path(file_key)
            if snapshot.enforce_readonly_modes:
                _, file_st = self._verify_confined_raw_target(
                    path,
                    resolved_root=resolved_root,
                    dataset_id=expected.dataset_id,
                    expect_dir=False,
                )
                actual_mode = stat.S_IMODE(file_st.st_mode)
                if expected.mode is not None and actual_mode != expected.mode:
                    raise ReadOnlyDatasetViolationError(
                        f"RAW dataset file '{file_key}' (dataset '{expected.dataset_id}') mode drifted "
                        f"(expected {oct(expected.mode)}, got {oct(actual_mode)}).",
                        target_path=file_key,
                        dataset_id=expected.dataset_id,
                    )
                actual_size = file_st.st_size
            else:
                if not path.exists() or not path.is_file():
                    raise ReadOnlyDatasetViolationError(
                        f"RAW dataset file '{file_key}' (dataset '{expected.dataset_id}') was deleted!",
                        target_path=file_key,
                        dataset_id=expected.dataset_id,
                    )
                actual_size = path.stat().st_size

            actual_sha256 = self.compute_sha256(path)
            if actual_size != expected.size or actual_sha256 != expected.sha256:
                raise ReadOnlyDatasetViolationError(
                    f"RAW dataset file '{file_key}' (dataset '{expected.dataset_id}') was altered "
                    f"(expected sha256={expected.sha256[:12]}..., got {actual_sha256[:12]}...).",
                    target_path=file_key,
                    dataset_id=expected.dataset_id,
                )

        for folder_str, (dataset_id, expected_inventory) in snapshot.folder_inventories.items():
            folder = Path(folder_str)
            if snapshot.enforce_readonly_modes:
                self._verify_confined_raw_target(
                    folder,
                    resolved_root=resolved_root,
                    dataset_id=dataset_id,
                    expect_dir=True,
                )
                current_inventory: Set[str] = set()
                for root_str, subdirs, files in os.walk(folder, topdown=True, followlinks=False):
                    root_path = Path(root_str)
                    for dname in subdirs:
                        dpath = root_path / dname
                        resolved_sub, _ = self._verify_confined_raw_target(
                            dpath,
                            resolved_root=resolved_root,
                            dataset_id=dataset_id,
                            expect_dir=True,
                        )
                        if str(resolved_sub) not in snapshot.dir_modes:
                            raise ReadOnlyDatasetViolationError(
                                f"Unexpected subdirectory '{resolved_sub}' injected into RAW dataset '{dataset_id}'.",
                                target_path=str(resolved_sub),
                                dataset_id=dataset_id,
                            )
                    for fname in files:
                        fpath = root_path / fname
                        resolved_child, _ = self._verify_confined_raw_target(
                            fpath,
                            resolved_root=resolved_root,
                            dataset_id=dataset_id,
                            expect_dir=False,
                        )
                        current_inventory.add(str(resolved_child))
            else:
                if not folder.exists():
                    raise ReadOnlyDatasetViolationError(
                        f"RAW dataset folder '{folder_str}' (dataset '{dataset_id}') was removed!",
                        target_path=folder_str,
                        dataset_id=dataset_id,
                    )
                current_inventory = {
                    str(child.resolve(strict=False))
                    for child in folder.rglob("*")
                    if child.is_file()
                }

            if current_inventory != expected_inventory:
                added = current_inventory - expected_inventory
                removed = expected_inventory - current_inventory
                raise ReadOnlyDatasetViolationError(
                    f"RAW dataset folder '{folder_str}' (dataset '{dataset_id}') inventory changed "
                    f"(added={sorted(added)}, removed={sorted(removed)}).",
                    target_path=folder_str,
                    dataset_id=dataset_id,
                )

        return True

    def lock_raw_dataset_files(self, dataset_id: Optional[str] = None) -> List[Path]:
        """
        Apply OS-level read-only permissions (`0o444` on files and `0o555` on directories)
        to `DatasetType.RAW` datasets so files can neither be modified nor unlinked/renamed.
        """
        file_mode = stat.S_IRUSR | stat.S_IRGRP | stat.S_IROTH  # 0o444
        dir_mode = (
            stat.S_IRUSR
            | stat.S_IXUSR
            | stat.S_IRGRP
            | stat.S_IXGRP
            | stat.S_IROTH
            | stat.S_IXOTH
        )  # 0o555

        locked: List[Path] = []
        datasets = self.list_raw_datasets()
        for ds in datasets:
            if dataset_id is not None and ds.id != dataset_id:
                continue

            file_paths: Set[Path] = set()
            dir_paths: List[Path] = []

            if ds.folder_path:
                folder = Path(ds.folder_path).expanduser()
                if folder.exists() and folder.is_dir():
                    for root_str, subdirs, files in os.walk(folder, topdown=False):
                        root_path = Path(root_str)
                        for fname in files:
                            fpath = root_path / fname
                            if fpath.is_file() and not fpath.is_symlink():
                                file_paths.add(fpath)
                        for dname in subdirs:
                            dpath = root_path / dname
                            if dpath.is_dir() and not dpath.is_symlink():
                                dir_paths.append(dpath)
                    # Never lock the shared workspace_root itself if misconfigured as folder_path
                    if self.workspace_root is None or folder.resolve() != self.workspace_root:
                        dir_paths.append(folder)

            for ds_file in ds.files:
                if ds_file.file_path:
                    fpath = Path(ds_file.file_path).expanduser()
                    if fpath.exists() and fpath.is_file() and not fpath.is_symlink():
                        file_paths.add(fpath)

            for fpath in sorted(file_paths):
                os.chmod(fpath, file_mode)
                locked.append(fpath)

            seen_dirs: Set[str] = set()
            for dpath in dir_paths:
                dkey = str(dpath.resolve(strict=False))
                if dkey not in seen_dirs:
                    seen_dirs.add(dkey)
                    os.chmod(dpath, dir_mode)
                    locked.append(dpath)

        return locked

    @staticmethod
    def unlock_for_deletion(target: Union[Dataset, Path, str]) -> List[Path]:
        """
        Restore owner write permissions (`0o755` on directories, `0o644` on files)
        top-down strictly prior to explicit dataset deletion, post-commit staged purge,
        or test teardown. Accepts either a `Dataset` ORM instance or a filesystem path.
        """
        dir_rw_mode = (
            stat.S_IRWXU
            | stat.S_IRGRP
            | stat.S_IXGRP
            | stat.S_IROTH
            | stat.S_IXOTH
        )  # 0o755
        file_rw_mode = (
            stat.S_IRUSR
            | stat.S_IWUSR
            | stat.S_IRGRP
            | stat.S_IROTH
        )  # 0o644

        unlocked: List[Path] = []

        if isinstance(target, (str, Path)):
            root = Path(target).expanduser()
            if root.exists() and not root.is_symlink():
                if root.is_dir():
                    os.chmod(root, dir_rw_mode)
                    unlocked.append(root)
                    for root_str, subdirs, files in os.walk(root, topdown=True):
                        root_path = Path(root_str)
                        for dname in subdirs:
                            dpath = root_path / dname
                            if dpath.is_dir() and not dpath.is_symlink():
                                os.chmod(dpath, dir_rw_mode)
                                unlocked.append(dpath)
                        for fname in files:
                            fpath = root_path / fname
                            if fpath.is_file() and not fpath.is_symlink():
                                os.chmod(fpath, file_rw_mode)
                                unlocked.append(fpath)
                elif root.is_file():
                    os.chmod(root, file_rw_mode)
                    unlocked.append(root)
            return unlocked

        dataset = target
        if dataset.folder_path:
            folder = Path(dataset.folder_path).expanduser()
            if folder.exists() and folder.is_dir() and not folder.is_symlink():
                os.chmod(folder, dir_rw_mode)
                unlocked.append(folder)
                for root_str, subdirs, files in os.walk(folder, topdown=True):
                    root_path = Path(root_str)
                    for dname in subdirs:
                        dpath = root_path / dname
                        if dpath.is_dir() and not dpath.is_symlink():
                            os.chmod(dpath, dir_rw_mode)
                            unlocked.append(dpath)
                    for fname in files:
                        fpath = root_path / fname
                        if fpath.is_file() and not fpath.is_symlink():
                            os.chmod(fpath, file_rw_mode)
                            unlocked.append(fpath)

        for ds_file in dataset.files:
            if ds_file.file_path:
                fpath = Path(ds_file.file_path).expanduser()
                if fpath.exists() and fpath.is_file() and not fpath.is_symlink():
                    os.chmod(fpath, file_rw_mode)
                    if fpath not in unlocked:
                        unlocked.append(fpath)

        return unlocked
