"""
Comprehensive 100% `SYN-*` / `SYNTH_*` test suite for `PIS-F05` (`qitong/ICDE#5` v1):
- Single-column unique PK vectorized lock-version diff (`< 1.0s @ 5,000 × 30`, strict NaN-equivalence)
- Defensive `HTTP 404/422` contracts (duplicate PK with Q2 no-leak, missing PK, null/blank PK,
  composite PK rejection, cross-project isolation, self/multi-hop version cycles, scriptless re-derive)
- Multi-hop DAG BFS stale propagation (including PR #27 multi-parent `DatasetLineage` edges)
- Safe subprocess One-Click `Re-derive` & `RAW 0o444` cryptographic immutability

All fixtures run inside `tmp_path` (`isolate_upload_and_secret_paths` autouse fixture) leaving zero
residue in `backend/uploads/`.
"""

from __future__ import annotations

import io
from pathlib import Path
import stat
import time
from typing import Any, Dict, List, Tuple

from fastapi.testclient import TestClient
import numpy as np
import pandas as pd
import pytest

import app.config as app_config
from app.database import get_db
from app.harness.workspace_guard import WorkspaceGuard
from app.main import app
from app.models.dataset import Dataset, DatasetFile, DatasetLineage, DatasetType
from app.services.diff_calculator import DiffCalculator


@pytest.fixture
def client(test_db):
    """TestClient bound to isolated in-memory SQLite `test_db` and `tmp_path` upload directory."""
    def override_get_db():
        try:
            yield test_db
        finally:
            pass

    app.dependency_overrides[get_db] = override_get_db
    with TestClient(app) as test_client:
        yield test_client
    app.dependency_overrides.clear()

    upload_dir = Path(app_config.UPLOAD_DIR)
    if upload_dir.exists():
        WorkspaceGuard.unlock_for_deletion(upload_dir)


def _create_project(client: TestClient, name: str) -> str:
    resp = client.post(
        "/api/projects",
        json={
            "name": name,
            "description": f"[SYNTHETIC TEST] Isolated project {name}",
        },
    )
    assert resp.status_code == 201, resp.text
    return resp.json()["id"]


def _upload_csv_dataset(
    client: TestClient,
    *,
    project_id: str,
    name: str,
    df: pd.DataFrame,
    version_name: str | None = None,
    parent_dataset_id: str | None = None,
    patient_id_column: str | None = None,
) -> Dict[str, Any]:
    payload: Dict[str, Any] = {
        "name": name,
        "project_id": project_id,
    }
    if version_name is not None:
        payload["version_name"] = version_name
    if parent_dataset_id is not None:
        payload["parent_dataset_id"] = parent_dataset_id
    if patient_id_column is not None:
        payload["patient_id_column"] = patient_id_column

    create_resp = client.post("/api/datasets", json=payload)
    assert create_resp.status_code == 201, create_resp.text
    ds = create_resp.json()

    csv_bytes = df.to_csv(index=False).encode("utf-8")
    files = {"files": (f"{name}.csv", io.BytesIO(csv_bytes), "text/csv")}
    up_resp = client.post(
        f"/api/datasets/{ds['id']}/files?project_id={project_id}",
        files=files,
    )
    assert up_resp.status_code == 200, up_resp.text

    get_resp = client.get(f"/api/datasets/{ds['id']}?project_id={project_id}")
    assert get_resp.status_code == 200
    return get_resp.json()


def _build_synth_adsl_v1_and_v2() -> Tuple[pd.DataFrame, pd.DataFrame, Dict[str, Tuple[Any, Any]]]:
    """
    Build deterministic 100% synthetic lock-version pair:
    - `SYNTH_ADSL_V1`: 80 subjects (`SYN-SUBJ-0001` .. `SYN-SUBJ-0080`)
    - `SYNTH_ADSL_V2`:
      * `-5` removed (`SYN-SUBJ-0001` .. `SYN-SUBJ-0005`)
      * `+50` added (`SYN-SUBJ-0081` .. `SYN-SUBJ-0130`)
      * `~12` modified among common subjects (`SYN-SUBJ-0006` .. `SYN-SUBJ-0017`: 8 `AGE` edits + 4 `ARM` edits)
      * `+1` new column `BIOMARKER` (`PDL1_HIGH` / `PDL1_LOW`)
    """
    n_v1 = 80
    v1_rows = []
    for idx in range(1, n_v1 + 1):
        v1_rows.append(
            {
                "SUBJID": f"SYN-SUBJ-{idx:04d}",
                "AGE": 45 + (idx % 30),
                "SEX": "M" if idx % 2 == 0 else "F",
                "ARM": "SYN-ARM-EXP" if idx % 2 == 0 else "SYN-ARM-CTRL",
                "RANDFL": "N" if idx % 10 == 0 else "Y",
                "PPROTFL": "Y" if idx % 15 == 0 else "N",
                "ECOG": idx % 3,  # 0, 1, 2
            }
        )
    df_v1 = pd.DataFrame(v1_rows)

    # Remove first 5 subjects (SYN-SUBJ-0001..0005)
    df_v2_common = df_v1.iloc[5:].copy().reset_index(drop=True)

    expected_changes: Dict[str, Tuple[Any, Any]] = {}
    # Modify 12 subjects: first 8 modify AGE, next 4 modify ARM
    for offset_idx in range(8):
        subjid = df_v2_common.loc[offset_idx, "SUBJID"]
        old_age = int(df_v2_common.loc[offset_idx, "AGE"])
        new_age = old_age + 2
        df_v2_common.loc[offset_idx, "AGE"] = new_age
        expected_changes[f"{subjid}::AGE"] = (old_age, new_age)

    for offset_idx in range(8, 12):
        subjid = df_v2_common.loc[offset_idx, "SUBJID"]
        old_arm = str(df_v2_common.loc[offset_idx, "ARM"])
        new_arm = "SYN-ARM-CTRL" if old_arm == "SYN-ARM-EXP" else "SYN-ARM-EXP"
        df_v2_common.loc[offset_idx, "ARM"] = new_arm
        expected_changes[f"{subjid}::ARM"] = (old_arm, new_arm)

    # Add 50 new subjects (SYN-SUBJ-0081..0130)
    added_rows = []
    for idx in range(81, 131):
        added_rows.append(
            {
                "SUBJID": f"SYN-SUBJ-{idx:04d}",
                "AGE": 50 + (idx % 25),
                "SEX": "F" if idx % 2 == 0 else "M",
                "ARM": "SYN-ARM-EXP" if idx % 3 != 0 else "SYN-ARM-CTRL",
                "RANDFL": "Y",
                "PPROTFL": "N",
                "ECOG": idx % 2,  # 0 or 1 -> all enter FAS and SUBGROUP
            }
        )
    df_v2 = pd.concat([df_v2_common, pd.DataFrame(added_rows)], ignore_index=True)
    df_v2["BIOMARKER"] = [
        "PDL1_HIGH" if i % 2 == 0 else "PDL1_LOW" for i in range(len(df_v2))
    ]

    return df_v1, df_v2, expected_changes


