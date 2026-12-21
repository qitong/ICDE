"""
Zero-execution Python AST static contract extractor for `PIS-C23`.

This module inspects script source with the standard-library `ast.parse` only.
It never imports, compiles for execution, or evaluates researcher code.
"""

from __future__ import annotations

import ast
import json
import re
from typing import Any, Dict, List, Optional, Sequence, Tuple

_DEFAULT_REPR_LIMIT = 120
_JSON_SAFE_DEFAULT_LIMIT = 240
_PREFERRED_FALLBACK_NAMES = ("transform", "main", "run")
_UNSUPPORTED_JSON = object()


def inspect_script_source(source: str, script_name: str) -> Dict[str, Any]:
    """
    Parse `source` with `ast.parse(..., mode="exec")` and extract a static contract.

    Returns a structured payload suitable for HTTP 200 responses, including
    `syntax_error` diagnostics. Never executes the supplied source.
    """
    return sanitize_json_payload(_inspect_script_source(source, script_name))


def sanitize_json_payload(value: Any) -> Any:
    """Escape every outbound string so the inspection response is UTF-8/JSON safe."""
    if isinstance(value, str):
        return _escape_non_utf8_text(value)
    if isinstance(value, list):
        return [sanitize_json_payload(item) for item in value]
    if isinstance(value, tuple):
        return [sanitize_json_payload(item) for item in value]
    if isinstance(value, dict):
        sanitized: Dict[Any, Any] = {}
        for key, item in value.items():
            safe_key = _escape_non_utf8_text(key) if isinstance(key, str) else key
            sanitized[safe_key] = sanitize_json_payload(item)
        return sanitized
    return value


def _escape_non_utf8_text(value: str) -> str:
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        return value.encode("utf-8", "backslashreplace").decode("utf-8")
    return value


def _inspect_script_source(source: str, script_name: str) -> Dict[str, Any]:
    text = source if isinstance(source, str) else ""
    if "\x00" in text:
        return _syntax_error_payload(
            _nul_diagnostic(text, "source code string cannot contain null bytes"),
            text,
        )
    try:
        tree = ast.parse(text, mode="exec")
    except SyntaxError as exc:
        if "\x00" in text or not exc.lineno:
            return _syntax_error_payload(
                _value_error_diagnostic(ValueError(exc.msg or str(exc)), text),
                text,
            )
        return _syntax_error_payload(exc, text)
    except ValueError as exc:
        return _syntax_error_payload(_value_error_diagnostic(exc, text), text)

    module_doc = ast.get_docstring(tree) or ""
    functions = [
        node
        for node in tree.body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
    ]
    live_functions = _live_top_level_functions(tree)
    if _entry_name_is_rebound(functions, live_functions, script_name):
        summary = _first_paragraph(module_doc)
        return {
            "parse_status": "no_entry_function",
            "syntax_error": None,
            "entry_function": None,
            "entry_function_signature": None,
            "is_async_entry": False,
            "parameters": [],
            "returns": None,
            "summary": summary,
            "module_docstring": module_doc,
            "proposed_parameters_schema": None,
            "proposed_returns_schema": None,
            "proposed_description": summary or None,
        }
    entry = _select_entry_function(live_functions, script_name)
    if entry is None:
        summary = _first_paragraph(module_doc)
        return {
            "parse_status": "no_entry_function",
            "syntax_error": None,
            "entry_function": None,
            "entry_function_signature": None,
            "is_async_entry": False,
            "parameters": [],
            "returns": None,
            "summary": summary,
            "module_docstring": module_doc,
            "proposed_parameters_schema": None,
            "proposed_returns_schema": None,
            "proposed_description": summary or None,
        }

    fn_doc = ast.get_docstring(entry) or ""
    param_docs, return_doc = _parse_docstring_contracts(fn_doc)
    parameters = _extract_parameters(entry, param_docs)
    returns = _extract_returns(entry, return_doc)
    summary = _first_paragraph(fn_doc) or _first_paragraph(module_doc)
    return {
        "parse_status": "ok",
        "syntax_error": None,
        "entry_function": entry.name,
        "entry_function_signature": _format_signature(entry),
        "is_async_entry": isinstance(entry, ast.AsyncFunctionDef),
        "parameters": parameters,
        "returns": returns,
        "summary": summary,
        "module_docstring": module_doc,
        "proposed_parameters_schema": _build_parameters_schema(parameters),
        "proposed_returns_schema": {
            "type": returns["return_annotation"],
            "description": returns["description"] or summary or returns["return_annotation"],
        },
        "proposed_description": summary or None,
    }


