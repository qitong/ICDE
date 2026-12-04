"""
Standalone isolated child runner for `ScriptExecutor`.

Invoked via `python -I _script_runner.py <code_path> <input_path> <output_path> <result_json_path> <cpu_seconds>`
with a scrubbed minimal environment inside an ephemeral `TemporaryDirectory`.
"""

from __future__ import annotations

import builtins as _real_builtins
import json
import os as _runner_os
import sys
from pathlib import Path
from typing import Any, Dict

import numpy as np
import pandas as pd

_RUNNER_PID = _runner_os.getpid()

ALLOWED_IMPORT_ROOTS = frozenset(
    {
        "pandas",
        "numpy",
        "math",
        "statistics",
        "datetime",
        "re",
        "decimal",
        "collections",
        "itertools",
        "functools",
        "typing",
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
    """Raised when script code attempts a forbidden import or runtime escape."""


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
    root_module = (name or "").split(".")[0]
    if root_module not in ALLOWED_IMPORT_ROOTS:
        raise SecurityPolicyError(f"Import of module '{name}' is not permitted")
    for item in fromlist or ():
        if isinstance(item, str) and item.startswith("__"):
            raise SecurityPolicyError(f"Import of dunder attribute '{item}' is not permitted")
    return _real_builtins.__import__(name, globals_dict, locals_dict, fromlist, level)


def _build_restricted_builtins() -> Dict[str, Any]:
    safe_dict: Dict[str, Any] = {}
    for name in SAFE_BUILTIN_NAMES:
        if hasattr(_real_builtins, name):
            safe_dict[name] = getattr(_real_builtins, name)
    safe_dict["__import__"] = _safe_import
    return safe_dict


def _write_result(result_path: Path, payload: Dict[str, Any]) -> None:
    result_path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")


def main() -> int:
    if len(sys.argv) < 6:
        return 2

    code_path = Path(sys.argv[1])
    input_path = Path(sys.argv[2])
    output_path = Path(sys.argv[3])
    result_path = Path(sys.argv[4])
    cpu_seconds = int(float(sys.argv[5]))

    _apply_posix_rlimits(cpu_seconds)

    try:
        if input_path.suffix.lower() == ".parquet":
            input_df = pd.read_parquet(input_path)
        else:
            input_df = pd.read_csv(input_path)
        input_rows = len(input_df)

        code = code_path.read_text(encoding="utf-8")
        compiled = compile(code, "<icde_transform_script>", "exec")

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
            _write_result(
                result_path,
                {
                    "success": False,
                    "error": "Script must define a 'transform(df)' function",
                },
            )
            return 0

        output_df = transform_fn(input_df)
        if not isinstance(output_df, pd.DataFrame):
            _write_result(
                result_path,
                {
                    "success": False,
                    "error": f"transform() must return a DataFrame, got {type(output_df).__name__}",
                },
            )
            return 0

        output_format = "parquet"
        try:
            output_df.to_parquet(output_path, index=False)
        except Exception:
            output_format = "csv"
            output_df.to_csv(output_path, index=False)

        _write_result(
            result_path,
            {
                "success": True,
                "runner_pid": _RUNNER_PID,
                "input_rows": input_rows,
                "output_rows": len(output_df),
                "format": output_format,
            },
        )
        return 0

    except SecurityPolicyError as exc:
        _write_result(
            result_path,
            {"success": False, "error": f"SecurityPolicyError: {exc}"},
        )
        return 0
    except SyntaxError as exc:
        _write_result(
            result_path,
            {"success": False, "error": f"SyntaxError: {exc}"},
        )
        return 0
    except KeyError as exc:
        _write_result(
            result_path,
            {"success": False, "error": f"KeyError: Column {exc} not found in dataset"},
        )
        return 0
    except Exception as exc:
        _write_result(
            result_path,
            {"success": False, "error": f"{type(exc).__name__}: {exc}"},
        )
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