class TestF05EndToEndVersionDiffStaleRederive:
    """End-to-end functional verification of Diff, Multi-Hop BFS Stale, and One-Click Re-derive."""

    def test_e2e_synth_adsl_v1_v2_diff_multihop_stale_and_rederive(
        self,
        client: TestClient,
        test_db,
    ):
        project_id = _create_project(client, "SYN-F05-LOCK-E2E")
        df_v1, df_v2, expected_changes = _build_synth_adsl_v1_and_v2()

        # 1. Upload SYNTH_ADSL_V1 (RAW) and snapshot 0o444 + SHA-256
        adsl_v1 = _upload_csv_dataset(
            client,
            project_id=project_id,
            name="SYNTH_ADSL_V1",
            df=df_v1,
            version_name="v1.0",
        )
        v1_id = adsl_v1["id"]
        v1_db_file = test_db.query(DatasetFile).filter(DatasetFile.dataset_id == v1_id).one()
        v1_disk_path = Path(v1_db_file.file_path)
        assert stat.S_IMODE(v1_disk_path.stat().st_mode) == 0o444
        v1_sha_before = WorkspaceGuard.compute_sha256(v1_disk_path)

        # Attach #17 clinical codebook Chinese labels to SYNTH_ADSL_V1
        patch_vars = client.patch(
            f"/api/datasets/{v1_id}/variables?project_id={project_id}",
            json={
                "variables": [
                    {"column_name": "AGE", "label": "基线年龄"},
                    {"column_name": "ARM", "label": "随机治疗组"},
                ],
            },
        )
        assert patch_vars.status_code == 200, patch_vars.text

        # 2. Register FAS (hop 1) and SUBGROUP (hop 2) scripts and derive both
        fas_script = client.post(
            "/api/scripts",
            json={
                "project_id": project_id,
                "name": "synth_build_fas",
                "display_name": "Build SYNTH_FAS",
                "description": "Filter RANDFL == 'Y' and PPROTFL != 'Y'",
                "code": (
                    "import pandas as pd\n"
                    "def transform(df: pd.DataFrame) -> pd.DataFrame:\n"
                    "    return df[(df['RANDFL'] == 'Y') & (df['PPROTFL'] != 'Y')].copy()\n"
                ),
            },
        ).json()

        subgrp_script = client.post(
            "/api/scripts",
            json={
                "project_id": project_id,
                "name": "synth_build_subgroup",
                "display_name": "Build SYNTH_SUBGROUP",
                "description": "Filter ECOG <= 1 from SYNTH_FAS",
                "code": (
                    "import pandas as pd\n"
                    "def transform(df: pd.DataFrame) -> pd.DataFrame:\n"
                    "    return df[df['ECOG'] <= 1].copy()\n"
                ),
            },
        ).json()

        fas_v1 = client.post(
            f"/api/datasets/{v1_id}/derive?project_id={project_id}",
            json={
                "project_id": project_id,
                "script_id": fas_script["id"],
                "output_name": "SYNTH_FAS",
            },
        )
        assert fas_v1.status_code == 201, fas_v1.text
        fas_id = fas_v1.json()["id"]
        expected_fas_v1_rows = int(((df_v1["RANDFL"] == "Y") & (df_v1["PPROTFL"] != "Y")).sum())
        assert fas_v1.json()["row_count"] == expected_fas_v1_rows
        assert fas_v1.json()["is_stale"] is False

        subgrp_v1 = client.post(
            f"/api/datasets/{fas_id}/derive?project_id={project_id}",
            json={
                "project_id": project_id,
                "script_id": subgrp_script["id"],
                "output_name": "SYNTH_SUBGROUP",
            },
        )
        assert subgrp_v1.status_code == 201, subgrp_v1.text
        subgrp_id = subgrp_v1.json()["id"]
        expected_subgrp_v1_rows = int(
            ((df_v1["RANDFL"] == "Y") & (df_v1["PPROTFL"] != "Y") & (df_v1["ECOG"] <= 1)).sum()
        )
        assert subgrp_v1.json()["row_count"] == expected_subgrp_v1_rows
        assert subgrp_v1.json()["is_stale"] is False

        # 3. Upload SYNTH_ADSL_V2 and link as new version of SYNTH_ADSL_V1 via PUT /relationship
        adsl_v2_unlinked = _upload_csv_dataset(
            client,
            project_id=project_id,
            name="SYNTH_ADSL_V2",
            df=df_v2,
            version_name="v2.0",
        )
        v2_id = adsl_v2_unlinked["id"]
        v2_db_file = test_db.query(DatasetFile).filter(DatasetFile.dataset_id == v2_id).one()
        v2_disk_path = Path(v2_db_file.file_path)
        assert stat.S_IMODE(v2_disk_path.stat().st_mode) == 0o444
        v2_sha_before = WorkspaceGuard.compute_sha256(v2_disk_path)

        rel_resp = client.put(
            f"/api/datasets/{v2_id}/relationship?project_id={project_id}",
            json={
                "project_id": project_id,
                "relationship_type": "version",
                "parent_dataset_id": v1_id,
                "version_name": "v2.0",
            },
        )
        assert rel_resp.status_code == 200, rel_resp.text

        # 4. Verify exact Rich Diff counts, schema diff, #17 labels, and cell-level old->new values
        diff_resp = client.get(f"/api/datasets/{v2_id}/diff?project_id={project_id}")
        assert diff_resp.status_code == 200, diff_resp.text
        diff = diff_resp.json()

        assert diff["key_column"] == "SUBJID"
        assert diff["old_dataset_id"] == v1_id
        assert diff["new_dataset_id"] == v2_id
        assert diff["old_row_count"] == 80
        assert diff["new_row_count"] == 125
        assert diff["added_subjects"] == 50
        assert diff["removed_subjects"] == 5
        assert diff["modified_subjects"] == 12
        assert diff["unchanged_subjects"] == 63
        assert diff["added_columns"] == ["BIOMARKER"]
        assert diff["removed_columns"] == []
        assert diff["total_cell_changes"] == 12
        assert diff["returned_cell_changes"] == 12
        assert diff["truncated"] is False
        assert diff["column_labels"]["AGE"] == "基线年龄"
        assert diff["column_labels"]["ARM"] == "随机治疗组"
        assert diff["per_column_change_counts"] == {"AGE": 8, "ARM": 4}

        actual_cell_map = {
            f"{c['subject_id']}::{c['column']}": (c["old_value"], c["new_value"])
            for c in diff["cell_changes"]
        }
        assert actual_cell_map == expected_changes
        age_cell = next(c for c in diff["cell_changes"] if c["column"] == "AGE")
        assert age_cell["column_label"] == "基线年龄"

        # 5. Verify Multi-Hop DAG BFS Stale Propagation across hop 1 AND hop 2
        fas_stale = client.get(f"/api/datasets/{fas_id}?project_id={project_id}").json()
        subgrp_stale = client.get(f"/api/datasets/{subgrp_id}?project_id={project_id}").json()
        assert fas_stale["is_stale"] is True
        assert "SYNTH_ADSL_V2" in fas_stale["stale_reason"]
        assert "hop 1" in fas_stale["stale_reason"]

        assert subgrp_stale["is_stale"] is True
        assert "SYNTH_ADSL_V2" in subgrp_stale["stale_reason"]
        assert "hop 2" in subgrp_stale["stale_reason"]

        # RAW datasets are never marked stale
        assert client.get(f"/api/datasets/{v1_id}?project_id={project_id}").json()["is_stale"] is False
        assert client.get(f"/api/datasets/{v2_id}?project_id={project_id}").json()["is_stale"] is False

        # Lineage graph nodes expose is_stale and stale_reason
        lin_graph = client.get(f"/api/datasets/{subgrp_id}/lineage?project_id={project_id}").json()
        node_by_id = {n["id"]: n for n in lin_graph["nodes"]}
        assert node_by_id[fas_id]["is_stale"] is True
        assert node_by_id[fas_id]["stale_reason"] == fas_stale["stale_reason"]
        assert node_by_id[subgrp_id]["is_stale"] is True
        assert node_by_id[subgrp_id]["stale_reason"] == subgrp_stale["stale_reason"]

        # 6. Attempting single-node Re-derive on hop-2 SUBGROUP while hop-1 FAS is stale -> 422 UPSTREAM_DATASET_STALE
        out_of_order = client.post(f"/api/datasets/{subgrp_id}/re-derive?project_id={project_id}")
        assert out_of_order.status_code == 422
        assert out_of_order.json()["code"] == "UPSTREAM_DATASET_STALE"
        assert out_of_order.json()["upstream_dataset_id"] == fas_id

        # 7. Run One-Click Re-derive on SYNTH_FAS (hop 1) -> binds to V2, clears is_stale, keeps SUBGROUP stale
        rederive_fas = client.post(f"/api/datasets/{fas_id}/re-derive?project_id={project_id}")
        assert rederive_fas.status_code == 200, rederive_fas.text
        fas_refreshed = rederive_fas.json()
        expected_fas_v2_rows = int(((df_v2["RANDFL"] == "Y") & (df_v2["PPROTFL"] != "Y")).sum())
        assert fas_refreshed["is_stale"] is False
        assert fas_refreshed["stale_reason"] is None
        assert fas_refreshed["source_dataset_id"] == v2_id
        assert fas_refreshed["row_count"] == expected_fas_v2_rows
        assert fas_refreshed["column_count"] == len(df_v2.columns)

        # Ensure no ghost DERIVED_FROM edge from V1 lingers on SYNTH_FAS
        fas_edges = (
            test_db.query(DatasetLineage)
            .filter(
                DatasetLineage.child_id == fas_id,
                DatasetLineage.relationship == "DERIVED_FROM",
            )
            .all()
        )
        assert [e.parent_id for e in fas_edges] == [v2_id]

        # SUBGROUP (hop 2) must still be stale until recomputed against refreshed SYNTH_FAS
        subgrp_still_stale = client.get(
            f"/api/datasets/{subgrp_id}?project_id={project_id}"
        ).json()
        assert subgrp_still_stale["is_stale"] is True
        assert "SYNTH_FAS" in subgrp_still_stale["stale_reason"]

        # 8. Run One-Click Re-derive on SYNTH_SUBGROUP (hop 2) -> clears is_stale
        rederive_subgrp = client.post(
            f"/api/datasets/{subgrp_id}/re-derive?project_id={project_id}"
        )
        assert rederive_subgrp.status_code == 200, rederive_subgrp.text
        subgrp_refreshed = rederive_subgrp.json()
        expected_subgrp_v2_rows = int(
            ((df_v2["RANDFL"] == "Y") & (df_v2["PPROTFL"] != "Y") & (df_v2["ECOG"] <= 1)).sum()
        )
        assert subgrp_refreshed["is_stale"] is False
        assert subgrp_refreshed["stale_reason"] is None
        assert subgrp_refreshed["row_count"] == expected_subgrp_v2_rows
        assert subgrp_refreshed["column_count"] == len(df_v2.columns)

        # 9. Verify RAW 0o444 permissions and SHA-256 digests are 100% unchanged
        assert stat.S_IMODE(v1_disk_path.stat().st_mode) == 0o444
        assert stat.S_IMODE(v2_disk_path.stat().st_mode) == 0o444
        assert WorkspaceGuard.compute_sha256(v1_disk_path) == v1_sha_before
        assert WorkspaceGuard.compute_sha256(v2_disk_path) == v2_sha_before

    def test_multiparent_lineage_bfs_stale_and_cascade_rederive_and_codebook_pk(
        self,
        client: TestClient,
        test_db,
    ):
        """
        Verifies:
        1. PR #27 multi-parent `DatasetLineage` (`DERIVED_FROM`) propagates `is_stale=True` across
           multiple hops even when the updated version belongs to the secondary parent (`LAB`).
        2. `cascade_upstream=True` topologically re-derives stale upstream `DERIVED` ancestors.
        3. `#17` `DatasetVariable(clinical_role='primary_key')` resolves custom single-column PKs
           on tables without `SUBJID`.
        """
        project_id = _create_project(client, "SYN-F05-MULTIPARENT-AND-PK")

        # Part A: Custom #17 primary_key without SUBJID
        df_reg_v1 = pd.DataFrame(
            {
                "SYN_REG_KEY": ["SYN-REG-01", "SYN-REG-02", "SYN-REG-03"],
                "SCORE": [10, 20, 30],
            }
        )
        df_reg_v2 = pd.DataFrame(
            {
                "SYN_REG_KEY": ["SYN-REG-01", "SYN-REG-02", "SYN-REG-04"],
                "SCORE": [10, 25, 40],
            }
        )
        reg_v1 = _upload_csv_dataset(
            client,
            project_id=project_id,
            name="SYNTH_REG_V1",
            df=df_reg_v1,
        )
        # Declare SYN_REG_KEY as primary_key via #17 Codebook on V1
        pk_patch = client.patch(
            f"/api/datasets/{reg_v1['id']}/variables?project_id={project_id}",
            json={
                "variables": [{"column_name": "SYN_REG_KEY", "clinical_role": "primary_key"}],
            },
        )
        assert pk_patch.status_code == 200

        reg_v2 = _upload_csv_dataset(
            client,
            project_id=project_id,
            name="SYNTH_REG_V2",
            df=df_reg_v2,
            parent_dataset_id=reg_v1["id"],
        )
        reg_diff = client.get(f"/api/datasets/{reg_v2['id']}/diff?project_id={project_id}")
        assert reg_diff.status_code == 200, reg_diff.text
        assert reg_diff.json()["key_column"] == "SYN_REG_KEY"
        assert reg_diff.json()["added_subjects"] == 1
        assert reg_diff.json()["removed_subjects"] == 1
        assert reg_diff.json()["modified_subjects"] == 1

        # Part B: Multi-parent lineage BFS propagation + cascade_upstream re-derive
        dm_v1 = _upload_csv_dataset(
            client,
            project_id=project_id,
            name="SYNTH_DM_V1",
            df=pd.DataFrame({"SUBJID": ["SYN-01", "SYN-02"], "AGE": [60, 70]}),
        )
        lab_v1 = _upload_csv_dataset(
            client,
            project_id=project_id,
            name="SYNTH_LAB_V1",
            df=pd.DataFrame({"SUBJID": ["SYN-01", "SYN-02"], "ALT": [22.0, 35.0]}),
        )

        script_id = client.post(
            "/api/scripts",
            json={
                "project_id": project_id,
                "name": "synth_age_filter",
                "display_name": "Filter AGE >= 60",
                "description": "Filter AGE >= 60",
                "code": (
                    "import pandas as pd\n"
                    "def transform(df: pd.DataFrame) -> pd.DataFrame:\n"
                    "    return df[df['AGE'] >= 60].copy()\n"
                ),
            },
        ).json()["id"]

        hop1_single = client.post(
            f"/api/datasets/{dm_v1['id']}/derive?project_id={project_id}",
            json={
                "project_id": project_id,
                "script_id": script_id,
                "output_name": "SYNTH_HOP1",
            },
        ).json()
        hop2_single = client.post(
            f"/api/datasets/{hop1_single['id']}/derive?project_id={project_id}",
            json={
                "project_id": project_id,
                "script_id": script_id,
                "output_name": "SYNTH_HOP2",
            },
        ).json()

        # Also create a dual-parent derived node + child linked to both DM_V1 and LAB_V1
        dual_parent = client.post(
            f"/api/datasets/{dm_v1['id']}/derive?project_id={project_id}",
            json={
                "project_id": project_id,
                "script_id": script_id,
                "output_name": "SYNTH_SAFETY_JOIN",
            },
        ).json()
        test_db.add(
            DatasetLineage(
                parent_id=lab_v1["id"],
                child_id=dual_parent["id"],
                relationship="DERIVED_FROM",
                script_id=script_id,
            )
        )
        test_db.commit()
        dual_child = client.post(
            f"/api/datasets/{dual_parent['id']}/derive?project_id={project_id}",
            json={
                "project_id": project_id,
                "script_id": script_id,
                "output_name": "SYNTH_SAFETY_SUB",
            },
        ).json()

        # Upload SYNTH_LAB_V2 as new version of secondary parent SYNTH_LAB_V1 -> both dual_parent and dual_child become stale!
        _upload_csv_dataset(
            client,
            project_id=project_id,
            name="SYNTH_LAB_V2",
            df=pd.DataFrame({"SUBJID": ["SYN-01", "SYN-02", "SYN-03"], "ALT": [22.0, 38.0, 41.0]}),
            parent_dataset_id=lab_v1["id"],
        )
        assert (
            client.get(f"/api/datasets/{dual_parent['id']}?project_id={project_id}").json()[
                "is_stale"
            ]
            is True
        )
        assert (
            client.get(f"/api/datasets/{dual_child['id']}?project_id={project_id}").json()[
                "is_stale"
            ]
            is True
        )

        # Multi-input re-derive rejects cleanly with 422 MULTI_INPUT_REDERIVE_UNSUPPORTED (no silent column loss)
        multi_rederive = client.post(
            f"/api/datasets/{dual_parent['id']}/re-derive?project_id={project_id}"
        )
        assert multi_rederive.status_code == 422
        assert multi_rederive.json()["code"] == "MULTI_INPUT_REDERIVE_UNSUPPORTED"

        # Upload SYNTH_DM_V2 and test cascade_upstream=True directly on hop2_single
        _upload_csv_dataset(
            client,
            project_id=project_id,
            name="SYNTH_DM_V2",
            df=pd.DataFrame({"SUBJID": ["SYN-01", "SYN-02", "SYN-03"], "AGE": [60, 70, 68]}),
            parent_dataset_id=dm_v1["id"],
        )
        assert (
            client.get(f"/api/datasets/{hop1_single['id']}?project_id={project_id}").json()[
                "is_stale"
            ]
            is True
        )
        assert (
            client.get(f"/api/datasets/{hop2_single['id']}?project_id={project_id}").json()[
                "is_stale"
            ]
            is True
        )

        cascade_resp = client.post(
            f"/api/datasets/{hop2_single['id']}/re-derive?project_id={project_id}",
            json={"project_id": project_id, "cascade_upstream": True},
        )
        assert cascade_resp.status_code == 200, cascade_resp.text
        assert cascade_resp.json()["is_stale"] is False
        assert cascade_resp.json()["row_count"] == 3
        assert (
            client.get(f"/api/datasets/{hop1_single['id']}?project_id={project_id}").json()[
                "is_stale"
            ]
            is False
        )


