"""
Standalone isolated child runner for `ScriptExecutor`.

Defense-in-depth runtime sandbox:
1. Pre-imports the exact module allowlist and warms up in-memory Arrow/CSV serialization
   before executing user code.
2. Pre-opens only the single result file descriptor (`out_fd`) and hides OS/file handles inside
   a private closure before arming the kernel audit hook.
3. Arms a permanent PEP 578 CPython runtime audit hook (`sys.addaudithook`) that unconditionally
   blocks all `open`, `ctypes.*`, `subprocess.*`, `socket.*`, `os.*` process/filesystem/permission
   calls, `mmap.*`, `fcntl.*`, `shutil.*`, and code-deserialization events at the C runtime level.
4. Executes `transform(df)` with restricted `__builtins__` and exact-match `_safe_import`,
   serializing the resulting DataFrame strictly in-memory (`io.BytesIO`) over `out_fd`.
"""

from __future__ import annotations

import base64
import builtins as _real_builtins
import collections
import collections.abc
import datetime
import decimal
import functools
import io
import itertools
import json
import math
import os as _runner_os
import re
import statistics
import sys
import typing
from pathlib import Path
from typing import Any, Callable, Dict

import numpy as np
import pandas as pd
import pyarrow as _pa  # noqa: F401
import pyarrow.parquet as _pq  # noqa: F401

# Pre-retain allowed stdlib references so `sys.modules` hits require zero post-hook file opens
_PRELOADED_STDLIB = (
    collections,
    collections.abc,
    datetime,
    decimal,
    functools,
    itertools,
    math,
    re,
    statistics,
    typing,
)

ALLOWED_EXACT_MODULES = frozenset(
    {
        "pandas",
        "numpy",
        "math",
        "statistics",
        "datetime",
        "re",
        "decimal",
        "collections",
        "collections.abc",
        "itertools",
        "functools",
        "typing",
    }
)

FORBIDDEN_IMPORT_ATTRIBUTES = frozenset(
    {
        "*",
        "ctypeslib",
        "ctypes",
        "f2py",
        "testing",
        "distutils",
        "lib",
        "io",
        "plotting",
        "core",
        "_libs",
        "compat",
        "util",
        "eval",
        "read_csv",
        "read_table",
        "read_fwf",
        "read_clipboard",
        "read_excel",
        "read_parquet",
        "read_orc",
        "read_feather",
        "read_gbq",
        "read_html",
        "read_xml",
        "read_json",
        "read_stata",
        "read_sas",
        "read_spss",
        "read_pickle",
        "read_hdf",
        "read_sql",
        "read_sql_table",
        "read_sql_query",
        "to_csv",
        "to_parquet",
        "to_pickle",
        "to_excel",
        "to_json",
        "to_html",
        "to_feather",
        "to_latex",
        "to_stata",
        "to_gbq",
        "to_hdf",
        "to_sql",
        "to_xml",
        "to_markdown",
        "to_clipboard",
        "fromfile",
        "tofile",
        "memmap",
        "load",
        "save",
        "savez",
        "savez_compressed",
        "loadtxt",
        "savetxt",
        "genfromtxt",
        "fromregex",
        "DataSource",
    }
)

BLOCKED_AUDIT_PREFIXES = (
    "ctypes.",
    "subprocess.",
    "socket.",
    "urllib.",
    "ftplib.",
    "http.",
    "smtplib.",
    "telnetlib.",
    "webbrowser.",
    "shutil.",
    "tempfile.",
    "glob.",
    "pty.",
    "fcntl.",
    "mmap.",
    "os.posix_spawn",
    "os.exec",
    "os.spawn",
)

BLOCKED_AUDIT_EXACT = frozenset(
    {
        "open",
        "os.system",
        "os.exec",
        "os.posix_spawn",
        "os.spawn",
        "os.fork",
        "os.forkpty",
        "os.popen",
        "os.chmod",
        "os.chown",
        "os.lchmod",
        "os.lchown",
        "os.fchmod",
        "os.fchown",
        "os.remove",
        "os.unlink",
        "os.rmdir",
        "os.mkdir",
        "os.renames",
        "os.rename",
        "os.replace",
        "os.link",
        "os.symlink",
        "os.readlink",
        "os.listdir",
        "os.scandir",
        "os.walk",
        "os.fwalk",
        "os.chdir",
        "os.fchdir",
        "os.chroot",
        "os.kill",
        "os.killpg",
        "os.putenv",
        "os.unsetenv",
        "os.truncate",
        "pickle.find_class",
        "marshal.loads",
    }
)

