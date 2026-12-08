"""
Tests for API endpoints with mandatory `project_id` workspace isolation.
"""
import io
import pytest
from fastapi.testclient import TestClient


@pytest.fixture
def client(test_db):
    """Create a test client with test database."""
    from app.main import app
    from app.database import get_db

    def override_get_db():
        try:
            yield test_db
        finally:
            pass

    app.dependency_overrides[get_db] = override_get_db
    client = TestClient(app)
    yield client
    app.dependency_overrides.clear()


@pytest.fixture
def syn_project_id(client: TestClient) -> str:
    """Create an isolated synthetic project for API tests."""
    resp = client.post(
        "/api/projects",
        json={"name": "SYN-PROJ-API-SUITE", "description": "Synthetic API test project"},
    )
    assert resp.status_code == 201
    return resp.json()["id"]


class TestScriptAPI:
    """Tests for Script CRUD API."""

    def test_create_script(self, client, syn_project_id):
        """Test creating a new script."""
        response = client.post(
            "/api/scripts",
            json={
                "project_id": syn_project_id,
                "name": "create_fas",
                "display_name": "FAS Generation",
                "description": "Generate Full Analysis Set",
                "code": "def transform(df): return df[df['RANDFL']=='Y']",
                "keywords": ["FAS", "全分析集"],
            },
        )

        assert response.status_code == 201
        data = response.json()
        assert data["name"] == "create_fas"
        assert data["project_id"] == syn_project_id
        assert data["id"] is not None

    def test_create_script_duplicate_name(self, client, syn_project_id):
        """Test that duplicate script names within the same project are rejected."""
        client.post(
            "/api/scripts",
            json={
                "project_id": syn_project_id,
                "name": "create_fas",
                "display_name": "FAS",
                "description": "FAS script",
                "code": "def transform(df): return df",
            },
        )

        response = client.post(
            "/api/scripts",
            json={
                "project_id": syn_project_id,
                "name": "create_fas",
                "display_name": "Another FAS",
                "description": "Another FAS script",
                "code": "def transform(df): return df",
            },
        )

        assert response.status_code == 409
        assert "already exists" in response.json()["detail"].lower()

    def test_list_scripts(self, client, syn_project_id):
        """Test listing all scripts in a project."""
        client.post(
            "/api/scripts",
            json={
                "project_id": syn_project_id,
                "name": "script1",
                "display_name": "Script 1",
                "description": "First script",
                "code": "def transform(df): return df",
            },
        )
        client.post(
            "/api/scripts",
            json={
                "project_id": syn_project_id,
                "name": "script2",
                "display_name": "Script 2",
                "description": "Second script",
                "code": "def transform(df): return df",
            },
        )

        response = client.get(f"/api/scripts?project_id={syn_project_id}")

        assert response.status_code == 200
        data = response.json()
        assert len(data) >= 2

    def test_get_script(self, client, syn_project_id):
        """Test getting a single script."""
        create_response = client.post(
            "/api/scripts",
            json={
                "project_id": syn_project_id,
                "name": "test_script",
                "display_name": "Test",
                "description": "Test script",
                "code": "def transform(df): return df",
            },
        )
        script_id = create_response.json()["id"]

        response = client.get(f"/api/scripts/{script_id}?project_id={syn_project_id}")

        assert response.status_code == 200
        assert response.json()["name"] == "test_script"

    def test_search_scripts(self, client, syn_project_id):
        """Test searching scripts by keyword/description within a project."""
        client.post(
            "/api/scripts",
            json={
                "project_id": syn_project_id,
                "name": "create_fas",
                "display_name": "FAS Generation",
                "description": "Generate Full Analysis Set for efficacy",
                "code": "def transform(df): return df",
                "keywords": ["FAS", "全分析集", "efficacy"],
            },
        )
        client.post(
            "/api/scripts",
            json={
                "project_id": syn_project_id,
                "name": "create_safety",
                "display_name": "Safety Set",
                "description": "Generate safety analysis population",
                "code": "def transform(df): return df",
                "keywords": ["safety", "安全性"],
            },
        )

        response = client.get(f"/api/scripts/search?q=FAS&project_id={syn_project_id}")
        assert response.status_code == 200
        results = response.json()
        assert any(s["name"] == "create_fas" for s in results)

        response = client.get(f"/api/scripts/search?q=安全性&project_id={syn_project_id}")
        assert response.status_code == 200
        results = response.json()
        assert any(s["name"] == "create_safety" for s in results)

    def test_delete_script(self, client, syn_project_id):
        """Test deleting a script."""
        create_response = client.post(
            "/api/scripts",
            json={
                "project_id": syn_project_id,
                "name": "to_delete",
                "display_name": "Delete Me",
                "description": "Script to delete",
                "code": "def transform(df): return df",
            },
        )
        script_id = create_response.json()["id"]

        response = client.delete(f"/api/scripts/{script_id}?project_id={syn_project_id}")
        assert response.status_code == 204

        response = client.get(f"/api/scripts/{script_id}?project_id={syn_project_id}")
        assert response.status_code == 404