class TestF05PerformanceAndNanEquivalence:
    """5,000 × 30 synthetic lock-version benchmark (< 1.0s) and strict NaN-equivalence suite."""

    def test_5000x30_benchmark_under_1s_and_strict_nan_equivalence(
        self,
        client: TestClient,
    ):
        rng = np.random.default_rng(20261214)
        n_rows = 5000
        subjids = [f"SYN-SUBJ-{i:05d}" for i in range(1, n_rows + 1)]

        cols_v1: Dict[str, Any] = {"SUBJID": subjids}
        # 14 continuous float columns with ~25% NaNs
        for c_idx in range(1, 15):
            arr = np.round(rng.normal(50.0, 12.0, size=n_rows), 3)
            nan_mask = rng.random(size=n_rows) < 0.25
            arr[nan_mask] = np.nan
            cols_v1[f"SYN_NUM_{c_idx:02d}"] = arr

        # 5 integer columns (will test int64 -> float64 promotion when V2 introduces 1 NaN!)
        for c_idx in range(1, 6):
            cols_v1[f"SYN_INT_{c_idx:02d}"] = rng.integers(10, 100, size=n_rows)

        # 10 categorical/string columns with ~20% None/NaN
        for c_idx in range(1, 11):
            choices = rng.choice(["GRADE_0", "GRADE_1", "GRADE_2", "GRADE_3"], size=n_rows).astype(
                object
            )
            na_mask = rng.random(size=n_rows) < 0.20
            choices[na_mask] = None
            cols_v1[f"SYN_CAT_{c_idx:02d}"] = choices

        df_v1 = pd.DataFrame(cols_v1)
        assert df_v1.shape == (5000, 30)

        df_v2 = df_v1.copy(deep=True)

        # Guarantee explicit dual-NaN cells remain NaN in both V1 and V2
        df_v1.loc[0:99, "SYN_NUM_01"] = np.nan
        df_v2.loc[0:99, "SYN_NUM_01"] = np.nan
        df_v1.loc[0:99, "SYN_CAT_01"] = None
        df_v2.loc[0:99, "SYN_CAT_01"] = np.nan

        # Inject exact known changes on disjoint rows so we know exact modified subject & cell counts:
        # 1) Row 200: NaN -> finite float (detected!)
        df_v1.loc[200, "SYN_NUM_02"] = np.nan
        df_v2.loc[200, "SYN_NUM_02"] = 88.125

        # 2) Row 201: finite float -> NaN (detected!)
        df_v1.loc[201, "SYN_NUM_03"] = 42.5
        df_v2.loc[201, "SYN_NUM_03"] = np.nan

        # 3) Row 202: int64 column in V1 gets 1 NaN in V2 (promoting whole column in V2 to float64!)
        #    The other 4,999 rows (e.g. 15 vs 15.0) MUST produce 0 false positives!
        df_v1.loc[202, "SYN_INT_01"] = 55
        df_v2["SYN_INT_01"] = df_v2["SYN_INT_01"].astype(float)
        df_v2.loc[202, "SYN_INT_01"] = np.nan

        # 4) Row 203: string None -> string value
        df_v1.loc[203, "SYN_CAT_02"] = None
        df_v2.loc[203, "SYN_CAT_02"] = "GRADE_3"

        # 5) Row 204: string value -> None
        df_v1.loc[204, "SYN_CAT_03"] = "GRADE_1"
        df_v2.loc[204, "SYN_CAT_03"] = None

        # 6) Row 205: int column in V1 gets a string "PENDING" in V2 (promoting V2 column to object!)
        df_v1.loc[205, "SYN_INT_02"] = 77
        df_v2["SYN_INT_02"] = df_v2["SYN_INT_02"].astype(str)
        df_v2.loc[205, "SYN_INT_02"] = "PENDING"

        # Direct in-memory DiffCalculator benchmark
        calc = DiffCalculator(patient_id_column="SUBJID")
        t0 = time.perf_counter()
        mem_diff = calc.calculate_dataframe_diff(df_v1, df_v2, limit=50)
        mem_elapsed_s = time.perf_counter() - t0

        assert mem_elapsed_s < 1.0, f"DataFrame diff took {mem_elapsed_s:.3f}s (>= 1.0s SLA)"
        assert mem_diff["total_cell_changes"] == 6
        assert mem_diff["modified_subjects"] == 6
        assert mem_diff["unchanged_subjects"] == 5000 - 6

        # Full HTTP endpoint benchmark (including CSV disk read + WorkspaceGuard RAW SHA checks)
        project_id = _create_project(client, "SYN-F05-PERF-5000X30")
        ds_v1 = _upload_csv_dataset(
            client,
            project_id=project_id,
            name="SYNTH_LOCK_5000_V1",
            df=df_v1,
        )
        ds_v2 = _upload_csv_dataset(
            client,
            project_id=project_id,
            name="SYNTH_LOCK_5000_V2",
            df=df_v2,
            parent_dataset_id=ds_v1["id"],
        )

        http_t0 = time.perf_counter()
        resp = client.get(
            f"/api/datasets/{ds_v2['id']}/diff?project_id={project_id}&limit=4"
        )
        http_elapsed_s = time.perf_counter() - http_t0
        assert resp.status_code == 200, resp.text
        payload = resp.json()

        print(
            f"\n[F05-BENCHMARK] 5000x30 DataFrame diff={mem_elapsed_s * 1000:.2f}ms | "
            f"Full HTTP /diff={http_elapsed_s * 1000:.2f}ms (server elapsed_ms={payload['elapsed_ms']}ms)"
        )

        assert http_elapsed_s < 1.0, f"HTTP 5000x30 diff took {http_elapsed_s:.3f}s (>= 1.0s SLA)"
        assert payload["elapsed_ms"] < 1000.0
        assert payload["total_cell_changes"] == 6
        assert payload["returned_cell_changes"] == 4
        assert payload["truncated"] is True
        assert payload["modified_subjects"] == 6
        assert payload["unchanged_subjects"] == 4994

        # Fetch page 2 (offset=4, limit=4) -> remaining 2 changes, truncated=False
        page2 = client.get(
            f"/api/datasets/{ds_v2['id']}/diff?project_id={project_id}&limit=4&offset=4"
        ).json()
        assert page2["returned_cell_changes"] == 2
        assert page2["truncated"] is False