def _syntax_error_payload(exc: SyntaxError, source: str) -> Dict[str, Any]:
    lineno = int(exc.lineno or 1)
    offset = int(exc.offset or 1)
    snippet = exc.text
    if snippet is None:
        lines = source.splitlines()
        snippet = lines[lineno - 1] if 1 <= lineno <= len(lines) else ""
    return {
        "parse_status": "syntax_error",
        "syntax_error": {
            "message": exc.msg or str(exc) or "SyntaxError",
            "lineno": lineno,
            "offset": offset,
            "text": (snippet or "").rstrip("\n"),
        },
        "entry_function": None,
        "entry_function_signature": None,
        "is_async_entry": False,
        "parameters": [],
        "returns": None,
        "summary": "",
        "module_docstring": "",
        "proposed_parameters_schema": None,
        "proposed_returns_schema": None,
        "proposed_description": None,
    }


def _source_line_location(source: str, index: int) -> Tuple[int, int, str]:
    """Return 1-based line/column and the current line for any universal newline."""
    lineno = 1
    line_start = 0
    cursor = 0
    limit = max(index, 0)
    while cursor < limit and cursor < len(source):
        char = source[cursor]
        if char == "\r":
            lineno += 1
            cursor += 2 if cursor + 1 < len(source) and source[cursor + 1] == "\n" else 1
            line_start = cursor
            continue
        if char == "\n":
            lineno += 1
            cursor += 1
            line_start = cursor
            continue
        cursor += 1
    line_end = line_start
    while line_end < len(source) and source[line_end] not in "\r\n":
        line_end += 1
    offset = (index - line_start + 1) if index >= 0 else 1
    return lineno, offset, source[line_start:line_end]


def _nul_diagnostic(source: str, message: str) -> SyntaxError:
    fake = SyntaxError(message)
    nul_at = source.find("\x00")
    lineno, offset, text = _source_line_location(source, nul_at)
    fake.lineno = lineno
    fake.offset = offset
    fake.text = text
    fake.msg = message
    return fake


def _value_error_diagnostic(exc: ValueError, source: str) -> SyntaxError:
    message = str(exc) or "source could not be parsed"
    if "\x00" in source:
        return _nul_diagnostic(source, message)
    fake = SyntaxError(message)
    fake.lineno = 1
    fake.offset = 1
    fake.text = source.splitlines()[0] if source.splitlines() else ""
    fake.msg = message
    return fake


def _stored_names(node: ast.AST) -> List[str]:
    """Collect names bound in the current module scope, ignoring nested local scopes."""
    names: List[str] = []

    def visit(current: ast.AST) -> None:
        if isinstance(current, (ast.FunctionDef, ast.AsyncFunctionDef)):
            names.append(current.name)
            for expr in _function_definition_time_nodes(current):
                visit(expr)
            return
        if isinstance(current, ast.ClassDef):
            names.append(current.name)
            for decorator in current.decorator_list:
                visit(decorator)
            for base in current.bases:
                visit(base)
            for keyword in current.keywords:
                visit(keyword)
            return
        if isinstance(current, ast.Lambda):
            for default in list(current.args.defaults) + [
                item for item in current.args.kw_defaults if item is not None
            ]:
                visit(default)
            return
        if isinstance(current, (ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)):
            for generator in current.generators:
                visit(generator.iter)
            return
        if isinstance(current, ast.Name) and isinstance(current.ctx, ast.Store):
            names.append(current.id)
        elif isinstance(current, ast.alias):
            bound = current.asname or current.name.split(".", 1)[0]
            if bound and bound != "*":
                names.append(bound)
        elif isinstance(current, ast.ExceptHandler) and current.name:
            names.append(current.name)
        for child in ast.iter_child_nodes(current):
            visit(child)

    visit(node)
    return names


