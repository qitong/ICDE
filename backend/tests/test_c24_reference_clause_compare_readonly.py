"""SYN-REF-DIFF-02 black-box proof for the existing project-scoped read endpoints."""
import hashlib
import io
import stat

from fastapi.testclient import TestClient
from pypdf import PdfWriter

from app.database import get_db
from app.main import create_app
from app.models.reference import ReferenceDocument, ReferenceSection


def _fingerprint(path):
    return stat.S_IMODE(path.stat().st_mode), hashlib.sha256(path.read_bytes()).hexdigest()


def test_c24_syn_ref_diff_02_scoped_pair_reads_leave_references_and_raw_immutable(
    test_db, isolate_upload_and_secret_paths, tmp_path
):
    upload_dir = isolate_upload_and_secret_paths["upload_dir"]
    application = create_app(static_dir=tmp_path / "no_static")

    def override_get_db():
        yield test_db

    application.dependency_overrides[get_db] = override_get_db
    try:
        with TestClient(application) as client:
            a = client.post("/api/projects", json={"name": "SYN-C24-A"}).json()["id"]
            b = client.post("/api/projects", json={"name": "SYN-C24-B"}).json()["id"]
            sources = {
                "SYN_SAP_v1.md": b"# 1. Objectives\nSYN objective.\n\n## 3.2 Endpoint Window\nSYN endpoint within 28 days.\n\n## 4.1 Exploratory\nSYN exploratory clause.\n",
                "SYN_SAP_v2.md": b"# 1. Objectives\nSYN objective.\n\n## 3.2 Endpoint Window\nSYN endpoint within 30 days.\n\n## 5. Sensitivity\nSYN sensitivity clause.\n",
            }
            uploaded = []
            for filename, content in sources.items():
                response = client.post(
                    "/api/references/upload", data={"project_id": a},
                    files={"file": (filename, content, "text/markdown")},
                )
                assert response.status_code == 201, response.text
                uploaded.append(response.json())
            pdf = PdfWriter()
            pdf.add_blank_page(width=612, height=792)
            stream = io.BytesIO()
            pdf.write(stream)
            scan_response = client.post(
                "/api/references/upload", data={"project_id": a},
                files={"file": ("SYN_SCANNED.pdf", stream.getvalue(), "application/pdf")},
            )
            assert scan_response.status_code == 201, scan_response.text
            scan = scan_response.json()
            assert scan["has_text_layer"] is False
            assert scan["parse_status"] == "no_text_layer"
            assert scan["sections"] == []

            raw_dir = upload_dir / "datasets" / a / "SYN_RAW"
            raw_dir.mkdir(parents=True)
            raw_path = raw_dir / "SYN_RAW.csv"
            raw_path.write_bytes(b"SYN_SUBJID,SYN_ARM\nSYN-001,SYN-A\n")
            raw_path.chmod(0o444)
            paths = [
                upload_dir / "references" / a / doc["id"] / doc["filename"]
                for doc in [*uploaded, scan]
            ] + [raw_path]
            before = {str(path): _fingerprint(path) for path in paths}
            assert all(mode == 0o444 for mode, _ in before.values())
            rows_before = (test_db.query(ReferenceDocument).count(), test_db.query(ReferenceSection).count())

            listing = client.get("/api/references", params={"project_id": a})
            assert listing.status_code == 200
            assert {doc["filename"] for doc in listing.json()} == {*sources, "SYN_SCANNED.pdf"}
            for doc in uploaded:
                response = client.get(f"/api/references/{doc['id']}", params={"project_id": a})
                assert response.status_code == 200
                assert response.json()["sections"]
                assert response.json()["project_id"] == a
                assert client.get(f"/api/references/{doc['id']}", params={"project_id": b}).status_code == 404
            assert client.get(f"/api/references/{scan['id']}", params={"project_id": a}).json()["sections"] == []
            assert client.get(f"/api/references/{uploaded[0]['id']}").status_code == 422
            assert {str(path): _fingerprint(path) for path in paths} == before
            assert (test_db.query(ReferenceDocument).count(), test_db.query(ReferenceSection).count()) == rows_before
    finally:
        application.dependency_overrides.clear()