class TestF05NegativeDefensiveContracts:
    """Negative and defensive 400/404/422 validation contracts for PIS-F05 v1."""

    def test_duplicate_subjid_longitudinal_table_422_and_q2_zero_freetext_leak(
        self,
        client: TestClient,
    ):
        project_id = _create_project(client, "SYN-F05-NEG-DUP")
        canary_note = "SYN_CANARY_LONGITUDINAL_FREE_TEXT_998877"
        canary_subjid = "SYN-CANARY-DUP-SUBJ-0001"

        df_long_v1 = pd.DataFrame(
            {
                "SUBJID": [canary_subjid, canary_subjid, "SYN-SUBJ-0002"],
                "VISIT": ["WEEK_0", "WEEK_4", "WEEK_0"],
                "CLIN_NOTE": [canary_note, "SYN_FOLLOWUP_NOTE", "SYN_BASELINE_NOTE"],
            }
        )
        df_long_v2 = pd.DataFrame(
            {
                "SUBJID": [canary_subjid, canary_subjid, "SYN-SUBJ-0002", "SYN-SUBJ-0002"],
                "VISIT": ["WEEK_0", "WEEK_4", "WEEK_0", "WEEK_4"],
                "CLIN_NOTE": [canary_note, "SYN_FOLLOWUP_EDITED", "SYN_BASELINE_NOTE", canary_note],
            }
        )

        v1 = _upload_csv_dataset(
            client, project_id=project_id, name="SYNTH_LONG_V1", df=df_long_v1
        )
        v2 = _upload_csv_dataset(
            client,
            project_id=project_id,
            name="SYNTH_LONG_V2",
            df=df_long_v2,
            parent_dataset_id=v1["id"],
        )

        resp = client.get(f"/api/datasets/{v2['id']}/diff?project_id={project_id}")
        assert resp.status_code == 422
        body = resp.json()
        assert body["code"] == "DUPLICATE_PRIMARY_KEY_VALUES"
        assert body["duplicate_key_count"] == 2
        assert body["old_duplicate_key_count"] == 1
        assert body["new_duplicate_key_count"] == 2
        assert body["old_row_count"] == 3
        assert body["new_row_count"] == 4
        assert "VISIT" in body["candidate_extra_columns"]

        # Q2 No-Leak Discipline: neither free-text cell values nor raw subject IDs are dumped
        raw_error_text = resp.text
        assert canary_note not in raw_error_text
        assert canary_subjid not in raw_error_text

    def test_missing_pk_null_pk_and_composite_pk_rejected_422(
        self,
        client: TestClient,
    ):
        project_id = _create_project(client, "SYN-F05-NEG-PK")

        # 1. Missing PK column (table has PAT_CODE instead of SUBJID)
        v1_no_subjid = _upload_csv_dataset(
            client,
            project_id=project_id,
            name="SYNTH_NO_SUBJID_V1",
            df=pd.DataFrame({"PAT_CODE": ["SYN-1", "SYN-2"], "AGE": [50, 60]}),
        )
        v2_no_subjid = _upload_csv_dataset(
            client,
            project_id=project_id,
            name="SYNTH_NO_SUBJID_V2",
            df=pd.DataFrame({"PAT_CODE": ["SYN-1", "SYN-2"], "AGE": [50, 61]}),
            parent_dataset_id=v1_no_subjid["id"],
        )

        missing_resp = client.get(
            f"/api/datasets/{v2_no_subjid['id']}/diff?project_id={project_id}"
        )
        assert missing_resp.status_code == 422
        assert missing_resp.json()["code"] == "MISSING_PRIMARY_KEY_COLUMN"
        assert "PAT_CODE" in missing_resp.json()["available_shared_columns"]

        # Supplying explicit single key_column=PAT_CODE succeeds cleanly!
        explicit_ok = client.get(
            f"/api/datasets/{v2_no_subjid['id']}/diff?project_id={project_id}&key_column=PAT_CODE"
        )
        assert explicit_ok.status_code == 200
        assert explicit_ok.json()["modified_subjects"] == 1

        # 2. Null / blank PK values
        v1_null_pk = _upload_csv_dataset(
            client,
            project_id=project_id,
            name="SYNTH_NULL_PK_V1",
            df=pd.DataFrame({"SUBJID": ["SYN-01", None], "AGE": [45, 52]}),
        )
        v2_null_pk = _upload_csv_dataset(
            client,
            project_id=project_id,
            name="SYNTH_NULL_PK_V2",
            df=pd.DataFrame({"SUBJID": ["SYN-01", "   "], "AGE": [45, 53]}),
            parent_dataset_id=v1_null_pk["id"],
        )
        null_resp = client.get(f"/api/datasets/{v2_null_pk['id']}/diff?project_id={project_id}")
        assert null_resp.status_code == 422
        assert null_resp.json()["code"] == "NULL_OR_BLANK_PRIMARY_KEY"
        assert null_resp.json()["old_null_or_blank_count"] == 1
        assert null_resp.json()["new_null_or_blank_count"] == 1

        # 3. Composite PK requests (comma, plus, repeated query param, and POST JSON array)
        for bad_url in (
            f"/api/datasets/{v2_no_subjid['id']}/diff?project_id={project_id}&key_column=SUBJID,AESEQ",
            f"/api/datasets/{v2_no_subjid['id']}/diff?project_id={project_id}&key_column=SUBJID%2BAESEQ",
            f"/api/datasets/{v2_no_subjid['id']}/diff?project_id={project_id}&key_column=SUBJID&key_column=AESEQ",
        ):
            comp_resp = client.get(bad_url)
            assert comp_resp.status_code == 422, bad_url
            assert comp_resp.json()["code"] == "COMPOSITE_PRIMARY_KEY_UNSUPPORTED"

        post_comp = client.post(
            f"/api/datasets/{v2_no_subjid['id']}/diff",
            json={
                "project_id": project_id,
                "key_column": ["SUBJID", "AESEQ"],
            },
        )
        assert post_comp.status_code == 422
        assert post_comp.json()["code"] == "COMPOSITE_PRIMARY_KEY_UNSUPPORTED"

    def test_cross_project_cycles_and_scriptless_rederive_rejected(
        self,
        client: TestClient,
    ):
        proj_a = _create_project(client, "SYN-F05-PROJ-A")
        proj_b = _create_project(client, "SYN-F05-PROJ-B")

        ds_a1 = _upload_csv_dataset(
            client,
            project_id=proj_a,
            name="SYNTH_A_V1",
            df=pd.DataFrame({"SUBJID": ["SYN-A1"], "AGE": [50]}),
        )
        ds_a2 = _upload_csv_dataset(
            client,
            project_id=proj_a,
            name="SYNTH_A_V2",
            df=pd.DataFrame({"SUBJID": ["SYN-A1"], "AGE": [51]}),
            parent_dataset_id=ds_a1["id"],
        )
        ds_b1 = _upload_csv_dataset(
            client,
            project_id=proj_b,
            name="SYNTH_B_V1",
            df=pd.DataFrame({"SUBJID": ["SYN-B1"], "AGE": [60]}),
        )

        # 1. Missing project_id -> 422 PROJECT_SCOPE_REQUIRED
        assert client.get(f"/api/datasets/{ds_a2['id']}/diff").status_code == 422
        assert client.post(f"/api/datasets/{ds_a2['id']}/re-derive").status_code == 422

        # 2. Cross-project diff -> 404 (wrong project scope) & 422 (cross-project base_dataset_id)
        assert (
            client.get(f"/api/datasets/{ds_a2['id']}/diff?project_id={proj_b}").status_code == 404
        )
        cross_base = client.get(
            f"/api/datasets/{ds_a2['id']}/diff?project_id={proj_a}&base_dataset_id={ds_b1['id']}"
        )
        assert cross_base.status_code == 422
        assert cross_base.json()["code"] == "CROSS_PROJECT_DIFF_FORBIDDEN"

        # 3. Cross-project version link -> 422
        cross_link = client.put(
            f"/api/datasets/{ds_b1['id']}/relationship?project_id={proj_b}",
            json={
                "project_id": proj_b,
                "relationship_type": "version",
                "parent_dataset_id": ds_a1["id"],
            },
        )
        assert cross_link.status_code == 422

        # 4. Self-version link & 2-hop version cycle -> 422 VERSION_CYCLE_DETECTED
        self_link = client.put(
            f"/api/datasets/{ds_a1['id']}/relationship?project_id={proj_a}",
            json={
                "project_id": proj_a,
                "relationship_type": "version",
                "parent_dataset_id": ds_a1["id"],
            },
        )
        assert self_link.status_code == 422
        assert self_link.json()["code"] == "VERSION_CYCLE_DETECTED"

        cycle_link = client.put(
            f"/api/datasets/{ds_a1['id']}/relationship?project_id={proj_a}",
            json={
                "project_id": proj_a,
                "relationship_type": "version",
                "parent_dataset_id": ds_a2["id"],
            },
        )
        assert cycle_link.status_code == 422
        assert cycle_link.json()["code"] == "VERSION_CYCLE_DETECTED"

        # 5. Manual derived dataset without script -> 422 REDERIVE_SCRIPT_REQUIRED
        manual_derived = _upload_csv_dataset(
            client,
            project_id=proj_a,
            name="SYNTH_MANUAL_DERIVED",
            df=pd.DataFrame({"SUBJID": ["SYN-A1"], "AGE": [50]}),
        )
        set_manual = client.put(
            f"/api/datasets/{manual_derived['id']}/relationship?project_id={proj_a}",
            json={
                "project_id": proj_a,
                "relationship_type": "derived",
                "source_dataset_id": ds_a1["id"],
                "is_manual": True,
            },
        )
        assert set_manual.status_code == 200

        no_script_rederive = client.post(
            f"/api/datasets/{manual_derived['id']}/re-derive?project_id={proj_a}"
        )
        assert no_script_rederive.status_code == 422
        assert no_script_rederive.json()["code"] == "REDERIVE_SCRIPT_REQUIRED"

        # 6. RAW dataset re-derive -> 422 REDERIVE_NON_DERIVED_DATASET
        raw_rederive = client.post(
            f"/api/datasets/{ds_a1['id']}/re-derive?project_id={proj_a}"
        )
        assert raw_rederive.status_code == 422
        assert raw_rederive.json()["code"] == "REDERIVE_NON_DERIVED_DATASET"

        # 7. Cross-project re-derive -> 422 CROSS_PROJECT_REDERIVE_FORBIDDEN
        cross_rederive = client.post(
            f"/api/datasets/{manual_derived['id']}/re-derive?project_id={proj_b}"
        )
        assert cross_rederive.status_code == 422

        # 8. Failed script execution during re-derive (V3 dropped AGE column) preserves existing derived files & is_stale=True
        age_script = client.post(
            "/api/scripts",
            json={
                "project_id": proj_a,
                "name": "synth_need_age",
                "display_name": "Need AGE",
                "description": "Filter AGE >= 50",
                "code": (
                    "import pandas as pd\n"
                    "def transform(df: pd.DataFrame) -> pd.DataFrame:\n"
                    "    return df[df['AGE'] >= 50].copy()\n"
                ),
            },
        ).json()
        derived_from_a2 = client.post(
            f"/api/datasets/{ds_a2['id']}/derive?project_id={proj_a}",
            json={
                "project_id": proj_a,
                "script_id": age_script["id"],
                "output_name": "SYNTH_A_DERIVED",
            },
        ).json()
        _upload_csv_dataset(
            client,
            project_id=proj_a,
            name="SYNTH_A_V3_NO_AGE",
            df=pd.DataFrame({"SUBJID": ["SYN-A1"], "SCORE_ONLY": [99]}),
            parent_dataset_id=ds_a2["id"],
        )
        failed_rederive = client.post(
            f"/api/datasets/{derived_from_a2['id']}/re-derive?project_id={proj_a}"
        )
        assert failed_rederive.status_code == 422
        assert failed_rederive.json()["code"] == "REDERIVE_EXECUTION_FAILED"
        still_intact = client.get(
            f"/api/datasets/{derived_from_a2['id']}?project_id={proj_a}"
        ).json()
        assert still_intact["is_stale"] is True
        assert still_intact["row_count"] == 1


