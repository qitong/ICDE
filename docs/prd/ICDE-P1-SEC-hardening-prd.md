# ICDE P1 security and F10-R1a governance hardening

**Card:** ICDE-FIX-20261228-P1-SEC · **Issue:** qitong/ICDE#55 · **Scope:** isolated branch `qitong/icde-p1-sec-f10-hardening`

## Goal

Close sandbox, URL, project-scope, file-path, and report lifecycle gaps without changing the P0 fixes or the F09 worktree. All acceptance data are synthetic.

## Requirements and acceptance

| Surface | Required behavior | Acceptance evidence |
| --- | --- | --- |
| Script sandbox | Reject `query`, `format`, `format_map`, remove builtin `format`; apply address-space and process limits; discard child stdout | AST negative tests, bounded-output test, limit test |
| Async script routes | Wait for the isolated child off the event loop while ORM reads/writes stay on request thread | Route regression and source hash checks |
| LLM endpoints | Custom bases use public HTTPS; local HTTP requires `ICDE_ALLOW_LOCAL_LLM_BASE_URL=1`; reject non-public resolved addresses and unknown providers; stop redirects | IPv4/IPv6/CGNAT/link-local and provider tests |
| OpenCode | `OPENCODE_SERVER_URL` accepts loopback only | Non-loopback negative test |
| Harness and auth | Validate message `@references/` against project scope; authenticated CORS preflight succeeds | Cross-project and OPTIONS tests |
| Analysis inputs | Five services resolve dataset files under active `UPLOAD_DIR` after symlinks | Outside-symlink negative tests |
| F10-R1a | List is read-only and avoids SciPy/CONSORT replay; source drift displays stale; non-SYN reports return `SYN_ONLY_REPORT`; delete is project scoped; workspace clears on project switch | Read-only, SYN, delete and no-key switch tests |

## Report freshness contract

Creation stores an internal fingerprint in the report snapshot: the source and derived file SHA-256, size, mtime, resolved path, codebook rows, cohort draft update timestamp and adjudications, lineage and stale flag. List computes the same read-only fingerprint and checks template/format versions. It only *displays* `stale`; detail, verification, and export retain full replay and can persist their existing stale state. List sends `Cache-Control: no-store` and performs no report commit.

## Security and operational notes

The file guard uses the active `app.config.UPLOAD_DIR`, which test fixtures can patch. URL validation resolves all DNS answers at configuration and provider use time; clients disable redirects. DNS rebinding between validation and a later connection remains an infrastructure concern and should be addressed with network egress controls. macOS rejects `RLIMIT_AS` with an OS error; the runner logs an explicit warning there, while Linux applies the cap. `RLIMIT_NPROC` remains enforced on both. No patient data, credentials, or API keys are included in tests or docs.
