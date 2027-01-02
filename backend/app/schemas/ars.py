"""C32 request contracts and the pinned CDISC ARS v1.0.0 validator."""

import hashlib
import json
from pathlib import Path
from typing import Annotated, Literal

from jsonschema import Draft7Validator
from pydantic import BaseModel, ConfigDict, Field

from app.schemas.table1_result import Table1Request


SCHEMA_SHA256 = "bf8dd98f3cf0abc4e88624600e3cf1962db0fd76f461a1d7e5c841bd788102e4"
MAX_SHELL_BYTES = 5 * 1024 * 1024
MAX_SHELL_DEPTH = 32
Digest = Annotated[str, Field(pattern=r"^sha256:[a-f0-9]{64}$")]
Identifier = Annotated[str, Field(min_length=1, max_length=128)]


class Table1ArsSource(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source_kind: Literal["table1_result"]
    cohort_draft_id: Identifier
    cohort_snapshot_id: Digest
    table1_request: Table1Request
    result_id: Digest


class ReportArsSource(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source_kind: Literal["verified_report"]
    report_id: Identifier
    revision: int = Field(strict=True, ge=1)


ArsSource = Annotated[Table1ArsSource | ReportArsSource, Field(discriminator="source_kind")]


class CompareArsShell(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source: ArsSource
    shell_json: str


schema_path = Path(__file__).parent / "vendor" / "ars_v1_0_0" / "ars_ldm.schema.json"
schema_bytes = schema_path.read_bytes()
if hashlib.sha256(schema_bytes).hexdigest() != SCHEMA_SHA256:
    raise RuntimeError("Pinned CDISC ARS v1.0.0 schema checksum mismatch")
official_schema = json.loads(schema_bytes)
Draft7Validator.check_schema(official_schema)
ARS_VALIDATOR = Draft7Validator(official_schema)
# The release's document envelope permits extensions, but its ReportingEvent does not.
REPORTING_EVENT_VALIDATOR = ARS_VALIDATOR.evolve(schema={
    "$ref": "#/$defs/ReportingEvent", "$defs": official_schema["$defs"],
})