class TestF05CodexRound1Regressions:
    """
    Targeted 100% `SYN-*` regression tests for all 7 Codex Round 1 Independent Review findings
    (`P1-1`, `P1-2`, `P1-3`, `P2-1`, `P2-2`, `P2-3`, `P2-4`).
    """

    def test_p1_1_lexical_pk_preservation_across_csv_and_excel(
        self,
        client: TestClient,
    ):
        """
        P1-1: Leading zeros (`"001"` vs `"1"`, `"00101"`) and non-blank padded strings
        (`" SYN-PAD "` vs `"SYN-PAD"`) must be preserved losslessly on both CSV and Excel,
        while whitespace-only/empty PK cells still fail closed with `422 NULL_OR_BLANK_PRIMARY_KEY`.
        """
        project_id = _create_project(client, "SYN-F05-R1-LEXICAL-PK")

        # 1. Raw CSV upload with leading-zero & whitespace-padded subject IDs
        ds_csv_v1 = client.post(
            "/api/datasets",
            json={"name": "SYNTH_LEX_CSV_V1", "project_id": project_id},
        ).json()
        raw_csv_v1 = b'SUBJID,AGE\n001,50\n00101,60\n" SYN-PAD ",70\n'
        up1 = client.post(
            f"/api/datasets/{ds_csv_v1['id']}/files?project_id={project_id}",
            files={"files": ("SYNTH_LEX_CSV_V1.csv", io.BytesIO(raw_csv_v1), "text/csv")},
        )
        assert up1.status_code == 200, up1.text

        ds_csv_v2 = client.post(
            "/api/datasets",
            json={
                "name": "SYNTH_LEX_CSV_V2",
                "project_id": project_id,
                "parent_dataset_id": ds_csv_v1["id"],
            },
        ).json()
        raw_csv_v2 = b"SUBJID,AGE\n1,50\n00101,61\nSYN-PAD,70\n"
        up2 = client.post(
            f"/api/datasets/{ds_csv_v2['id']}/files?project_id={project_id}",
            files={"files": ("SYNTH_LEX_CSV_V2.csv", io.BytesIO(raw_csv_v2), "text/csv")},
        )
        assert up2.status_code == 200, up2.text

        csv_diff_resp = client.get(
            f"/api/datasets/{ds_csv_v2['id']}/diff?project_id={project_id}"
        )
        assert csv_diff_resp.status_code == 200, csv_diff_resp.text
        csv_diff = csv_diff_resp.json()
        assert csv_diff["added_subjects"] == 2
        assert csv_diff["removed_subjects"] == 2
        assert csv_diff["modified_subjects"] == 1
        assert csv_diff["unchanged_subjects"] == 0
        assert set(csv_diff["added_subject_ids"]) == {"1", "SYN-PAD"}
        assert set(csv_diff["removed_subject_ids"]) == {"001", " SYN-PAD "}
        assert csv_diff["modified_subject_ids"] == ["00101"]
        assert csv_diff["cell_changes"][0]["subject_id"] == "00101"
        assert csv_diff["cell_changes"][0]["old_value"] == 60
        assert csv_diff["cell_changes"][0]["new_value"] == 61

        # 2. Excel (.xlsx) upload with "001" vs "1"
        buf_xlsx_v1 = io.BytesIO()
        pd.DataFrame({"SUBJID": ["001"], "AGE": [52]}).to_excel(buf_xlsx_v1, index=False)
        buf_xlsx_v1.seek(0)
        ds_xlsx_v1 = client.post(
            "/api/datasets",
            json={"name": "SYNTH_LEX_XLSX_V1", "project_id": project_id},
        ).json()
        assert (
            client.post(
                f"/api/datasets/{ds_xlsx_v1['id']}/files?project_id={project_id}",
                files={
                    "files": (
                        "SYNTH_LEX_XLSX_V1.xlsx",
                        buf_xlsx_v1,
                        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    )
                },
            ).status_code
            == 200
        )

        buf_xlsx_v2 = io.BytesIO()
        pd.DataFrame({"SUBJID": ["1"], "AGE": [52]}).to_excel(buf_xlsx_v2, index=False)
        buf_xlsx_v2.seek(0)
        ds_xlsx_v2 = client.post(
            "/api/datasets",
            json={
                "name": "SYNTH_LEX_XLSX_V2",
                "project_id": project_id,
                "parent_dataset_id": ds_xlsx_v1["id"],
            },
        ).json()
        assert (
            client.post(
                f"/api/datasets/{ds_xlsx_v2['id']}/files?project_id={project_id}",
                files={
                    "files": (
                        "SYNTH_LEX_XLSX_V2.xlsx",
                        buf_xlsx_v2,
                        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    )
                },
            ).status_code
            == 200
        )

        xlsx_diff_resp = client.get(
            f"/api/datasets/{ds_xlsx_v2['id']}/diff?project_id={project_id}"
        )
        assert xlsx_diff_resp.status_code == 200, xlsx_diff_resp.text
        xlsx_diff = xlsx_diff_resp.json()
        assert xlsx_diff["added_subjects"] == 1
        assert xlsx_diff["removed_subjects"] == 1
        assert xlsx_diff["unchanged_subjects"] == 0
        assert xlsx_diff["added_subject_ids"] == ["1"]
        assert xlsx_diff["removed_subject_ids"] == ["001"]

        # 3. Whitespace-only PK cell in raw CSV still rejected with 422 NULL_OR_BLANK_PRIMARY_KEY
        ds_blank = client.post(
            "/api/datasets",
            json={
                "name": "SYNTH_LEX_BLANK_PK",
                "project_id": project_id,
                "parent_dataset_id": ds_csv_v1["id"],
            },
        ).json()
        client.post(
            f"/api/datasets/{ds_blank['id']}/files?project_id={project_id}",
            files={
                "files": (
                    "SYNTH_LEX_BLANK_PK.csv",
                    io.BytesIO(b'SUBJID,AGE\n"   ",50\n'),
                    "text/csv",
                )
            },
        )
        blank_resp = client.get(f"/api/datasets/{ds_blank['id']}/diff?project_id={project_id}")
        assert blank_resp.status_code == 422
        assert blank_resp.json()["code"] == "NULL_OR_BLANK_PRIMARY_KEY"

    def test_p1_2_and_p1_3_rederive_atomic_commit_rollback_and_version_chain_guard(
        self,
        client: TestClient,
        test_db,
        monkeypatch: pytest.MonkeyPatch,
    ):
        """
        P1-2: Injecting a `db.commit()` failure during `re-derive` leaves the previous derived
        file bytes on disk and DB metadata (`is_stale=True`, old `file_path`) 100% intact with
        zero orphaned staged/revision files; succeeding commit swaps pointer and removes old files.
        P1-3: Explicit `source_dataset_id` pointing to an unrelated same-project table (`SYNTH_AE`)
        is rejected with `422 UNRELATED_REDERIVE_SOURCE_DATASET`.
        """
        project_id = _create_project(client, "SYN-F05-R1-ATOMIC-REDERIVE")

        adsl_v1 = _upload_csv_dataset(
            client,
            project_id=project_id,
            name="SYNTH_ADSL_V1",
            df=pd.DataFrame({"SUBJID": ["SYN-01", "SYN-02"], "AGE": [55, 65]}),
        )
        unrelated_ae = _upload_csv_dataset(
            client,
            project_id=project_id,
            name="SYNTH_AE",
            df=pd.DataFrame({"SUBJID": ["SYN-01"], "AGE": [99]}),
        )
        script_id = client.post(
            "/api/scripts",
            json={
                "project_id": project_id,
                "name": "synth_fas_age60",
                "display_name": "SYNTH FAS AGE >= 60",
                "description": "Filter AGE >= 60",
                "code": (
                    "import pandas as pd\n"
                    "def transform(df: pd.DataFrame) -> pd.DataFrame:\n"
                    "    return df[df['AGE'] >= 60].copy()\n"
                ),
            },
        ).json()["id"]

        fas = client.post(
            f"/api/datasets/{adsl_v1['id']}/derive?project_id={project_id}",
            json={
                "project_id": project_id,
                "script_id": script_id,
                "output_name": "SYNTH_FAS",
            },
        ).json()
        assert fas["row_count"] == 1

        adsl_v2 = _upload_csv_dataset(
            client,
            project_id=project_id,
            name="SYNTH_ADSL_V2",
            df=pd.DataFrame({"SUBJID": ["SYN-01", "SYN-02", "SYN-03"], "AGE": [62, 65, 71]}),
            parent_dataset_id=adsl_v1["id"],
        )

        # P1-3: Unrelated same-project SYNTH_AE must be rejected with 422 UNRELATED_REDERIVE_SOURCE_DATASET
        unrelated_resp = client.post(
            f"/api/datasets/{fas['id']}/re-derive?project_id={project_id}",
            json={"project_id": project_id, "source_dataset_id": unrelated_ae["id"]},
        )
        assert unrelated_resp.status_code == 422, unrelated_resp.text
        assert unrelated_resp.json()["code"] == "UNRELATED_REDERIVE_SOURCE_DATASET"

        # Snapshot original live derived file on disk & DB metadata before simulated commit crash
        fas_db_before = test_db.query(Dataset).filter(Dataset.id == fas["id"]).first()
        assert fas_db_before is not None and fas_db_before.is_stale is True
        orig_file_record = fas_db_before.files[0]
        orig_file_path = Path(orig_file_record.file_path)
        assert orig_file_path.is_file()
        orig_csv_bytes = orig_file_path.read_bytes()
        fas_dir = Path(fas_db_before.folder_path)
        files_before = sorted(p.name for p in fas_dir.iterdir())

        # P1-2: Inject db.commit() failure during re-derive
        real_commit = test_db.commit

        def _failing_commit():
            raise RuntimeError("Simulated DB commit failure during atomic re-derive")

        monkeypatch.setattr(test_db, "commit", _failing_commit)
        commit_fail_resp = client.post(
            f"/api/datasets/{fas['id']}/re-derive?project_id={project_id}",
            json={"project_id": project_id},
        )
        monkeypatch.setattr(test_db, "commit", real_commit)

        assert commit_fail_resp.status_code == 500
        assert commit_fail_resp.json()["code"] == "REDERIVE_COMMIT_FAILED"

        # Verify old live CSV bytes, directory contents (zero orphaned *_r*.csv/.parquet/.tmp), and DB state are 100% intact
        assert orig_file_path.is_file()
        assert orig_file_path.read_bytes() == orig_csv_bytes
        assert sorted(p.name for p in fas_dir.iterdir()) == files_before

        test_db.expire_all()
        fas_db_after_fail = test_db.query(Dataset).filter(Dataset.id == fas["id"]).first()
        assert fas_db_after_fail is not None
        assert fas_db_after_fail.is_stale is True
        assert fas_db_after_fail.row_count == 1
        assert fas_db_after_fail.source_dataset_id == adsl_v1["id"]
        assert fas_db_after_fail.files[0].file_path == str(orig_file_path)

        # Now run normal re-derive with explicit same-version-chain source_dataset_id=adsl_v2["id"]
        ok_resp = client.post(
            f"/api/datasets/{fas['id']}/re-derive?project_id={project_id}",
            json={"project_id": project_id, "source_dataset_id": adsl_v2["id"]},
        )
        assert ok_resp.status_code == 200, ok_resp.text
        assert ok_resp.json()["is_stale"] is False
        assert ok_resp.json()["row_count"] == 3

        test_db.expire_all()
        fas_db_after_ok = test_db.query(Dataset).filter(Dataset.id == fas["id"]).first()
        new_file_path = Path(fas_db_after_ok.files[0].file_path)
        assert new_file_path != orig_file_path
        assert new_file_path.is_file()
        assert not orig_file_path.exists()
        # Only the active revision's CSV + Parquet exist in fas_dir (superseded files cleaned up post-commit)
        remaining_files = sorted(p.name for p in fas_dir.iterdir())
        assert len(remaining_files) == 2
        assert all("_r" in fname for fname in remaining_files)

    def test_p2_1_and_p2_2_large_int64_precision_and_infinity_serialization(
        self,
        client: TestClient,
    ):
        """
        P2-1: `9007199254740993` (int64 > 2^53) vs `9007199254740992.0` (float64) is detected as modified.
        P2-2: `+inf` and `-inf` serialize as `"+Infinity"` / `"-Infinity"` (never `None`/`null`),
        with `+inf == +inf` unchanged, `+inf -> -inf` modified, and `NaN -> +inf` modified.
        """
        calc = DiffCalculator(patient_id_column="SUBJID")
        df_old = pd.DataFrame(
            {
                "SUBJID": ["SYN-BIG-DIFF", "SYN-BIG-SAME", "SYN-INF-SAME", "SYN-INF-FLIP", "SYN-NAN-TO-INF"],
                "BIG_ID": pd.Series(
                    [9007199254740993, 9007199254740992, 42, 100, 200], dtype="int64"
                ),
                "RATIO": [1.0, 2.0, np.inf, np.inf, np.nan],
            }
        )
        df_new = pd.DataFrame(
            {
                "SUBJID": ["SYN-BIG-DIFF", "SYN-BIG-SAME", "SYN-INF-SAME", "SYN-INF-FLIP", "SYN-NAN-TO-INF"],
                "BIG_ID": pd.Series(
                    [9007199254740992.0, 9007199254740992.0, 42.0, 100.0, 200.0], dtype="float64"
                ),
                "RATIO": [1.0, 2.0, np.inf, -np.inf, np.inf],
            }
        )

        res = calc.calculate_dataframe_diff(df_old, df_new)
        assert res["modified_subjects"] == 3
        assert res["unchanged_subjects"] == 2
        assert res["total_cell_changes"] == 3

        by_key = {(c["subject_id"], c["column"]): c for c in res["cell_changes"]}
        assert ("SYN-BIG-DIFF", "BIG_ID") in by_key
        assert by_key[("SYN-BIG-DIFF", "BIG_ID")]["old_value"] == 9007199254740993
        assert ("SYN-BIG-SAME", "BIG_ID") not in by_key
        assert ("SYN-INF-SAME", "RATIO") not in by_key

        flip_cell = by_key[("SYN-INF-FLIP", "RATIO")]
        assert flip_cell["old_value"] == "+Infinity"
        assert flip_cell["new_value"] == "-Infinity"

        nan_inf_cell = by_key[("SYN-NAN-TO-INF", "RATIO")]
        assert nan_inf_cell["old_value"] is None
        assert nan_inf_cell["new_value"] == "+Infinity"

        # Also verify end-to-end JSON serialization over HTTP endpoint with inf values
        project_id = _create_project(client, "SYN-F05-R1-INF-HTTP")
        v1 = _upload_csv_dataset(client, project_id=project_id, name="SYNTH_INF_V1", df=df_old)
        v2 = _upload_csv_dataset(
            client,
            project_id=project_id,
            name="SYNTH_INF_V2",
            df=df_new,
            parent_dataset_id=v1["id"],
        )
        http_resp = client.get(f"/api/datasets/{v2['id']}/diff?project_id={project_id}")
        assert http_resp.status_code == 200, http_resp.text
        http_changes = {
            (c["subject_id"], c["column"]): c for c in http_resp.json()["cell_changes"]
        }
        assert http_changes[("SYN-INF-FLIP", "RATIO")]["old_value"] == "+Infinity"
        assert http_changes[("SYN-INF-FLIP", "RATIO")]["new_value"] == "-Infinity"
        assert http_changes[("SYN-NAN-TO-INF", "RATIO")]["old_value"] is None
        assert http_changes[("SYN-NAN-TO-INF", "RATIO")]["new_value"] == "+Infinity"

    def test_p2_3_and_p2_4_server_side_truncated_search_and_structured_scope_auth_parity(
        self,
        client: TestClient,
        monkeypatch: pytest.MonkeyPatch,
    ):
        """
        P2-3: Server-side `search`, `column`, and `offset` on truncated diffs find matching cell
        changes beyond page 1 and report exact `total_cell_changes`, `filtered_cell_changes`,
        `returned_cell_changes`, and `truncated`.
        P2-4: Missing `project_id` / cross-project scope errors on `/diff` and `/re-derive`
        consistently return structured `{code, message, detail}` payloads, and `ICDE_TRIAL_MODE=1`
        enforces `401` on unauthenticated calls.
        """
        proj_a = _create_project(client, "SYN-F05-R1-SEARCH-A")
        proj_b = _create_project(client, "SYN-F05-R1-SEARCH-B")

        df_v1 = pd.DataFrame(
            {
                "SUBJID": [f"SYN-S-{i:03d}" for i in range(1, 11)],
                "AGE": [40 + i for i in range(10)],
                "ARM": ["SYN-CTRL"] * 10,
            }
        )
        df_v2 = df_v1.copy()
        df_v2["AGE"] = df_v2["AGE"] + 5  # 10 AGE changes
        df_v2.loc[8, "ARM"] = "SYN-RARE-COHORT"  # beyond page 1 when limit=2!

        v1 = _upload_csv_dataset(client, project_id=proj_a, name="SYNTH_PAGE_V1", df=df_v1)
        v2 = _upload_csv_dataset(
            client,
            project_id=proj_a,
            name="SYNTH_PAGE_V2",
            df=df_v2,
            parent_dataset_id=v1["id"],
        )

        # Page 1 truncated (`limit=2`) has 11 total changes, returns only 2
        page1 = client.get(
            f"/api/datasets/{v2['id']}/diff?project_id={proj_a}&limit=2&offset=0"
        )
        assert page1.status_code == 200
        p1_json = page1.json()
        assert p1_json["total_cell_changes"] == 11
        assert p1_json["filtered_cell_changes"] == 11
        assert p1_json["returned_cell_changes"] == 2
        assert p1_json["truncated"] is True

        # Server-side `search=SYN-RARE-COHORT` finds the page-5 match even with `limit=2`!
        rare_resp = client.get(
            f"/api/datasets/{v2['id']}/diff?project_id={proj_a}&limit=2&search=SYN-RARE-COHORT"
        )
        assert rare_resp.status_code == 200
        rare_json = rare_resp.json()
        assert rare_json["total_cell_changes"] == 11
        assert rare_json["filtered_cell_changes"] == 1
        assert rare_json["returned_cell_changes"] == 1
        assert rare_json["truncated"] is False
        assert rare_json["cell_changes"][0]["subject_id"] == "SYN-S-009"
        assert rare_json["cell_changes"][0]["new_value"] == "SYN-RARE-COHORT"

        # Server-side `column=ARM` via both GET and POST
        col_resp = client.post(
            f"/api/datasets/{v2['id']}/diff",
            json={"project_id": proj_a, "column": "ARM", "limit": 2, "offset": 0},
        )
        assert col_resp.status_code == 200
        assert col_resp.json()["filtered_cell_changes"] == 1
        assert col_resp.json()["cell_changes"][0]["column"] == "ARM"

        # P2-4: Structured `{code, message, detail}` payloads on missing/cross-project scope errors
        for missing_resp in (
            client.get(f"/api/datasets/{v2['id']}/diff"),
            client.post(f"/api/datasets/{v2['id']}/diff", json={}),
            client.post(f"/api/datasets/{v2['id']}/re-derive", json={}),
        ):
            assert missing_resp.status_code == 422
            m_body = missing_resp.json()
            assert m_body["code"] == "PROJECT_SCOPE_REQUIRED"
            assert isinstance(m_body["message"], str) and m_body["message"]
            assert m_body["detail"]["code"] == "PROJECT_SCOPE_REQUIRED"

        cross_diff_get = client.get(f"/api/datasets/{v2['id']}/diff?project_id={proj_b}")
        assert cross_diff_get.status_code == 404
        assert cross_diff_get.json()["code"] == "CROSS_PROJECT_DATASET_ACCESS_DENIED"
        assert cross_diff_get.json()["detail"]["code"] == "CROSS_PROJECT_DATASET_ACCESS_DENIED"

        conflict_post = client.post(
            f"/api/datasets/{v2['id']}/diff?project_id={proj_a}",
            json={"project_id": proj_b},
        )
        assert conflict_post.status_code == 422
        assert conflict_post.json()["code"] == "CROSS_PROJECT_DIFF_FORBIDDEN"

        cross_rederive = client.post(f"/api/datasets/{v2['id']}/re-derive?project_id={proj_b}")
        assert cross_rederive.status_code == 422
        assert cross_rederive.json()["code"] == "CROSS_PROJECT_REDERIVE_FORBIDDEN"
        assert cross_rederive.json()["detail"]["code"] == "CROSS_PROJECT_REDERIVE_FORBIDDEN"

        # P2-4: `ICDE_TRIAL_MODE=1` auth enforcement on `/diff` and `/re-derive`
        monkeypatch.setenv("ICDE_TRIAL_MODE", "1")
        monkeypatch.setenv("ICDE_AUTH_TOKEN", "syn-r1-trial-secret-token")

        unauth_diff = client.get(f"/api/datasets/{v2['id']}/diff?project_id={proj_a}")
        assert unauth_diff.status_code == 401
        unauth_rederive = client.post(f"/api/datasets/{v2['id']}/re-derive?project_id={proj_a}")
        assert unauth_rederive.status_code == 401

        auth_diff = client.get(
            f"/api/datasets/{v2['id']}/diff?project_id={proj_a}",
            headers={"Authorization": "Bearer syn-r1-trial-secret-token"},
        )
        assert auth_diff.status_code == 200
        assert auth_diff.json()["total_cell_changes"] == 11


