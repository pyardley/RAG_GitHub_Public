"""APIs an application supports, and APIs it calls.

A supported API is a route under ``api`` or a route declared as JSON. HTML form
steps stay on the flow chart. A used API is an HTTP call in ``app/``. The
request fields are the ones the code puts in the body, the query, or the form,
followed one step to the method that builds them.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlparse

_VERBS = {"get", "post", "put", "patch", "delete"}
_ROUTE = re.compile(
    r"^(?P<verb>get|post|put|patch|delete)\s+"
    r"(?:(?P<quote>['\"])(?P<path>.*?)(?P=quote)|:(?P<symbol>\w+))\s*(?P<rest>.*)$",
    re.IGNORECASE,
)
_TARGET = re.compile(r"(?:=>|to:)\s*['\"]([^'\"]+)['\"]")
_JSON_FORMAT = re.compile(r"format:\s*:json|format:\s*['\"]json['\"]")
_NAMESPACE = re.compile(r"^(?:namespace|scope)\b(.*)$")
_SCOPE_STRING = re.compile(r"^scope\s+['\"]([^'\"]+)['\"]")
_DEF = re.compile(r"^def\s+(?:self\.)?(?P<name>\w+)")
_CLASS = re.compile(r"^class\s+(\w+)")
_CONST = re.compile(r"^([A-Z][A-Z0-9_]*)\s*=\s*(.+)$")
_HTTP_NEW = re.compile(r"Net::HTTP::(Get|Post|Put|Patch|Delete)\.new\(\s*([^,\n)]+)")
_FARADAY = re.compile(r"Faraday\.(get|post|put|patch|delete)\(\s*([^,\n)]+)")
_CONNECTION = re.compile(r"\b(?:connection|faraday)\.(get|post|put|patch|delete)!?\(\s*([^,\n)]+)")
_REQUIRE = re.compile(r"params\.require\(\s*:(\w+)\s*\)")
_POSTED = re.compile(r"(?:set_form_data|\.body|\.params|\.query)\s*(?:=|\()\s*")
_RESPONSE_KEY = re.compile(r"(?:\[['\"](\w+)['\"]\]|\.fetch\(\s*['\"](\w+)['\"]|\.dig\(\s*['\"](\w+)['\"])")
_CALL = re.compile(r"(?<![\w:.])([a-z_]\w*)\s*(?:\(|\.)")
_MAX_FILE = 500_000


@dataclass
class _Method:
    name: str
    class_name: str
    path: str
    line: int
    params: list[str]
    body: str


@dataclass
class _File:
    path: str
    methods: dict[str, _Method] = field(default_factory=dict)
    constants: dict[str, str] = field(default_factory=dict)
    text: str = ""


def supported_apis(root: Path, name: str | None = None) -> dict:
    """Routes this checkout serves as an API. ``name`` keeps the matches and describes them."""
    apis = _supported(root)
    return _finish(
        apis,
        name,
        "APIs this application supports. A route counts when its path is under api or it is declared as JSON. HTML form steps are left out.",
        _stored_calls(root),
    )


def used_apis(root: Path, name: str | None = None) -> dict:
    """HTTP calls this checkout makes. ``name`` keeps the matches and describes them."""
    apis = _used(root)
    return _finish(
        apis,
        name,
        "APIs this application calls. The request fields are the ones the code puts in the body, the query, or the form.",
        _stored_calls(root),
    )


def _finish(apis: list[dict], name: str | None, note: str, calls: list[dict] | None = None) -> dict:
    asked = " ".join((name or "").split())
    chosen = _match(apis, asked) if asked else list(apis)
    stored = list(calls or [])
    message = ""
    if asked and not chosen:
        key = _compact(asked)
        matched = [
            call for call in stored
            if key and (key in _compact(call["model"]) or key in _compact(call["table"]))
        ]
        if matched:
            stored = matched
        else:
            message = f"No API named {asked}."
            stored = []
    for item in chosen:
        item["summary"] = _summary(item.get("request") or [])
    return {
        "apis": chosen,
        "calls": stored,
        "detail": bool(asked and chosen),
        "note": note,
        "message": message,
        "count": len(apis),
    }


_REQUEST_KEYS = ("request_params", "request", "payload")
_WRITE = re.compile(r"\b([A-Z]\w+)\.(?:create!|create|new)\(")
_SKIP_CALLS = {
    "blank", "compact", "compact_blank", "create", "dig", "each", "freeze", "map",
    "new", "present", "record", "record_error", "render", "save", "strftime",
    "to_date", "to_s", "update",
}


def _stored_calls(root: Path) -> list[dict]:
    """Models that keep each API message, the JSON request fields, and the id that groups one check."""
    schema = _schema_columns(root / "db" / "schema.rb")
    files = _ruby_files(root / "app")
    found: dict[str, dict] = {}
    for item in files:
        for method in item.methods.values():
            for write in _log_writes(method, item.text):
                table = _model_table(write["model"], files)
                columns = schema.get(table) or {}
                if columns.get(write["request_column"]) not in {"json", "jsonb"}:
                    continue
                groups = [name for name in columns if name.endswith("_id")]
                named = _group_names(write["pairs"], set(groups))
                fields = _request_fields(write["value"], method, files)
                endpoint_column = _endpoint_column(write["pairs"], columns)
                current = found.get(write["model"])
                if current is None:
                    found[write["model"]] = {
                        "model": write["model"],
                        "table": table,
                        "request_column": write["request_column"],
                        "endpoint_column": endpoint_column,
                        "group": _chosen_group(named, groups),
                        "groups": groups,
                        "created_at": "created_at" in columns,
                        "fields": fields,
                        "file": item.path,
                        "line": write["line"],
                    }
                    continue
                current["fields"] = _dedupe_paths(current["fields"] + fields)
                if not current["group"]:
                    current["group"] = _chosen_group(named, groups)
                if not current["endpoint_column"]:
                    current["endpoint_column"] = endpoint_column
    calls = list(found.values())
    calls.sort(key=lambda call: call["model"])
    return calls


def _log_writes(method: _Method, text: str) -> list[dict]:
    writes: list[dict] = []
    for match in _WRITE.finditer(method.body):
        opened = method.body.find("(", match.end() - 1)
        if opened < 0:
            continue
        args = _balanced(method.body, opened)[1:-1]
        pairs = _hash_pairs(args)
        request = next(((key, value) for key, value in pairs if key in _REQUEST_KEYS), None)
        if request is None:
            continue
        writes.append({
            "model": match.group(1),
            "request_column": request[0],
            "value": request[1],
            "pairs": pairs,
            "line": _line_of(text, match.group(0), method.line),
        })
    return writes


def _request_fields(expr: str, method: _Method, files: list[_File]) -> list[dict]:
    found: list[dict] = []
    seen: set[tuple[str, str, str, str]] = set()

    def add(fields: list[dict], endpoint: str, prefix: tuple[str, ...] = ()) -> None:
        for field in fields:
            name = field.get("name") or ""
            if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name):
                continue
            path = prefix + (name,)
            children = field.get("children") or []
            if children:
                add(children, endpoint, path)
                continue
            found.append({"name": ".".join(path), "path": list(path), "endpoint": endpoint})

    def walk(expression: str, owner: _Method, depth: int, endpoint: str = "") -> None:
        expression = " ".join(expression.split())
        if not expression or depth > 8:
            return
        key = (owner.path, owner.name, expression, endpoint)
        if key in seen:
            return
        seen.add(key)

        def take(fields: list[dict], prefix: tuple[str, ...] = ()) -> None:
            add(fields, endpoint, prefix)

        _add_hashes(expression, take)
        if "{" not in expression and ":" in expression and "(" not in expression and ".create" not in expression and len(expression) < 240:
            add(_parse_fields(expression), endpoint)
        merged = expression.rfind(".merge(")
        if merged >= 0:
            inner = _balanced(expression, merged + len(".merge"))
            walk(inner[1:-1], owner, depth + 1, endpoint)
            walk(expression[:merged], owner, depth + 1, endpoint)
            return
        called = re.fullmatch(r"(.+)\.to_h", expression)
        if called:
            _walk_attribute(called.group(1), "to_h", owner, depth, endpoint)
            return
        attribute = re.fullmatch(r"(@?\w+)\.(\w+)", expression)
        if attribute:
            _walk_attribute(attribute.group(1), attribute.group(2), owner, depth, endpoint)
            return
        invocation = re.fullmatch(r"(\w+)(?:\((.*)\))?", expression)
        if invocation and invocation.group(1) not in _SKIP_CALLS:
            _walk_name(invocation.group(1), invocation.group(2), owner, depth, endpoint)
            return
        for name in re.findall(r"(?<![\w:.])([a-z_]\w*)\s*\(", expression):
            if name in _SKIP_CALLS:
                continue
            target = _find_method(name, owner, files)
            if target:
                walk(target.body, target, depth + 1, endpoint)

    def _walk_name(name: str, args: str | None, owner: _Method, depth: int, endpoint: str) -> None:
        if args is not None:
            target = _find_method(name, owner, files)
            if target:
                walk(target.body, target, depth + 1, endpoint)
            return
        if name in owner.params:
            _walk_callers(owner, owner.params.index(name), depth, endpoint)
            return
        assigned = _assignments(name, owner)
        if assigned:
            for value in assigned:
                walk(value, owner, depth + 1, endpoint)
            return
        payload = _block_payload(name, owner)
        if payload:
            walk(payload, owner, depth + 1, endpoint)
            return
        target = _find_method(name, owner, files)
        if target:
            walk(target.body, target, depth + 1, endpoint)

    def _walk_callers(owner: _Method, index: int, depth: int, endpoint: str) -> None:
        for caller, args in _caller_args(owner, files):
            if index >= len(args):
                continue
            named = endpoint or _literal_endpoint(args, index)
            walk(args[index], caller, depth + 1, named)

    def _walk_attribute(receiver: str, attr: str, owner: _Method, depth: int, endpoint: str) -> None:
        if attr == "request":
            payload = _request_payload(receiver, owner, files)
            if payload:
                for source_owner, source in payload:
                    walk(source, source_owner, depth + 1, endpoint)
                return
        class_name = _receiver_class(receiver, owner, files)
        if not class_name:
            return
        target = _find_method(attr, owner, files, class_name)
        if target:
            walk(target.body, target, depth + 1, endpoint)

    walk(expr, method, 0)
    return _dedupe_paths(found)


def _literal_endpoint(args: list[str], request_index: int) -> str:
    """A quoted name passed beside the request, such as ``'match_citizen'``."""
    for index, arg in enumerate(args):
        if index == request_index:
            continue
        named = re.fullmatch(r"['\"]([A-Za-z_][A-Za-z0-9_]*)['\"]", arg.strip())
        if named:
            return named.group(1)
    return ""


def _endpoint_column(pairs: list[tuple[str, str]], columns: dict[str, str]) -> str:
    if columns.get("endpoint_name") in {"string", "text"} and any(key == "endpoint_name" for key, _value in pairs):
        return "endpoint_name"
    return ""


def _add_hashes(expression: str, add) -> None:
    index = 0
    while index < len(expression):
        if expression[index] != "{":
            index += 1
            continue
        if expression[index:index + 2] == "{|" or (index and expression[index - 1] == "#"):
            index += 1
            continue
        inner = _balanced(expression, index)
        before = expression[:index]
        index += len(inner)
        if re.search(r"\.(?:create!?|new)\(\s*$", before):
            continue
        add(_parse_fields(inner[1:-1]))


def _request_payload(receiver: str, owner: _Method, files: list[_File]) -> list[tuple[_Method, str]]:
    """The hash passed into a wrapper whose ``.request`` is the stored payload."""
    payload = _block_payload(receiver.lstrip("@"), owner)
    if payload:
        return [(owner, payload)]
    bare = receiver.lstrip("@")
    if bare not in owner.params:
        return []
    index = owner.params.index(bare)
    found: list[tuple[_Method, str]] = []
    for caller, args in _caller_args(owner, files):
        if index >= len(args):
            continue
        argument = args[index].strip()
        block = _block_payload(argument, caller)
        if block:
            found.append((caller, block))
    return found


def _block_payload(name: str, method: _Method) -> str:
    for match in re.finditer(r"\.for\(\s*([^)]*?)\s*\)\.each(?:\s+do|\s*\{)\s*\|\s*([^|]+?)\s*\|", method.body, re.S):
        names = [part.strip().lstrip("*") for part in match.group(2).split(",")]
        if name in names:
            return " ".join(match.group(1).split())
    return ""


def _assignments(name: str, method: _Method) -> list[str]:
    return [match.group(1).strip() for match in re.finditer(rf"(?<![\w@.]){re.escape(name)}\s*=\s*([^\n]+)", method.body)]


def _caller_args(method: _Method, files: list[_File]) -> list[tuple[_Method, list[str]]]:
    found: list[tuple[_Method, list[str]]] = []
    for item in files:
        for caller in item.methods.values():
            if caller.path == method.path and caller.name == method.name:
                continue
            for args in _call_arguments(caller.body, method.name):
                found.append((caller, args))
    return found


def _find_method(name: str, owner: _Method, files: list[_File], class_name: str = "") -> _Method | None:
    same: list[_Method] = []
    other: list[_Method] = []
    owner_dir = str(Path(owner.path).parent)
    for item in files:
        for method in item.methods.values():
            if method.name != name:
                continue
            if class_name and method.class_name != class_name:
                continue
            if str(Path(method.path).parent) == owner_dir:
                same.append(method)
            else:
                other.append(method)
    if same:
        return same[0]
    return other[0] if other else None


def _receiver_class(receiver: str, owner: _Method, files: list[_File]) -> str:
    if re.fullmatch(r"[A-Z]\w*", receiver):
        return receiver
    if receiver.startswith("@"):
        pattern = re.compile(rf"{re.escape(receiver)}\s*=\s*([A-Z]\w+)\.new\b")
        for item in files:
            match = pattern.search(item.text)
            if match:
                return match.group(1)
        return ""
    method = _find_method(receiver, owner, files)
    if method is None:
        return ""
    match = re.search(r"\b([A-Z]\w+)\.new\b", method.body)
    return match.group(1) if match else ""


def _hash_pairs(source: str) -> list[tuple[str, str]]:
    pairs: list[tuple[str, str]] = []
    index = 0
    length = len(source)
    while index < length:
        index = _skip_field_gap(source, index)
        if index >= length:
            break
        name, next_index = _field_name(source, index)
        if not name:
            index += 1
            continue
        index = _skip_spaces(source, next_index)
        if index < length and source[index] == ":":
            index += 1
        elif source.startswith("=>", index):
            index += 2
        index = _skip_field_gap(source, index)
        start = index
        if index < length and source[index] in "{[(":
            inner = _balanced(source, index)
            index += len(inner)
        else:
            index = _skip_value(source, index)
        pairs.append((name, source[start:index].strip()))
    return pairs


def _group_names(pairs: list[tuple[str, str]], columns: set[str]) -> list[str]:
    names: list[str] = []
    for key, _value in pairs:
        if key.endswith("_id") and key in columns:
            names.append(key)
        elif f"{key}_id" in columns:
            names.append(f"{key}_id")
    return names


def _chosen_group(named: list[str], columns: list[str]) -> str:
    for name in named:
        if name in columns:
            return name
    if len(columns) == 1:
        return columns[0]
    return ""


def _dedupe_paths(fields: list[dict]) -> list[dict]:
    found: list[dict] = []
    seen: set[tuple[str, str]] = set()
    for field in fields:
        key = (field.get("endpoint") or "", field["name"])
        if key in seen:
            continue
        seen.add(key)
        found.append(field)
    found.sort(key=lambda field: (field.get("endpoint") or "", field["name"]))
    return found


def _schema_columns(path: Path) -> dict[str, dict[str, str]]:
    tables: dict[str, dict[str, str]] = {}
    current = ""
    for line in _read(path).splitlines():
        started = re.search(r'create_table\s+"(\w+)"', line)
        if started:
            current = started.group(1)
            tables[current] = {}
            continue
        if current and re.match(r"\s*end\b", line):
            current = ""
            continue
        if not current:
            continue
        column = re.search(r't\.(\w+)\s+"(\w+)"', line)
        if column:
            tables[current][column.group(2)] = column.group(1)
    return tables


def _model_table(model: str, files: list[_File]) -> str:
    for item in files:
        if re.search(rf"^class {re.escape(model)}\b", item.text, re.M):
            declared = re.search(r"self\.table_name\s*=\s*['\"](\w+)['\"]", item.text)
            if declared:
                return declared.group(1)
            break
    return _pluralize(_underscore(model))


def _underscore(name: str) -> str:
    stepped = re.sub(r"(.)([A-Z][a-z]+)", r"\1_\2", name)
    return re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", stepped).lower()


def _pluralize(word: str) -> str:
    if word.endswith("s"):
        return word
    if word.endswith("y") and len(word) > 1 and word[-2] not in "aeiou":
        return word[:-1] + "ies"
    return word + "s"


def _line_of(text: str, needle: str, fallback: int) -> int:
    for number, line in enumerate(text.splitlines(), start=1):
        if needle in line:
            return number
    return fallback


def _match(apis: list[dict], asked: str) -> list[dict]:
    key = _compact(asked.lstrip("/"))
    exact = [item for item in apis if key in item["aliases"]]
    if exact:
        return exact
    return [item for item in apis if key and key in _compact(item["path"])]


def _supported(root: Path) -> list[dict]:
    routes = _read(root / "config" / "routes.rb")
    found: list[dict] = []
    for route in _route_table(routes):
        if not route["api"]:
            continue
        controller, action = _split_target(route["target"])
        path = _controller_path(controller)
        source = _read(root / path) if path else ""
        methods = _methods(source, path or "config/routes.rb").methods if source else {}
        request = _inbound_request(methods, action)
        response = _response_fields(methods, action)
        auth = _auth(source)
        name = _api_name(route["path"], action)
        item = _api(
            name=name,
            verb=route["verb"],
            path=route["path"],
            host="",
            auth=auth,
            request=request,
            response=response,
            file=path,
            line=_method_line(methods, action, route["line"]),
            route_file="config/routes.rb",
            route_line=route["line"],
        )
        found.append(item)
    found.sort(key=lambda item: (item["path"], item["verb"]))
    return found


def _route_table(source: str) -> list[dict]:
    routes: list[dict] = []
    scopes: list[tuple[int, str, str, bool]] = []
    depth = 0
    for number, raw in enumerate(source.splitlines(), start=1):
        line = _strip_comment(raw).strip()
        if not line:
            continue
        scope = _SCOPE_STRING.match(line) or _NAMESPACE.match(line)
        opens = len(re.findall(r"\bdo\b", line))
        if scope and opens:
            segment, module = _scope_parts(line)
            scopes.append((depth + opens, segment, module, bool(_JSON_FORMAT.search(line))))
        declared = _ROUTE.match(line)
        if declared:
            prefix = [item[1] for item in scopes if item[1]]
            piece = declared.group("path") or declared.group("symbol") or ""
            path = _join_path(prefix, piece)
            json_format = bool(_JSON_FORMAT.search(declared.group("rest") or "")) or any(item[3] for item in scopes)
            target = _TARGET.search(declared.group("rest") or "")
            controller = _controller_target(target.group(1) if target else "", scopes)
            routes.append({
                "verb": declared.group("verb").upper(),
                "path": path,
                "target": controller,
                "api": _is_api_path(path) or json_format,
                "line": number,
            })
        if opens:
            depth += opens
        closed = len(re.findall(r"\bend\b", line))
        if closed:
            depth = max(0, depth - closed)
            scopes = [item for item in scopes if item[0] <= depth]
    return routes


def _scope_parts(line: str) -> tuple[str, str]:
    """The path segment and the controller module a namespace or scope adds."""
    module = ""
    named = re.search(r"module:\s*:(\w+)", line)
    if named:
        module = named.group(1)
    if line.startswith("namespace"):
        symbol = re.search(r":(\w+)", line)
        quoted = re.search(r"['\"]([^'\"]+)['\"]", line)
        name = (symbol.group(1) if symbol else "") or (quoted.group(1).strip("/") if quoted else "")
        return name, module or name
    quoted = re.search(r"['\"]([^'\"]+)['\"]", line)
    if quoted and "module:" not in line:
        return quoted.group(1).strip("/"), module
    return "", module


def _controller_target(target: str, scopes: list[tuple[int, str, str, bool]]) -> str:
    modules = [item[2] for item in scopes if item[2]]
    if not modules or "#" not in target:
        return target
    controller, action = target.split("#", 1)
    prefix = "/".join(modules)
    if controller == prefix or controller.startswith(prefix + "/"):
        return target
    return f"{prefix}/{controller}#{action}"


def _join_path(prefix: list[str], piece: str) -> str:
    parts = [part.strip("/") for part in prefix + [piece] if part and part.strip("/")]
    return "/" + "/".join(parts) if parts else "/"


def _is_api_path(path: str) -> bool:
    return any(part == "api" for part in path.split("/"))


def _split_target(target: str) -> tuple[str, str]:
    if "#" not in target:
        return target, ""
    controller, action = target.split("#", 1)
    return controller, action


def _controller_path(controller: str) -> str:
    if not controller:
        return ""
    parts = [part for part in controller.split("/") if part]
    if not parts:
        return ""
    parts[-1] = f"{parts[-1]}_controller.rb"
    return "/".join(["app", "controllers", *parts])


def _inbound_request(methods: dict[str, _Method], action: str) -> list[dict]:
    texts = _related_bodies(methods, action)
    fields: list[dict] = []
    for text in texts:
        for match in _REQUIRE.finditer(text):
            name = match.group(1)
            children = _permit_after(text, match.end())
            fields.append({"name": name, "required": True, "children": children})
    return _dedupe(fields)


def _permit_after(text: str, start: int) -> list[dict]:
    window = text[start:start + 30].lstrip()
    if not window.startswith(".permit"):
        return []
    paren = text.find("(", start)
    if paren < 0:
        return []
    inner = _balanced(text, paren)
    return _parse_fields(inner[1:-1])


def _response_fields(methods: dict[str, _Method], action: str) -> list[dict]:
    fields: list[dict] = []
    for text in _related_bodies(methods, action):
        fields.extend(_render_fields(text))
    return _dedupe(fields)


def _render_fields(text: str) -> list[dict]:
    fields: list[dict] = []
    for match in re.finditer(r"render(?:\s+json:|\(\s*json:)\s*", text):
        rest = text[match.end():]
        if not rest.startswith("{"):
            continue
        inner = _balanced(text, match.end())
        fields.extend(_parse_fields(inner[1:-1]))
    return fields


def _auth(source: str) -> str:
    if "authenticate_or_request_with_http_token" in source or "http_basic_authenticate" in source:
        if "http_basic_authenticate" in source:
            return "HTTP basic"
        return "HTTP token"
    if "basic_auth" in source:
        return "HTTP basic"
    return ""


def _used(root: Path) -> list[dict]:
    files = _ruby_files(root / "app")
    parsed = {item.path: item for item in files}
    found: list[dict] = []
    for item in files:
        for method in item.methods.values():
            found.extend(_operations(method, item, parsed))
    unique: dict[tuple[str, str, str], dict] = {}
    for api in found:
        unique.setdefault((api["verb"], api["path"], api["file"]), api)
    apis = list(unique.values())
    apis.sort(key=lambda item: (item["path"], item["verb"], item["name"]))
    return apis


def _operations(method: _Method, item: _File, files: dict[str, _File]) -> list[dict]:
    calls = _http_calls(method.body)
    if not calls:
        return []
    operations: list[dict] = []
    for verb, arg in calls:
        path, host = _resolve_path(arg, item.constants, method)
        if path or host:
            operations.append(_used_api(verb, path, host, method, item, files, None))
            continue
        source = _parameter_source(method, arg)
        if source:
            operations.extend(_from_callers(verb, method, item, files, method.params.index(source)))
    return operations


def _http_calls(body: str) -> list[tuple[str, str]]:
    calls: list[tuple[str, str]] = []
    for pattern in (_HTTP_NEW, _FARADAY, _CONNECTION):
        for match in pattern.finditer(body):
            calls.append((match.group(1).upper(), match.group(2).strip()))
    return calls


def _from_callers(verb: str, method: _Method, item: _File, files: dict[str, _File], index: int) -> list[dict]:
    found: list[dict] = []
    for other_file in files.values():
        for caller in other_file.methods.values():
            if caller.path == method.path and caller.name == method.name:
                continue
            for args in _call_arguments(caller.body, method.name):
                if index >= len(args):
                    continue
                path, host = _resolve_path(args[index], other_file.constants, caller)
                if not path and not host:
                    continue
                payload_arg = _payload_argument(method, args)
                found.append(_used_api(verb, path, host, caller, other_file, files, payload_arg))
    return found


def _payload_argument(method: _Method, args: list[str]) -> str:
    for name in _posted_names(method.body):
        if name in method.params:
            index = method.params.index(name)
            if index < len(args):
                return args[index]
    return ""


def _used_api(
    verb: str,
    path: str,
    host: str,
    method: _Method,
    item: _File,
    files: dict[str, _File],
    payload_arg: str | None,
) -> dict:
    request = _outbound_request(method, item)
    response = _response_keys(method.body)
    if payload_arg:
        request = _dedupe(request + _fields_from_expression(payload_arg, item, method.body))
    elif not request:
        request, caller_response = _fields_from_callers(method, item, files)
        response = _dedupe(response + caller_response)
    if not response:
        response = _sibling_response(item, method)
    auth = _auth(method.body) or _credential_auth(request)
    host = host or _host_in(item.text)
    if not path:
        path = host
    name = _api_name(path, method.name)
    return _api(
        name=name,
        verb=verb,
        path=path or "/",
        host=host,
        auth=auth,
        request=request,
        response=response[:12],
        file=method.path,
        line=method.line,
        route_file="",
        route_line=0,
    )


def _outbound_request(method: _Method, item: _File) -> list[dict]:
    fields = _posted_fields(method.body, item.methods)
    if fields:
        return fields
    return _hash_fields(method.body)


def _posted_fields(body: str, methods: dict[str, _Method]) -> list[dict]:
    fields: list[dict] = []
    holder = _File("", methods)
    for match in _POSTED.finditer(body):
        if body[match.end() - 1:match.end()] == "(":
            inner = _balanced(body, match.end() - 1)
            fields.extend(_fields_from_expression(inner[1:-1], holder, body))
        else:
            fields.extend(_fields_from_expression(body[match.end():].splitlines()[0], holder, body))
    return _dedupe(fields)


def _fields_from_expression(snippet: str, item: _File, body: str = "") -> list[dict]:
    text = snippet.strip()
    if text.startswith("{"):
        return _parse_fields(_balanced(text, 0)[1:-1])
    called = re.match(r"([a-z_]\w*)\s*\(", text)
    if called and called.group(1) in item.methods:
        return _hash_fields(item.methods[called.group(1)].body) or _posted_fields(item.methods[called.group(1)].body, item.methods)
    name = re.match(r"([a-z_]\w*)", text)
    if name and body:
        assigned = re.search(rf"\b{name.group(1)}\s*=\s*([a-z_]\w*)\s*\(", body)
        if assigned and assigned.group(1) in item.methods:
            return _hash_fields(item.methods[assigned.group(1)].body)
    if name and name.group(1) in item.methods:
        return _hash_fields(item.methods[name.group(1)].body)
    parsed = _parse_fields(text)
    if parsed:
        return parsed
    return []


def _fields_from_callers(method: _Method, item: _File, files: dict[str, _File]) -> tuple[list[dict], list[dict]]:
    posted = [name for name in _posted_names(method.body) if name in method.params]
    if not posted:
        return [], []
    index = method.params.index(posted[0])
    fields: list[dict] = []
    response: list[dict] = []
    for other in files.values():
        for caller in other.methods.values():
            for args in _call_arguments(caller.body, method.name):
                if index >= len(args):
                    continue
                fields.extend(_fields_from_expression(args[index], other, caller.body))
                keys = _response_keys(caller.body)
                response.extend(keys or _response_keys(other.text))
    return _dedupe(fields), _dedupe(response)


def _sibling_response(item: _File, method: _Method) -> list[dict]:
    found: list[dict] = []
    for name, other in item.methods.items():
        if name == method.name:
            continue
        if "parse" in name or "response" in name:
            found.extend(_response_keys(other.body))
    return _dedupe(found)


def _clean_constant(value: str) -> str:
    text = re.sub(r"\.freeze\s*$", "", value.strip()).strip()
    if len(text) >= 2 and text[0] == text[-1] and text[0] in "'\"":
        return text[1:-1]
    return text


def _posted_names(body: str) -> list[str]:
    names: list[str] = []
    for match in _POSTED.finditer(body):
        snippet = body[match.end():]
        called = re.match(r"([a-z_]\w*)\s*\(", snippet)
        if called:
            inner = re.search(r"\(([^)]*)\)", snippet)
            if inner:
                for part in _split_args(inner.group(1)):
                    bare = re.match(r"[a-z_]\w*", part.strip())
                    if bare:
                        names.append(bare.group(0))
            continue
        bare = re.match(r"[a-z_]\w*", snippet)
        if bare:
            names.append(bare.group(0))
    return names


def _hash_fields(body: str) -> list[dict]:
    fields: list[dict] = []
    for match in re.finditer(r"\{", body):
        if body[match.start():match.start() + 2] == "{|":
            continue
        if match.start() > 0 and body[match.start() - 1] == "#":
            continue
        inner = _balanced(body, match.start())
        content = inner[1:-1]
        if ":" not in content and "=>" not in content:
            continue
        parsed = _parse_fields(content)
        if parsed:
            fields.extend(parsed)
    return _dedupe(fields)


def _response_keys(text: str) -> list[dict]:
    found: list[dict] = []
    seen: set[str] = set()
    for match in _RESPONSE_KEY.finditer(text):
        name = next(group for group in match.groups() if group)
        if name in seen:
            continue
        seen.add(name)
        found.append({"name": name, "required": False, "children": []})
    return found


def _credential_auth(fields: list[dict]) -> str:
    names = {item["name"] for item in fields}
    if "grant_type" in names or "client_secret" in names:
        return "client credentials"
    return ""


def _host_in(text: str) -> str:
    env = re.search(r"Faraday\.new\(\s*url:\s*ENV\.fetch\(\s*['\"]([^'\"]+)['\"]", text)
    if env:
        return env.group(1)
    setting = re.search(r"Faraday\.new\(\s*url:\s*(Settings\.\w+(?:\.\w+)*)", text)
    if setting:
        return setting.group(1)
    setting = re.search(r"url:\s*(Settings\.\w+(?:\.\w+)*)", text)
    if setting:
        return setting.group(1)
    setting = re.search(r"Settings\.(\w*url\w*)", text, re.IGNORECASE)
    if setting:
        return "Settings." + setting.group(1)
    env = re.search(r"ENV\.fetch\(\s*['\"]([^'\"]+)['\"]", text)
    if env and "URL" in env.group(1):
        return env.group(1)
    url = re.search(r"https?://[^'\"\s]+", text)
    if url:
        return urlparse(url.group(0)).netloc
    return ""


def _resolve_path(arg: str, constants: dict[str, str], method: _Method, seen: set[str] | None = None) -> tuple[str, str]:
    text = arg.strip()
    seen = seen or set()
    if text in seen:
        return "", ""
    seen.add(text)
    named = re.match(r"format\(\s*([A-Z][A-Z0-9_]*)", text)
    if named and named.group(1) in constants:
        text = constants[named.group(1)]
    elif re.fullmatch(r"[A-Z][A-Z0-9_]*", text) and text in constants:
        text = constants[text]
    elif re.fullmatch(r"[a-z_]\w*", text):
        assigned = re.search(rf"\b{re.escape(text)}\s*=\s*(.+)", method.body)
        if assigned:
            return _resolve_path(assigned.group(1).strip(), constants, method, seen)
    wrapped = re.match(r"URI(?:\.parse)?\(\s*(.+)\)\s*$", text)
    if wrapped:
        return _resolve_path(wrapped.group(1).strip(), constants, method, seen)
    if text.startswith(("'", '"')):
        text = text.strip("'\"")
    path, host = _clean_location(text, constants)
    return path, host or _host_in(text)


def _clean_location(value: str, constants: dict[str, str] | None = None) -> tuple[str, str]:
    constants = constants or {}
    value = value.strip().strip("'\"")
    value = re.sub(r"\.freeze\s*$", "", value).strip()
    if value.startswith("ENV.fetch") or value.startswith("Settings."):
        return "", _host_in(value)
    host = ""
    literals = re.split(r"#\{[^}]*\}", value)
    exprs = re.findall(r"#\{([^}]*)\}", value)
    if exprs:
        host = ""
        for expr in exprs:
            name = expr.strip()
            if name in constants:
                return _clean_location(constants[name])
            if not host and (name.startswith(("@", "ENV", "Settings")) or "url" in name.lower()):
                host = name
        value = "".join(literals)
    if value.startswith("http://") or value.startswith("https://"):
        parsed = urlparse(value)
        return parsed.path or "/", parsed.netloc
    value = re.sub(r"%[<{]([^>}]*)[>}]\w*", r":\1", value)
    if value.startswith("/"):
        return value, host
    return "", host


def _parameter_source(method: _Method, arg: str) -> str:
    name = arg.strip()
    if name in method.params:
        return name
    assigned = re.search(rf"{re.escape(name)}\s*=\s*URI(?:\.parse)?\(\s*([a-z_]\w*)\s*\)", method.body)
    if assigned and assigned.group(1) in method.params:
        return assigned.group(1)
    return ""


def _call_arguments(body: str, name: str) -> list[list[str]]:
    found: list[list[str]] = []
    for match in re.finditer(rf"(?<![\w:])(?:[\w@]*\.)?{re.escape(name)}\(", body):
        inner = _balanced(body, match.end() - 1)
        found.append(_split_args(inner[1:-1]))
    return found


def _api(
    name: str,
    verb: str,
    path: str,
    host: str,
    auth: str,
    request: list[dict],
    response: list[dict],
    file: str,
    line: int,
    route_file: str,
    route_line: int,
) -> dict:
    aliases = {_compact(name), _compact(path), _compact(path.lstrip("/"))}
    segment = [part for part in path.split("/") if part and not part.startswith(":")]
    if segment:
        aliases.add(_compact(segment[-1]))
    item = {
        "name": name,
        "verb": verb,
        "path": path,
        "host": host,
        "auth": auth,
        "request": request,
        "response": response,
        "file": file,
        "line": line,
        "aliases": sorted(alias for alias in aliases if alias),
    }
    if route_file:
        item["route_file"] = route_file
        item["route_line"] = route_line
    return item


def _api_name(path: str, fallback: str) -> str:
    parts = [part for part in path.split("/") if part and not part.startswith(":")]
    return parts[-1] if parts else fallback


def _summary(fields: list[dict]) -> str:
    names = _field_names(fields)
    if not names:
        return ""
    shown = names[:8]
    text = ", ".join(shown)
    if len(names) > len(shown):
        text += ", …"
    return text


def _field_names(fields: list[dict]) -> list[str]:
    names: list[str] = []
    for item in fields:
        names.append(item["name"])
        names.extend(_field_names(item.get("children") or []))
    return names


def _parse_fields(source: str) -> list[dict]:
    fields: list[dict] = []
    index = 0
    length = len(source)
    while index < length:
        index = _skip_field_gap(source, index)
        if index >= length:
            break
        name, index = _field_name(source, index)
        if not name:
            index += 1
            continue
        index = _skip_spaces(source, index)
        children: list[dict] = []
        if index < length and source[index] == ":":
            index += 1
            index = _skip_field_gap(source, index)
        elif source.startswith("=>", index):
            index += 2
            index = _skip_field_gap(source, index)
        if index < length and source[index] in "{[":
            inner = _balanced(source, index)
            index += len(inner)
            children = _parse_fields(inner[1:-1])
        else:
            index = _skip_value(source, index)
        fields.append({"name": name, "required": False, "children": children})
    return fields


def _field_name(source: str, index: int) -> tuple[str, int]:
    if source.startswith(("'", '"'), index):
        quote = source[index]
        end = source.find(quote, index + 1)
        if end < 0:
            return "", index + 1
        return source[index + 1:end], end + 1
    if source.startswith(":", index):
        match = re.match(r":(\w+)", source[index:])
        if not match:
            return "", index + 1
        return match.group(1), index + len(match.group(0))
    match = re.match(r"(\w+)\s*:", source[index:])
    if match:
        return match.group(1), index + len(match.group(1))
    return "", index


def _skip_value(source: str, index: int) -> int:
    """A symbol, string, call, or bare word used as a hash value, not as another field."""
    if index >= len(source):
        return index
    if source[index] in "'\"":
        quote = source[index]
        end = source.find(quote, index + 1)
        return length_or(end, index)
    if source.startswith(":", index):
        match = re.match(r":\w+", source[index:])
        return index + len(match.group(0)) if match else index
    while index < len(source):
        match = re.match(r"[A-Za-z0-9_@.]+", source[index:])
        if not match:
            break
        index += len(match.group(0))
        if index < len(source) and source[index] in "([":
            index += len(_balanced(source, index))
        if index < len(source) and source[index] == ".":
            index += 1
            continue
        break
    return index


def length_or(end: int, index: int) -> int:
    return end + 1 if end >= 0 else index + 1


def _skip_spaces(source: str, index: int) -> int:
    while index < len(source) and source[index] in " \t\r\n":
        index += 1
    return index


def _skip_field_gap(source: str, index: int) -> int:
    while index < len(source) and source[index] in " \t\r\n,":
        index += 1
    return index


def _related_bodies(methods: dict[str, _Method], action: str) -> list[str]:
    method = methods.get(action)
    if method is None:
        return []
    texts = [method.body]
    seen = {action}
    frontier = [method.body]
    for _ in range(2):
        nxt: list[str] = []
        for body in frontier:
            for name, called in methods.items():
                if name in seen:
                    continue
                if re.search(rf"(?<![\w:.]){re.escape(name)}\b", body):
                    seen.add(name)
                    texts.append(called.body)
                    nxt.append(called.body)
        frontier = nxt
    return texts


def _method_line(methods: dict[str, _Method], action: str, fallback: int) -> int:
    method = methods.get(action)
    return method.line if method else fallback


def _ruby_files(root: Path) -> list[_File]:
    if not root.is_dir():
        return []
    found: list[_File] = []
    for path in sorted(root.rglob("*.rb")):
        if not path.is_file() or path.stat().st_size > _MAX_FILE:
            continue
        if any(part in {"views", "assets"} for part in path.parts):
            continue
        relative = path.relative_to(root.parents[0] if root.name == "app" else root).as_posix()
        if root.name == "app":
            relative = "app/" + path.relative_to(root).as_posix()
        text = path.read_text(encoding="utf-8", errors="replace")
        found.append(_methods(text, relative))
    return found


def _methods(text: str, path: str) -> _File:
    item = _File(path=path, text=text)
    current: str | None = None
    depth = 0
    class_depth = 0
    method: _Method | None = None
    method_depth = 0
    body: list[str] = []
    for number, raw in enumerate(text.splitlines(), start=1):
        code = _strip_comment(raw).strip()
        if method is not None and depth > method_depth:
            body.append(code)
        if code and method is None:
            definition = _DEF.match(code)
            if definition:
                args = _argument_text(text.splitlines()[number - 1:], code)
                method = _Method(definition.group("name"), current or "", path, number, _split_params(args), "")
                method_depth = depth
                body = []
            else:
                declared = _CLASS.match(code)
                if declared and current is None:
                    current = declared.group(1)
                    class_depth = depth
                constant = _CONST.match(code)
                if constant and method is None:
                    item.constants[constant.group(1)] = _clean_constant(constant.group(2))
        if code:
            depth += len(re.findall(r"\b(?:class|module|def|do|begin|case)\b", code)) + code.count("{")
            depth -= len(re.findall(r"\bend\b", code)) + code.count("}")
            if depth < 0:
                depth = 0
        if method is not None and depth <= method_depth:
            method.body = "\n".join(body)
            item.methods[method.name] = method
            method = None
            body = []
        if current is not None and depth <= class_depth:
            current = None
    if method is not None:
        method.body = "\n".join(body)
        item.methods[method.name] = method
    return item


def _argument_text(lines: list[str], first: str) -> str:
    if "(" not in first:
        return ""
    collected = first[first.find("("):]
    while collected.count("(") > collected.count(")") and len(collected) < 1000:
        if len(lines) == 1:
            break
        lines = lines[1:]
        collected += " " + _strip_comment(lines[0])
    start = collected.find("(")
    inner = _balanced(collected, start)
    return inner


def _split_params(args: str) -> list[str]:
    text = args.strip()
    if text.startswith("("):
        text = text[1:-1] if text.endswith(")") else text[1:]
    names: list[str] = []
    for part in _split_args(text):
        name = part.strip().split("=")[0].strip().lstrip("*")
        if re.fullmatch(r"[a-z_]\w*", name):
            names.append(name)
    return names


def _split_args(source: str) -> list[str]:
    parts: list[str] = []
    current: list[str] = []
    depth = 0
    for char in source:
        if char in "({[":
            depth += 1
        elif char in ")}]":
            depth = max(0, depth - 1)
        if char == "," and depth == 0:
            parts.append("".join(current).strip())
            current = []
            continue
        current.append(char)
    tail = "".join(current).strip()
    if tail:
        parts.append(tail)
    return parts


def _dedupe(fields: list[dict]) -> list[dict]:
    found: list[dict] = []
    seen: set[str] = set()
    for item in fields:
        if item["name"] in seen:
            continue
        seen.add(item["name"])
        found.append(item)
    return found


def _compact(value: str) -> str:
    return re.sub(r"[^a-z0-9]", "", value.lower())


def _balanced(text: str, start: int) -> str:
    if start >= len(text) or text[start] not in "({[":
        return text[start:start + 1]
    pairs = {"{": "}", "(": ")", "[": "]"}
    stack = [pairs[text[start]]]
    index = start + 1
    while index < len(text) and stack:
        if text.startswith("#{", index):
            stack.append("}")
            index += 2
            continue
        char = text[index]
        if char in pairs:
            stack.append(pairs[char])
        elif char == stack[-1]:
            stack.pop()
        index += 1
    return text[start:index]


def _strip_comment(line: str) -> str:
    out: list[str] = []
    quote = ""
    for index, char in enumerate(line):
        if quote:
            out.append(char)
            if char == quote and line[index - 1] != "\\":
                quote = ""
            continue
        if char in "'\"":
            quote = char
            out.append(char)
            continue
        if char == "#":
            break
        out.append(char)
    return "".join(out)


def _read(path: Path) -> str:
    if not path.is_file() or path.stat().st_size > _MAX_FILE:
        return ""
    return path.read_text(encoding="utf-8", errors="replace")
