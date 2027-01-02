# CDISC Dataset-JSON v1.1 schemas

The two schemas and MIT license come from the CDISC Dataset-JSON v1.1 tag,
commit `6586cf933013a72545f70010be0a36264e026937`.
[Upstream release](https://github.com/cdisc-org/DataExchange-DatasetJson/releases/tag/v1.1)

The NDJSON schema ships with two dangling local references for column and
source-system definitions. The validator supplies the corresponding definitions
from the same release's JSON schema in memory, and closes the NDJSON metadata
object to unknown fields. The original schema resources are kept with their
license and LF line endings. Application validation checks version syntax, type and shape of cells,
row counts, unique names, duplicate JSON keys, depth, and UTF-8.