def _function_definition_time_nodes(node: ast.AST) -> List[ast.AST]:
    """Expressions CPython evaluates while defining a function, without executing the body."""
    if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
        return []
    collected: List[ast.AST] = list(node.decorator_list)
    collected.extend(node.args.defaults)
    collected.extend(default for default in node.args.kw_defaults if default is not None)
    annotated_args = [
        *node.args.posonlyargs,
        *node.args.args,
        *node.args.kwonlyargs,
    ]
    if node.args.vararg is not None:
        annotated_args.append(node.args.vararg)
    if node.args.kwarg is not None:
        annotated_args.append(node.args.kwarg)
    for arg in annotated_args:
        if arg.annotation is not None:
            collected.append(arg.annotation)
    if node.returns is not None:
        collected.append(node.returns)
    return collected


def _live_top_level_functions(tree: ast.AST) -> List[ast.AST]:
    live: Dict[str, ast.AST] = {}
    body = getattr(tree, "body", [])
    for node in body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            for expr in _function_definition_time_nodes(node):
                for name in _stored_names(expr):
                    live.pop(name, None)
            live[node.name] = node
            continue
        for name in _stored_names(node):
            live.pop(name, None)
    return list(live.values())


def _entry_name_is_rebound(
    declared: Sequence[ast.AST],
    live: Sequence[ast.AST],
    script_name: str,
) -> bool:
    wanted = (script_name or "").strip()
    if not wanted:
        return False
    declared_names = {
        node.name
        for node in declared
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
    }
    live_names = {
        node.name
        for node in live
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
    }
    return wanted in declared_names and wanted not in live_names


def _select_entry_function(
    functions: Sequence[ast.AST],
    script_name: str,
) -> Optional[ast.AST]:
    typed = [
        node
        for node in functions
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
    ]
    if not typed:
        return None
    by_name = {node.name: node for node in typed}
    wanted = (script_name or "").strip()
    if wanted and wanted in by_name:
        return by_name[wanted]
    for fallback in _PREFERRED_FALLBACK_NAMES:
        if fallback in by_name:
            return by_name[fallback]
    for node in typed:
        if not node.name.startswith("_"):
            return node
    return typed[0]


def _extract_parameters(
    fn: ast.AST,
    param_docs: Dict[str, str],
) -> List[Dict[str, Any]]:
    assert isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef))
    args = fn.args
    collected: List[Tuple[ast.arg, str, Optional[ast.AST]]] = []

    posonly = list(args.posonlyargs)
    regular = list(args.args)
    positional = posonly + regular
    defaults = list(args.defaults)
    default_offset = len(positional) - len(defaults)

    for index, arg in enumerate(posonly):
        default_node = defaults[index - default_offset] if index >= default_offset else None
        collected.append((arg, "positional_only", default_node))
    for index, arg in enumerate(regular):
        abs_index = len(posonly) + index
        default_node = (
            defaults[abs_index - default_offset] if abs_index >= default_offset else None
        )
        collected.append((arg, "positional_or_keyword", default_node))
    if args.vararg is not None:
        collected.append((args.vararg, "var_positional", None))
    for arg, default_node in zip(args.kwonlyargs, args.kw_defaults):
        collected.append((arg, "keyword_only", default_node))
    if args.kwarg is not None:
        collected.append((args.kwarg, "var_keyword", None))

    parameters: List[Dict[str, Any]] = []
    for arg, kind, default_node in collected:
        annotation = _unparse_or_any(arg.annotation)
        variadic = kind in ("var_positional", "var_keyword")
        has_default = default_node is not None
        default_repr = None
        default_value: Any = None
        if has_default:
            default_repr, default_value = _safe_default_repr(default_node)
        display_name = arg.arg
        if kind == "var_positional":
            display_name = f"*{arg.arg}"
        elif kind == "var_keyword":
            display_name = f"**{arg.arg}"
        parameters.append(
            {
                "name": arg.arg,
                "display_name": display_name,
                "kind": kind,
                "type_annotation": annotation,
                "required": (not has_default) and (not variadic),
                "default_repr": default_repr,
                "default_value": default_value,
                "description": param_docs.get(arg.arg, ""),
            }
        )
    return parameters