class TestDatasetVersionAPI:
    """Tests for dataset versioning API."""

    def test_upload_new_version(self, client, syn_project_id, sample_csv_content, test_upload_dir):
        """Test uploading a new version of a dataset."""
        files = {"files": ("test.csv", io.BytesIO(sample_csv_content.encode()), "text/csv")}
        create_response = client.post(
            "/api/datasets",
            json={
                "name": "SYN_Study_ABC_2024-03-01",
                "crf_version": "v1.0",
                "project_id": syn_project_id,
            },
        )
        assert create_response.status_code == 201
        dataset_id = create_response.json()["id"]

        client.post(f"/api/datasets/{dataset_id}/files?project_id={syn_project_id}", files=files)

        response = client.post(
            "/api/datasets",
            json={
                "name": "SYN_Study_ABC_2024-03-15",
                "crf_version": "v1.1",
                "parent_dataset_id": dataset_id,
                "project_id": syn_project_id,
            },
        )

        assert response.status_code == 201
        data = response.json()
        assert data["parent_dataset_id"] == dataset_id

    def test_get_dataset_versions(self, client, syn_project_id):
        """Test getting version history of a dataset."""
        v1_response = client.post(
            "/api/datasets",
            json={
                "name": "SYN_Study_ABC_v1",
                "crf_version": "v1.0",
                "project_id": syn_project_id,
            },
        )
        v1_id = v1_response.json()["id"]

        client.post(
            "/api/datasets",
            json={
                "name": "SYN_Study_ABC_v2",
                "crf_version": "v1.1",
                "parent_dataset_id": v1_id,
                "project_id": syn_project_id,
            },
        )

        response = client.get(f"/api/datasets/{v1_id}/versions?project_id={syn_project_id}")
        assert response.status_code == 200
        versions = response.json()
        assert len(versions) >= 1


class TestDatasetDerivationAPI:
    """Tests for dataset derivation API."""

    def test_derive_dataset_with_script(self, client, syn_project_id, sample_csv_content):
        """Test creating a derived dataset using a script."""
        create_response = client.post(
            "/api/datasets",
            json={"name": "SYN_Study_ABC_2024-03-01", "project_id": syn_project_id},
        )
        dataset_id = create_response.json()["id"]

        files = {"files": ("test.csv", io.BytesIO(sample_csv_content.encode()), "text/csv")}
        client.post(f"/api/datasets/{dataset_id}/files?project_id={syn_project_id}", files=files)

        script_response = client.post(
            "/api/scripts",
            json={
                "project_id": syn_project_id,
                "name": "create_fas",
                "display_name": "FAS",
                "description": "Generate FAS",
                "code": """
import pandas as pd

def transform(df: pd.DataFrame) -> pd.DataFrame:
    return df[(df['RANDFL'] == 'Y') & (df['PPROTFL'] != 'Y')]
""",
            },
        )
        script_id = script_response.json()["id"]

        response = client.post(
            f"/api/datasets/{dataset_id}/derive?project_id={syn_project_id}",
            json={
                "script_id": script_id,
                "output_name": "SYN_Study_ABC_2024-03-01_FAS",
                "project_id": syn_project_id,
            },
        )

        assert response.status_code == 201
        data = response.json()
        assert data["type"] == "DERIVED"
        assert data["source_dataset_id"] == dataset_id
        assert data["script_id"] == script_id
        assert data["row_count"] == 3

    def test_get_derived_datasets(self, client, syn_project_id):
        """Test getting all datasets derived from a source."""
        source_response = client.post(
            "/api/datasets",
            json={"name": "SYN_Source", "project_id": syn_project_id},
        )
        source_id = source_response.json()["id"]

        response = client.get(f"/api/datasets/{source_id}/derived?project_id={syn_project_id}")
        assert response.status_code == 200
        assert isinstance(response.json(), list)

    def test_mark_derived_datasets_stale(self, client):
        """Test that derived datasets are marked stale when source is updated."""
        pass


class TestDatasetLineageAPI:
    """Tests for dataset lineage API."""

    def test_get_dataset_lineage(self, client, syn_project_id):
        """Test getting full lineage of a dataset."""
        raw_response = client.post(
            "/api/datasets",
            json={"name": "SYN_Raw_Data", "project_id": syn_project_id},
        )
        raw_id = raw_response.json()["id"]

        response = client.get(f"/api/datasets/{raw_id}/lineage?project_id={syn_project_id}")
        assert response.status_code == 200
        lineage = response.json()
        assert "ancestors" in lineage
        assert "descendants" in lineage