SAFE_BUILTIN_NAMES = (
    "abs",
    "all",
    "any",
    "ascii",
    "bin",
    "bool",
    "bytearray",
    "bytes",
    "callable",
    "chr",
    "complex",
    "dict",
    "divmod",
    "enumerate",
    "filter",
    "float",
    "format",
    "frozenset",
    "hash",
    "hex",
    "int",
    "isinstance",
    "issubclass",
    "iter",
    "len",
    "list",
    "map",
    "max",
    "min",
    "next",
    "object",
    "oct",
    "ord",
    "pow",
    "print",
    "range",
    "repr",
    "reversed",
    "round",
    "set",
    "slice",
    "sorted",
    "str",
    "sum",
    "tuple",
    "type",
    "zip",
    "True",
    "False",
    "None",
    "Ellipsis",
    "NotImplemented",
    "__build_class__",
    # Safe exception hierarchy
    "BaseException",
    "Exception",
    "ArithmeticError",
    "AssertionError",
    "AttributeError",
    "EOFError",
    "FloatingPointError",
    "IndexError",
    "KeyError",
    "LookupError",
    "NameError",
    "NotImplementedError",
    "OverflowError",
    "RuntimeError",
    "StopIteration",
    "SyntaxError",
    "TypeError",
    "UnicodeError",
    "ValueError",
    "ZeroDivisionError",
)


class SecurityPolicyError(Exception):
    """Raised when script code attempts a forbidden import, attribute, or runtime syscall."""


def _audit_guard(event: str, args: tuple) -> None:  # noqa: ARG001
    """
    PEP 578 CPython runtime audit hook.
    Once installed via `sys.addaudithook`, cannot be removed or disabled for process lifetime.
    """
    if event in BLOCKED_AUDIT_EXACT or event.startswith(BLOCKED_AUDIT_PREFIXES):
        raise SecurityPolicyError(f"Runtime audit blocked forbidden operation: {event}")


def _apply_posix_rlimits(cpu_seconds: int) -> None:
    """Apply safe CPU and file-size POSIX resource limits without breaking OpenBLAS mmap."""
    try:
        import resource
    except ImportError:
        return

    max_cpu = max(2, int(cpu_seconds))
    try:
        _, hard_cpu = resource.getrlimit(resource.RLIMIT_CPU)
        if hard_cpu == resource.RLIM_INFINITY or hard_cpu < 0:
            resource.setrlimit(resource.RLIMIT_CPU, (max_cpu, max_cpu + 2))
        else:
            soft_target = min(max_cpu, hard_cpu)
            hard_target = min(max_cpu + 2, hard_cpu)
            resource.setrlimit(resource.RLIMIT_CPU, (soft_target, hard_target))
    except (ValueError, OSError):
        pass

    max_fsize = 200 * 1024 * 1024  # 200 MiB
    try:
        _, hard_fsize = resource.getrlimit(resource.RLIMIT_FSIZE)
        if hard_fsize == resource.RLIM_INFINITY or hard_fsize < 0:
            resource.setrlimit(resource.RLIMIT_FSIZE, (max_fsize, max_fsize))
        else:
            clamped = min(max_fsize, hard_fsize)
            resource.setrlimit(resource.RLIMIT_FSIZE, (clamped, clamped))
    except (ValueError, OSError):
        pass


def _safe_import(
    name: str,
    globals_dict: Any = None,
    locals_dict: Any = None,
    fromlist: Any = (),
    level: int = 0,
) -> Any:
    if level != 0:
        raise SecurityPolicyError("Relative imports are not permitted in transformation scripts")
    exact_name = (name or "").strip()
    if exact_name not in ALLOWED_EXACT_MODULES:
        raise SecurityPolicyError(f"Import of module '{name}' is not permitted")
    for item in fromlist or ():
        if isinstance(item, str):
            if item.startswith("__") or item in FORBIDDEN_IMPORT_ATTRIBUTES:
                raise SecurityPolicyError(f"Import of '{item}' from '{exact_name}' is not permitted")
    return _real_builtins.__import__(exact_name, globals_dict, locals_dict, fromlist, level)


def _build_restricted_builtins() -> Dict[str, Any]:
    safe_dict: Dict[str, Any] = {}
    for name in SAFE_BUILTIN_NAMES:
        if hasattr(_real_builtins, name):
            safe_dict[name] = getattr(_real_builtins, name)
    safe_dict["__import__"] = _safe_import
    return safe_dict