def _extract_returns(fn: ast.AST, return_doc: str) -> Dict[str, Any]:
    assert isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef))
    return {
        "return_annotation": _unparse_or_any(fn.returns),
        "description": return_doc or "",
    }


def _unparse_or_any(node: Optional[ast.AST]) -> str:
    if node is None:
        return "Any"
    try:
        rendered = ast.unparse(node).strip()
    except Exception:
        return "Any"
    return rendered or "Any"


def _is_json_safe_text(value: str) -> bool:
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


def _json_safe_literal_from_ast(node: ast.AST) -> Any:
    """Convert a default AST node into a JSON-safe value without evaluating code."""
    if isinstance(node, ast.Constant):
        value = node.value
        if value is None or isinstance(value, (bool, int)):
            return value
        if isinstance(value, str):
            return value if _is_json_safe_text(value) else _UNSUPPORTED_JSON
        if isinstance(value, float) and value == value and value not in (float("inf"), float("-inf")):
            return value
        return _UNSUPPORTED_JSON
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.UAdd, ast.USub)):
        inner = _json_safe_literal_from_ast(node.operand)
        if inner is _UNSUPPORTED_JSON or not isinstance(inner, (int, float)) or isinstance(inner, bool):
            return _UNSUPPORTED_JSON
        return inner if isinstance(node.op, ast.UAdd) else -inner
    if isinstance(node, (ast.List, ast.Tuple)):
        items: List[Any] = []
        for elt in node.elts:
            converted = _json_safe_literal_from_ast(elt)
            if converted is _UNSUPPORTED_JSON:
                return _UNSUPPORTED_JSON
            items.append(converted)
        return items
    if isinstance(node, ast.Dict):
        converted_dict: Dict[str, Any] = {}
        for key_node, value_node in zip(node.keys, node.values):
            if key_node is None:
                return _UNSUPPORTED_JSON
            key = _json_safe_literal_from_ast(key_node)
            value = _json_safe_literal_from_ast(value_node)
            if key is _UNSUPPORTED_JSON or value is _UNSUPPORTED_JSON:
                return _UNSUPPORTED_JSON
            if not isinstance(key, (str, int, float, bool)) or key is None:
                return _UNSUPPORTED_JSON
            if isinstance(key, str) and not _is_json_safe_text(key):
                return _UNSUPPORTED_JSON
            converted_dict[key if isinstance(key, str) else str(key)] = value
        return converted_dict
    return _UNSUPPORTED_JSON


def _safe_default_repr(node: ast.AST) -> Tuple[str, Any]:
    try:
        rendered = ast.unparse(node)
    except Exception:
        rendered = "<unparsed>"
    rendered = rendered.strip() or "<unparsed>"
    json_value = _json_safe_literal_from_ast(node)
    if json_value is not _UNSUPPORTED_JSON:
        try:
            dumped = json.dumps(json_value, ensure_ascii=False)
            dumped.encode("utf-8")
        except (TypeError, UnicodeEncodeError, ValueError):
            json_value = _UNSUPPORTED_JSON
        else:
            if len(dumped) > _JSON_SAFE_DEFAULT_LIMIT:
                json_value = _UNSUPPORTED_JSON
    if len(rendered) > _DEFAULT_REPR_LIMIT:
        rendered = rendered[: _DEFAULT_REPR_LIMIT - 3] + "..."
        json_value = _UNSUPPORTED_JSON
    if json_value is _UNSUPPORTED_JSON:
        return rendered, None
    return rendered, json_value