class TestF05CodexRound2Regressions:
    """
    Targeted 100% `SYN-*` regression tests for Codex Round 2 findings (`F1` P1 and `F2` P2).
    """

    def test_r2_f1_preserve_literal_na_strings_in_data_and_pk_across_csv_and_xlsx(
        self,
        client: TestClient,
    ):
        """
        F1 (P1): Under the empty-cell-only missing policy (`keep_default_na=False`, `na_values=[""]`):
        - CSV and XLSX `STATUS="NA"` -> `STATUS=""` (empty cell) reports `1` modified subject / cell
          (`"NA" -> None`), while empty vs empty remains `0` changes (`NaN == NaN`).
        - Literal non-empty strings (`"NA"`, `"UNK"`, `"N/A"`, `"null"`, `"NONE"`) in data columns
          and `SUBJID="NA"` are preserved as real literal strings (never coerced to `NaN`).
        - Truly empty or whitespace-only PK cells (`""`, `None`, `"   "`) still fail closed with
          `422 NULL_OR_BLANK_PRIMARY_KEY`.
        """
        project_id = _create_project(client, "SYN-F05-R2-F1-LITERAL-NA")

        # 1. CSV: STATUS="NA" -> STATUS="" (empty cell) and SUBJID="NA" valid lexical PK
        csv_v1_ds = client.post(
            "/api/datasets",
            json={"name": "SYNTH_NA_CSV_V1", "project_id": project_id},
        ).json()
        raw_csv_v1 = (
            b"SUBJID,STATUS,NOTE,SCORE\n"
            b"SYN-01,NA,null,10.5\n"
            b"NA,UNK,,20.0\n"
            b"SYN-03,N/A,NONE,30.0\n"
        )
        assert (
            client.post(
                f"/api/datasets/{csv_v1_ds['id']}/files?project_id={project_id}",
                files={"files": ("SYNTH_NA_CSV_V1.csv", io.BytesIO(raw_csv_v1), "text/csv")},
            ).status_code
            == 200
        )

        csv_v2_ds = client.post(
            "/api/datasets",
            json={
                "name": "SYNTH_NA_CSV_V2",
                "project_id": project_id,
                "parent_dataset_id": csv_v1_ds["id"],
            },
        ).json()
        raw_csv_v2 = (
            b"SUBJID,STATUS,NOTE,SCORE\n"
            b"SYN-01,,null,10.5\n"
            b"NA,UNK,,20.0\n"
            b"SYN-03,N/A,NONE,30.0\n"
        )
        assert (
            client.post(
                f"/api/datasets/{csv_v2_ds['id']}/files?project_id={project_id}",
                files={"files": ("SYNTH_NA_CSV_V2.csv", io.BytesIO(raw_csv_v2), "text/csv")},
            ).status_code
            == 200
        )

        csv_resp = client.get(f"/api/datasets/{csv_v2_ds['id']}/diff?project_id={project_id}")
        assert csv_resp.status_code == 200, csv_resp.text
        csv_diff = csv_resp.json()
        assert csv_diff["added_subjects"] == 0
        assert csv_diff["removed_subjects"] == 0
        assert csv_diff["modified_subjects"] == 1
        assert csv_diff["unchanged_subjects"] == 2
        assert csv_diff["total_cell_changes"] == 1
        assert csv_diff["modified_subject_ids"] == ["SYN-01"]
        assert csv_diff["cell_changes"] == [
            {
                "subject_id": "SYN-01",
                "column": "STATUS",
                "column_label": None,
                "old_value": "NA",
                "new_value": None,
            }
        ]

        # 2. XLSX: STATUS="NA" -> empty cell (None / "") and SUBJID="NA" valid lexical PK
        buf_x1 = io.BytesIO()
        pd.DataFrame(
            {
                "SUBJID": ["SYN-01", "NA", "SYN-03"],
                "STATUS": ["NA", "UNK", "N/A"],
                "NOTE": ["null", None, "NONE"],
                "SCORE": [10.5, 20.0, 30.0],
            }
        ).to_excel(buf_x1, index=False, engine="openpyxl")
        buf_x1.seek(0)
        xlsx_v1_ds = client.post(
            "/api/datasets",
            json={"name": "SYNTH_NA_XLSX_V1", "project_id": project_id},
        ).json()
        assert (
            client.post(
                f"/api/datasets/{xlsx_v1_ds['id']}/files?project_id={project_id}",
                files={
                    "files": (
                        "SYNTH_NA_XLSX_V1.xlsx",
                        buf_x1,
                        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    )
                },
            ).status_code
            == 200
        )

        buf_x2 = io.BytesIO()
        pd.DataFrame(
            {
                "SUBJID": ["SYN-01", "NA", "SYN-03"],
                "STATUS": ["", "UNK", "N/A"],
                "NOTE": ["null", None, "NONE"],
                "SCORE": [10.5, 20.0, 30.0],
            }
        ).to_excel(buf_x2, index=False, engine="openpyxl")
        buf_x2.seek(0)
        xlsx_v2_ds = client.post(
            "/api/datasets",
            json={
                "name": "SYNTH_NA_XLSX_V2",
                "project_id": project_id,
                "parent_dataset_id": xlsx_v1_ds["id"],
            },
        ).json()
        assert (
            client.post(
                f"/api/datasets/{xlsx_v2_ds['id']}/files?project_id={project_id}",
                files={
                    "files": (
                        "SYNTH_NA_XLSX_V2.xlsx",
                        buf_x2,
                        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    )
                },
            ).status_code
            == 200
        )

        xlsx_resp = client.get(f"/api/datasets/{xlsx_v2_ds['id']}/diff?project_id={project_id}")
        assert xlsx_resp.status_code == 200, xlsx_resp.text
        xlsx_diff = xlsx_resp.json()
        assert xlsx_diff["modified_subjects"] == 1
        assert xlsx_diff["unchanged_subjects"] == 2
        assert xlsx_diff["total_cell_changes"] == 1
        assert xlsx_diff["cell_changes"] == [
            {
                "subject_id": "SYN-01",
                "column": "STATUS",
                "column_label": None,
                "old_value": "NA",
                "new_value": None,
            }
        ]

        # 3. Truly empty PK cell in CSV and XLSX still fails closed with 422 NULL_OR_BLANK_PRIMARY_KEY
        empty_pk_csv = client.post(
            "/api/datasets",
            json={
                "name": "SYNTH_EMPTY_PK_CSV",
                "project_id": project_id,
                "parent_dataset_id": csv_v1_ds["id"],
            },
        ).json()
        client.post(
            f"/api/datasets/{empty_pk_csv['id']}/files?project_id={project_id}",
            files={
                "files": (
                    "SYNTH_EMPTY_PK_CSV.csv",
                    io.BytesIO(b"SUBJID,STATUS,NOTE,SCORE\n,NA,null,10.5\n"),
                    "text/csv",
                )
            },
        )
        empty_csv_diff = client.get(
            f"/api/datasets/{empty_pk_csv['id']}/diff?project_id={project_id}"
        )
        assert empty_csv_diff.status_code == 422
        assert empty_csv_diff.json()["code"] == "NULL_OR_BLANK_PRIMARY_KEY"

        buf_empty_x = io.BytesIO()
        pd.DataFrame({"SUBJID": ["SYN-01", None], "STATUS": ["NA", "UNK"]}).to_excel(
            buf_empty_x, index=False, engine="openpyxl"
        )
        buf_empty_x.seek(0)
        empty_pk_xlsx = client.post(
            "/api/datasets",
            json={
                "name": "SYNTH_EMPTY_PK_XLSX",
                "project_id": project_id,
                "parent_dataset_id": xlsx_v1_ds["id"],
            },
        ).json()
        client.post(
            f"/api/datasets/{empty_pk_xlsx['id']}/files?project_id={project_id}",
            files={
                "files": (
                    "SYNTH_EMPTY_PK_XLSX.xlsx",
                    buf_empty_x,
                    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                )
            },
        )
        empty_xlsx_diff = client.get(
            f"/api/datasets/{empty_pk_xlsx['id']}/diff?project_id={project_id}"
        )
        assert empty_xlsx_diff.status_code == 422
        assert empty_xlsx_diff.json()["code"] == "NULL_OR_BLANK_PRIMARY_KEY"

    def test_r2_f2_branched_version_tree_no_sibling_stale_and_multi_tip_rederive(
        self,
        client: TestClient,
        test_db,
    ):
        """
        F2 (P2): In branched `VERSION_OF` tree `V1 -> V2A`, `V1 -> V2B`:
        1. Linking `V1 -> V2B` marks direct derivations of `V1` stale, while leaving `DERIVED_2A`
           (derived from sibling `V2A`) `is_stale=False`.
        2. Linking `V2A -> V3A` marks `DERIVED_2A` (from `V2A`) and `DERIVED_1` (from `V1`)
           `is_stale=True`, while sibling `DERIVED_2B` (from `V2B`) remains `is_stale=False`!
        3. `re-derive` without `source_dataset_id`:
           - On `DERIVED_2A` (`source_dataset_id=V2A`), resolves cleanly along unique linear
             descendant path `V2A -> V3A` (`200 OK`, `source_dataset_id == V3A`).
           - On `DERIVED_1` (`source_dataset_id=V1`), fails closed with `422 AMBIGUOUS_UPSTREAM_VERSION`
             listing both distinct branch tips (`V2B`, `V3A`), succeeding once explicit
             `source_dataset_id` is supplied.
        """
        project_id = _create_project(client, "SYN-F05-R2-F2-BRANCHED-STALE")

        script_id = client.post(
            "/api/scripts",
            json={
                "project_id": project_id,
                "name": "synth_branch_filter",
                "display_name": "SYNTH Branch Filter",
                "description": "Filter AGE >= 50",
                "code": (
                    "import pandas as pd\n"
                    "def transform(df: pd.DataFrame) -> pd.DataFrame:\n"
                    "    return df[df['AGE'] >= 50].copy()\n"
                ),
            },
        ).json()["id"]

        v1 = _upload_csv_dataset(
            client,
            project_id=project_id,
            name="SYNTH_BRANCH_V1",
            df=pd.DataFrame({"SUBJID": ["SYN-01"], "AGE": [55]}),
            version_name="v1.0",
        )
        derived_1 = client.post(
            f"/api/datasets/{v1['id']}/derive?project_id={project_id}",
            json={
                "project_id": project_id,
                "script_id": script_id,
                "output_name": "SYNTH_DERIVED_1",
            },
        ).json()
        assert derived_1["is_stale"] is False

        # Branch A: V1 -> V2A, with DERIVED_2A from V2A
        v2a = _upload_csv_dataset(
            client,
            project_id=project_id,
            name="SYNTH_BRANCH_V2A",
            df=pd.DataFrame({"SUBJID": ["SYN-01", "SYN-02"], "AGE": [55, 62]}),
            version_name="v2.0-A",
            parent_dataset_id=v1["id"],
        )
        derived_2a = client.post(
            f"/api/datasets/{v2a['id']}/derive?project_id={project_id}",
            json={
                "project_id": project_id,
                "script_id": script_id,
                "output_name": "SYNTH_DERIVED_2A",
            },
        ).json()
        assert derived_2a["is_stale"] is False

        # Branch B: V1 -> V2B, with DERIVED_2B from V2B
        v2b = _upload_csv_dataset(
            client,
            project_id=project_id,
            name="SYNTH_BRANCH_V2B",
            df=pd.DataFrame({"SUBJID": ["SYN-01", "SYN-03"], "AGE": [55, 70]}),
            version_name="v2.0-B",
            parent_dataset_id=v1["id"],
        )
        derived_2b = client.post(
            f"/api/datasets/{v2b['id']}/derive?project_id={project_id}",
            json={
                "project_id": project_id,
                "script_id": script_id,
                "output_name": "SYNTH_DERIVED_2B",
            },
        ).json()
        assert derived_2b["is_stale"] is False

        # Creating sibling V1 -> V2B must NOT have marked DERIVED_2A stale!
        assert (
            client.get(f"/api/datasets/{derived_2a['id']}?project_id={project_id}").json()[
                "is_stale"
            ]
            is False
        )

        # Clear DERIVED_1's stale flag in DB first so we prove linking V2A -> V3A specifically re-marks DERIVED_1 stale!
        d1_row = test_db.query(Dataset).filter(Dataset.id == derived_1["id"]).one()
        d1_row.is_stale = False
        d1_row.stale_reason = None
        test_db.commit()

        # Upload V3A and link V2A -> V3A
        v3a = _upload_csv_dataset(
            client,
            project_id=project_id,
            name="SYNTH_BRANCH_V3A",
            df=pd.DataFrame(
                {"SUBJID": ["SYN-01", "SYN-02", "SYN-04"], "AGE": [55, 62, 68]}
            ),
            version_name="v3.0-A",
            parent_dataset_id=v2a["id"],
        )

        d1_after = client.get(f"/api/datasets/{derived_1['id']}?project_id={project_id}").json()
        d2a_after = client.get(f"/api/datasets/{derived_2a['id']}?project_id={project_id}").json()
        d2b_after = client.get(f"/api/datasets/{derived_2b['id']}?project_id={project_id}").json()

        assert d2a_after["is_stale"] is True
        assert d1_after["is_stale"] is True
        assert d2b_after["is_stale"] is False, (
            f"Unrelated sibling DERIVED_2B was wrongly marked stale: {d2b_after}"
        )
        assert d2b_after["stale_reason"] is None

        # Re-deriving DERIVED_2A (attached to V2A) without source_dataset_id resolves uniquely to V3A
        rederive_2a = client.post(
            f"/api/datasets/{derived_2a['id']}/re-derive?project_id={project_id}",
            json={"project_id": project_id},
        )
        assert rederive_2a.status_code == 200, rederive_2a.text
        assert rederive_2a.json()["is_stale"] is False
        assert rederive_2a.json()["source_dataset_id"] == v3a["id"]
        assert rederive_2a.json()["row_count"] == 3

        # Re-deriving DERIVED_1 (attached to root V1 with tips V3A and V2B) without source_dataset_id fails closed 422
        ambig_resp = client.post(
            f"/api/datasets/{derived_1['id']}/re-derive?project_id={project_id}",
            json={"project_id": project_id},
        )
        assert ambig_resp.status_code == 422, ambig_resp.text
        ambig_body = ambig_resp.json()
        assert ambig_body["code"] == "AMBIGUOUS_UPSTREAM_VERSION"
        assert set(ambig_body["candidate_version_ids"]) == {v3a["id"], v2b["id"]}

        # Providing explicit source_dataset_id=V3A succeeds cleanly
        explicit_resp = client.post(
            f"/api/datasets/{derived_1['id']}/re-derive?project_id={project_id}",
            json={"project_id": project_id, "source_dataset_id": v3a["id"]},
        )
        assert explicit_resp.status_code == 200, explicit_resp.text
        assert explicit_resp.json()["is_stale"] is False
        assert explicit_resp.json()["source_dataset_id"] == v3a["id"]
        assert explicit_resp.json()["row_count"] == 3