def _warmup_serialization_engines() -> None:
    """Trigger lazy pandas/pyarrow/csv codepaths in-memory prior to arming `sys.addaudithook`."""
    sample = pd.DataFrame({"_i": [1], "_f": [1.5], "_s": ["syn"], "_b": [True]})
    parquet_buf = io.BytesIO()
    sample.to_parquet(parquet_buf, index=False)
    csv_buf = io.BytesIO()
    sample.to_csv(csv_buf, index=False)


def _make_fd_writer(result_path: Path) -> Callable[[Dict[str, Any]], None]:
    """
    Pre-open result file descriptor before arming `sys.addaudithook` and bind low-level
    `os.write`/`os.close` inside a closure inaccessible to user code.
    """
    fd = _runner_os.open(
        str(result_path),
        _runner_os.O_WRONLY | _runner_os.O_CREAT | _runner_os.O_TRUNC,
        0o600,
    )
    os_write = _runner_os.write
    os_close = _runner_os.close
    json_dumps = json.dumps
    closed = False

    def write_once(payload: Dict[str, Any]) -> None:
        nonlocal closed
        if closed:
            return
        closed = True
        try:
            encoded = json_dumps(payload, ensure_ascii=False).encode("utf-8")
            view = memoryview(encoded)
            total = 0
            while total < len(encoded):
                written = os_write(fd, view[total:])
                if written <= 0:
                    break
                total += written
        finally:
            os_close(fd)

    return write_once


def main() -> int:
    global _runner_os
    if len(sys.argv) < 5:
        return 2

    code_path = Path(sys.argv[1])
    input_path = Path(sys.argv[2])
    result_path = Path(sys.argv[3])
    cpu_seconds = int(float(sys.argv[4]))

    runner_pid = _runner_os.getpid()
    _apply_posix_rlimits(cpu_seconds)

    # Pre-open output descriptor before arming the audit hook
    emit_result = _make_fd_writer(result_path)

    try:
        # Read input DataFrame and user source code BEFORE arming audit hook
        if input_path.suffix.lower() == ".parquet":
            input_df = pd.read_parquet(input_path)
        else:
            input_df = pd.read_csv(input_path)
        input_rows = len(input_df)

        code = code_path.read_text(encoding="utf-8")
        compiled = compile(code, "<icde_transform_script>", "exec")
        _warmup_serialization_engines()
    except SyntaxError as exc:
        emit_result({"success": False, "error": f"SyntaxError: {exc}"})
        return 0
    except Exception as exc:
        emit_result({"success": False, "error": f"{type(exc).__name__}: {exc}"})
        return 0

    # Scrub module-level os reference and permanently arm CPython PEP 578 audit hook
    _runner_os = None  # type: ignore[assignment]
    sys.addaudithook(_audit_guard)

    try:
        restricted_builtins = _build_restricted_builtins()
        namespace: Dict[str, Any] = {
            "__builtins__": restricted_builtins,
            "__name__": "__icde_script__",
            "pd": pd,
            "pandas": pd,
            "np": np,
            "numpy": np,
        }
        exec(compiled, namespace)  # noqa: S102

        transform_fn = namespace.get("transform")
        if not callable(transform_fn):
            emit_result(
                {
                    "success": False,
                    "error": "Script must define a 'transform(df)' function",
                }
            )
            return 0

        output_df = transform_fn(input_df)
        if not isinstance(output_df, pd.DataFrame):
            emit_result(
                {
                    "success": False,
                    "error": f"transform() must return a DataFrame, got {type(output_df).__name__}",
                }
            )
            return 0

        output_format = "parquet"
        buf = io.BytesIO()
        try:
            output_df.to_parquet(buf, index=False)
        except Exception:
            output_format = "csv"
            buf = io.BytesIO()
            output_df.to_csv(buf, index=False)

        data_b64 = base64.b64encode(buf.getvalue()).decode("ascii")
        emit_result(
            {
                "success": True,
                "runner_pid": runner_pid,
                "input_rows": input_rows,
                "output_rows": len(output_df),
                "format": output_format,
                "data_b64": data_b64,
            }
        )
        return 0

    except SecurityPolicyError as exc:
        emit_result({"success": False, "error": f"SecurityPolicyError: {exc}"})
        return 0
    except SyntaxError as exc:
        emit_result({"success": False, "error": f"SyntaxError: {exc}"})
        return 0
    except KeyError as exc:
        emit_result({"success": False, "error": f"KeyError: Column {exc} not found in dataset"})
        return 0
    except Exception as exc:
        emit_result({"success": False, "error": f"{type(exc).__name__}: {exc}"})
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