def _format_signature(fn: ast.AST) -> str:
    assert isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef))
    prefix = "async def" if isinstance(fn, ast.AsyncFunctionDef) else "def"
    try:
        args_src = ast.unparse(fn.args)
    except Exception:
        args_src = "..."
    returns = _unparse_or_any(fn.returns)
    if fn.returns is None:
        return f"{prefix} {fn.name}({args_src})"
    return f"{prefix} {fn.name}({args_src}) -> {returns}"


def _build_parameters_schema(parameters: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
    properties: Dict[str, Any] = {}
    required: List[str] = []
    for item in parameters:
        name = str(item["name"])
        prop: Dict[str, Any] = {
            "type": item["type_annotation"],
            "description": item.get("description") or "",
        }
        if item.get("default_repr") is not None:
            if item.get("default_value") is not None or item.get("default_repr") == "None":
                prop["default"] = item.get("default_value")
            else:
                prop["default"] = item.get("default_repr")
        properties[name] = prop
        if item.get("required"):
            required.append(name)
    return {"type": "object", "properties": properties, "required": required}


def _first_paragraph(doc: str) -> str:
    cleaned = (doc or "").strip()
    if not cleaned:
        return ""
    paragraph = cleaned.split("\n\n", 1)[0]
    return " ".join(line.strip() for line in paragraph.splitlines() if line.strip())


def _parse_docstring_contracts(doc: str) -> Tuple[Dict[str, str], str]:
    text = doc or ""
    param_docs: Dict[str, str] = {}
    return_doc = ""

    param_docs.update(_parse_sphinx_params(text))
    google_params, google_returns = _parse_google_sections(text)
    for key, value in google_params.items():
        param_docs.setdefault(key, value)
    numpy_params, numpy_returns = _parse_numpy_sections(text)
    for key, value in numpy_params.items():
        param_docs.setdefault(key, value)
    simple_params = _parse_simple_param_lines(text)
    for key, value in simple_params.items():
        param_docs.setdefault(key, value)

    return_doc = (
        google_returns
        or numpy_returns
        or _parse_sphinx_returns(text)
        or ""
    )
    return param_docs, return_doc


def _parse_sphinx_params(text: str) -> Dict[str, str]:
    found: Dict[str, str] = {}
    pattern = re.compile(
        r"^[ \t]*:param(?:[ \t]+\w+)?[ \t]+(\*{0,2}\w+)[ \t]*:[ \t]*(.*)$",
        re.MULTILINE,
    )
    for match in pattern.finditer(text):
        name = match.group(1).lstrip("*")
        found[name] = match.group(2).strip()
    return found


def _parse_sphinx_returns(text: str) -> str:
    returns_match = re.search(r"^[ \t]*:returns?:[ \t]*(.*)$", text, re.MULTILINE)
    rtype_match = re.search(r"^[ \t]*:rtype:[ \t]*(.*)$", text, re.MULTILINE)
    parts = []
    if returns_match and returns_match.group(1).strip():
        parts.append(returns_match.group(1).strip())
    if rtype_match and rtype_match.group(1).strip():
        parts.append(rtype_match.group(1).strip())
    return " ".join(parts).strip()


def _parse_google_sections(text: str) -> Tuple[Dict[str, str], str]:
    params: Dict[str, str] = {}
    returns = ""
    section = None
    current_name: Optional[str] = None
    current_lines: List[str] = []

    def flush() -> None:
        nonlocal current_name, current_lines, returns
        body = " ".join(part.strip() for part in current_lines if part.strip()).strip()
        if section in ("args", "parameters") and current_name:
            params[current_name] = body
        elif section == "returns" and body:
            returns = body if not returns else f"{returns} {body}".strip()
        current_name = None
        current_lines = []

    for raw_line in text.splitlines():
        header = raw_line.strip().rstrip(":")
        lowered = header.lower()
        if raw_line.strip().endswith(":") and lowered in {
            "args",
            "arguments",
            "parameters",
            "params",
            "returns",
            "return",
            "yields",
        }:
            flush()
            if lowered in {"args", "arguments", "parameters", "params"}:
                section = "args"
            elif lowered in {"returns", "return", "yields"}:
                section = "returns"
            else:
                section = None
            continue
        if section is None:
            continue
        if raw_line.strip() and not raw_line.startswith((" ", "\t")) and raw_line.strip().endswith(":"):
            flush()
            section = None
            continue
        if section == "args":
            match = re.match(r"^[ \t]+(\*{0,2}\w+)(?:[ \t]*\([^)]*\))?[ \t]*:[ \t]*(.*)$", raw_line)
            if match:
                flush()
                current_name = match.group(1).lstrip("*")
                current_lines = [match.group(2)]
            elif current_name and (raw_line.startswith((" ", "\t")) or not raw_line.strip()):
                current_lines.append(raw_line)
            elif not raw_line.strip():
                continue
            else:
                flush()
                section = None
        elif section == "returns":
            if raw_line.startswith((" ", "\t")) or not raw_line.strip():
                current_lines.append(raw_line)
            else:
                flush()
                section = None
    flush()
    return params, returns


def _parse_numpy_sections(text: str) -> Tuple[Dict[str, str], str]:
    params: Dict[str, str] = {}
    returns = ""
    lines = text.splitlines()
    index = 0
    while index < len(lines):
        header = lines[index].strip()
        underline = lines[index + 1].strip() if index + 1 < len(lines) else ""
        if header in {"Parameters", "Returns"} and set(underline) <= {"-"} and len(underline) >= 3:
            section = header
            index += 2
            current_name: Optional[str] = None
            current_lines: List[str] = []

            def flush_numpy() -> None:
                nonlocal current_name, current_lines, returns
                body = " ".join(part.strip() for part in current_lines if part.strip()).strip()
                if section == "Parameters" and current_name:
                    params[current_name] = body
                elif section == "Returns" and body:
                    returns = body if not returns else f"{returns} {body}".strip()
                current_name = None
                current_lines = []

            while index < len(lines):
                line = lines[index]
                next_header = line.strip()
                next_underline = lines[index + 1].strip() if index + 1 < len(lines) else ""
                if next_header and set(next_underline) <= {"-"} and len(next_underline) >= 3:
                    break
                if section == "Parameters":
                    match = re.match(
                        r"^(\*{0,2}\w+)(?:[ \t]*:[ \t]*.*)?$",
                        line.strip(),
                    )
                    if match and not line.startswith((" ", "\t")):
                        flush_numpy()
                        current_name = match.group(1).lstrip("*")
                    elif current_name:
                        current_lines.append(line)
                else:
                    current_lines.append(line)
                index += 1
            flush_numpy()
            continue
        index += 1
    return params, returns


def _parse_simple_param_lines(text: str) -> Dict[str, str]:
    found: Dict[str, str] = {}
    skip_headers = {
        "args",
        "arguments",
        "parameters",
        "params",
        "returns",
        "return",
        "yields",
        "raises",
        "examples",
        "notes",
    }
    for raw_line in text.splitlines():
        match = re.match(r"^[ \t]*(\*{0,2}[A-Za-z_]\w*)[ \t]*:[ \t]+(.+)$", raw_line)
        if not match:
            continue
        name = match.group(1).lstrip("*")
        if name.lower() in skip_headers:
            continue
        found.setdefault(name, match.group(2).strip())
    return found
