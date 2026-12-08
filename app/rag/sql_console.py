"""Turn a simple SQL select into a Rails console command.

The table names become the ActiveRecord models, and a join that the models
declare is added even when the statement never writes the join condition.
"""

from __future__ import annotations

import difflib
import re

_SELECT = re.compile(
    r"^select\s+(?P<select>.+?)\s+from\s+(?P<from>.+?)"
    r"(?:\s+where\s+(?P<where>.+?))?"
    r"(?:\s+order\s+by\s+(?P<order>.+?))?"
    r"(?:\s+limit\s+(?P<limit>\d+))?\s*$",
    re.IGNORECASE,
)
_JOIN = re.compile(
    r"\b(?P<kind>inner\s+|left\s+outer\s+|left\s+|right\s+outer\s+|right\s+|cross\s+)?join\s+"
    r"(?P<table>\w+)(?:\s+(?:as\s+)?(?P<alias>\w+))?\s+on\s+"
    r".+?(?=(?:\b(?:inner|left|right|cross)\s+join\b)|$)",
    re.IGNORECASE,
)
_NOT_ALIAS = {
    "as", "on", "join", "inner", "left", "right", "outer", "cross",
    "where", "order", "group", "by", "limit", "and", "or", "select", "from",
}
_PREDICATE = re.compile(
    r"^(?P<left>\w+(?:\.\w+)?)\s*(?P<op>=|<>|!=|>=|<=|>|<)\s*(?P<right>.+)$",
    re.IGNORECASE,
)
_QUALIFIED = re.compile(r"^(\w+)\.(\w+)$")
_STAR = re.compile(r"^(\w+)\.\*$")
_IDENTIFIER = re.compile(r"^[A-Za-z_]\w*$")
_NUMBER = re.compile(r"^-?\d+(?:\.\d+)?$")


def translate_sql(tables: list[dict], associations: list[dict], sql: str) -> dict:
    """The console command for one simple select, or a message when it is not that simple."""
    try:
        parsed = _parse(sql)
        return _command(parsed, {table["name"]: table for table in tables}, associations)
    except ValueError as exc:
        return {"command": "", "note": "", "message": str(exc)}


def _parse(sql: str) -> dict:
    text = re.sub(r"/\*.*?\*/", " ", sql, flags=re.DOTALL)
    text = re.sub(r"--[^\n]*", " ", text)
    text = text.strip().rstrip(";").strip()
    text = re.sub(r"\s+", " ", text)
    if re.search(r"\(\s*select\b|\bunion\b|\bgroup\s+by\b|\bhaving\b", text, re.IGNORECASE):
        raise ValueError("This statement is more than a simple select.")
    match = _SELECT.match(text)
    if match is None:
        raise ValueError("Enter a select with a from, and a where when the rows should be filtered.")
    where = match.group("where") or ""
    if re.search(r"\bor\b", where, re.IGNORECASE):
        raise ValueError("This statement uses OR. The translator covers conditions joined by AND.")
    tables, kinds, aliases = _from_tables(match.group("from"))
    return {
        "select": _split_csv(match.group("select")),
        "tables": tables,
        "kinds": kinds,
        "aliases": aliases,
        "where": [part.strip() for part in re.split(r"\band\b", where, flags=re.IGNORECASE) if part.strip()],
        "order": (match.group("order") or "").strip(),
        "limit": match.group("limit") or "",
    }


def _from_tables(clause: str) -> tuple[list[str], dict[str, str], dict[str, str]]:
    kinds: dict[str, str] = {}
    aliases: dict[str, str] = {}

    def replace(match: re.Match) -> str:
        kind = (match.group("kind") or "").lower()
        if kind.startswith("right"):
            raise ValueError("This statement uses a right join.")
        table = match.group("table")
        kinds[table] = "left" if kind.startswith("left") else "inner"
        _bind_alias(aliases, table, match.group("alias") or "")
        return ", " + table + " "

    names: list[str] = []
    for part in _split_csv(_JOIN.sub(replace, clause)):
        table, alias = _table_and_alias(part)
        if not table or table.lower() in {"on", "as"}:
            continue
        _bind_alias(aliases, table, alias)
        if table not in names:
            names.append(table)
    if not names:
        raise ValueError("The select names no table.")
    for alias, table in aliases.items():
        for name in names:
            if alias.lower() == name.lower() and table.lower() != name.lower():
                raise ValueError(f"The alias {alias} is also a table name.")
    return names, kinds, aliases


def _table_and_alias(part: str) -> tuple[str, str]:
    words = [word.strip(",") for word in part.split() if word.strip(",")]
    if not words:
        return "", ""
    rest = words[1:]
    if rest and rest[0].lower() == "as":
        rest = rest[1:]
    if len(rest) > 1:
        raise ValueError(f"{part.strip()} has more than a table and an alias.")
    return words[0], rest[0] if rest else ""


def _bind_alias(aliases: dict[str, str], table: str, alias: str) -> None:
    if not alias or alias.lower() == table.lower() or alias.lower() in _NOT_ALIAS:
        return
    previous = _lookup_table(alias, aliases, [])
    if previous and previous.lower() != table.lower():
        raise ValueError(f"The alias {alias} is used for more than one table.")
    aliases[alias] = table


def _lookup_table(token: str, aliases: dict[str, str], tables: list[str]) -> str:
    for alias, table in aliases.items():
        if alias.lower() == token.lower():
            return table
    for table in tables:
        if table.lower() == token.lower():
            return table
    return ""


def _resolve(token: str, aliases: dict[str, str], tables: list[str]) -> str:
    found = _lookup_table(token, aliases, tables)
    if not found:
        raise ValueError(f"No table or alias named {token}.")
    return found


def _split_csv(text: str) -> list[str]:
    return [part.strip() for part in text.split(",") if part.strip()]


def _command(parsed: dict, catalog: dict[str, dict], associations: list[dict]) -> dict:
    chosen = [_require_table(name, catalog) for name in parsed["tables"]]
    aliases = parsed["aliases"]
    notes: list[str] = []
    root_name = _root_table(chosen, parsed["where"], aliases)
    model = _model_name(catalog[root_name])
    links = _links(associations)
    inner: dict = {}
    left: dict = {}
    for name in chosen:
        if name == root_name:
            continue
        path = _path(root_name, name, links)
        if path is None:
            raise ValueError(f"No association joins {root_name} to {name}.")
        _insert(left if parsed["kinds"].get(name) == "left" else inner, path)
        _remember(notes, f"{path[-1]} joins {name}.")
    wheres, where_notes = _wheres(parsed["where"], root_name, chosen, catalog, aliases)
    for note in where_notes:
        _remember(notes, note)
    columns, column_notes = _columns(parsed["select"], root_name, chosen, catalog, aliases)
    for note in column_notes:
        _remember(notes, note)
    order, order_notes = _order(parsed["order"], root_name, chosen, catalog, aliases) if parsed["order"] else ("", [])
    for note in order_notes:
        _remember(notes, note)
    command = _ruby(model, inner, left, wheres, order, parsed["limit"], columns)
    notes.insert(0, f"{model} is the {root_name} table.")
    return {"command": command, "note": " ".join(notes), "message": ""}


def _require_table(name: str, catalog: dict[str, dict]) -> str:
    if name in catalog:
        return name
    raise ValueError(f"No table named {name}.")


def _model_name(table: dict) -> str:
    models = table.get("models") or []
    if not models:
        raise ValueError(f"The {table['name']} table has no model.")
    return models[0]


def _root_table(tables: list[str], predicates: list[str], aliases: dict[str, str]) -> str:
    for predicate in predicates:
        match = _PREDICATE.match(predicate.strip())
        if match is None or match.group("op") != "=":
            continue
        qualified = _QUALIFIED.match(match.group("left"))
        right = match.group("right").strip()
        if qualified is None or qualified.group(2) != "id" or not _NUMBER.match(right):
            continue
        name = _lookup_table(qualified.group(1), aliases, tables)
        if name in tables:
            return name
    return tables[0]


def _links(associations: list[dict]) -> dict[str, list[tuple[str, str]]]:
    graph: dict[str, list[tuple[str, str]]] = {}
    for edge in associations:
        source, target = edge.get("from") or "", edge.get("to") or ""
        if source.startswith("poly:") or target.startswith("poly:"):
            continue
        forward = _first(edge.get("label") or "")
        backward = _first(edge.get("inverse") or "")
        if source and target and forward:
            graph.setdefault(source, []).append((target, forward))
        if source and target and backward:
            graph.setdefault(target, []).append((source, backward))
    return graph


def _first(value: str) -> str:
    return value.split(",")[0].strip()


def _path(root: str, target: str, links: dict[str, list[tuple[str, str]]]) -> list[str] | None:
    seen = {root}
    queue: list[tuple[str, list[str]]] = [(root, [])]
    while queue:
        table, path = queue.pop(0)
        for neighbour, name in links.get(table, []):
            if neighbour in seen:
                continue
            followed = path + [name]
            if neighbour == target:
                return followed
            seen.add(neighbour)
            queue.append((neighbour, followed))
    return None


def _insert(tree: dict, path: list[str]) -> None:
    node = tree
    for index, name in enumerate(path):
        last = index == len(path) - 1
        current = node.get(name, _MISSING)
        if last:
            if current is _MISSING:
                node[name] = None
            return
        if current is _MISSING or current is None:
            node[name] = {}
        node = node[name]


class _Missing:
    pass


_MISSING = _Missing()


def _wheres(
    predicates: list[str],
    root: str,
    chosen: list[str],
    catalog: dict[str, dict],
    aliases: dict[str, str],
) -> tuple[list[str], list[str]]:
    grouped: dict[str, list[tuple[str, str]]] = {}
    order: list[str] = []
    strings: list[str] = []
    notes: list[str] = []
    for predicate in predicates:
        match = _PREDICATE.match(predicate.strip())
        if match is None:
            raise ValueError(f"The condition {predicate.strip()} is more than a comparison.")
        left, operator, right = match.group("left"), match.group("op"), match.group("right").strip()
        if _join_equality(left, right):
            continue
        if _QUALIFIED.match(right):
            raise ValueError(f"The condition {predicate.strip()} compares two columns.")
        table, column = _split_column(left, root, aliases, chosen)
        _known(table, set(chosen), catalog)
        column, note = _correct_column(column, catalog[table])
        _remember(notes, note)
        literal = _ruby_literal(right)
        if operator == "=":
            key = "" if table == root else table
            if key not in grouped:
                order.append(key)
                grouped[key] = []
            grouped[key].append((column, literal))
            continue
        sql_operator = "<>" if operator == "!=" else operator
        qualified = column if table == root else f"{table}.{column}"
        strings.append(f'"{qualified} {sql_operator} ?", {literal}')
    clauses: list[str] = []
    hashes = []
    for key in order:
        body = ", ".join(f"{name}: {value}" for name, value in grouped[key])
        hashes.append(f"{key}: {{ {body} }}" if key else body)
    if hashes:
        clauses.append(", ".join(hashes))
    clauses.extend(strings)
    return clauses, notes


def _known(table: str, chosen: set[str], catalog: dict[str, dict]) -> None:
    if table not in catalog:
        raise ValueError(f"No table named {table}.")
    if table not in chosen:
        raise ValueError(f"{table} is not in the from list.")


def _split_column(token: str, root: str, aliases: dict[str, str], chosen: list[str]) -> tuple[str, str]:
    qualified = _QUALIFIED.match(token)
    if qualified:
        return _resolve(qualified.group(1), aliases, chosen), qualified.group(2)
    return root, token


def _join_equality(left: str, right: str) -> bool:
    first, second = _QUALIFIED.match(left), _QUALIFIED.match(right.strip())
    if first is None or second is None:
        return False
    return (first.group(2) == "id" and second.group(2).endswith("_id")) or (
        second.group(2) == "id" and first.group(2).endswith("_id")
    )


def _ruby_literal(token: str) -> str:
    lowered = token.lower()
    if lowered == "null":
        return "nil"
    if lowered in {"true", "false"}:
        return lowered
    if _NUMBER.match(token):
        return token
    if len(token) >= 2 and token[0] == token[-1] and token[0] in "'\"":
        inner = token[1:-1].replace("''", "'").replace('\\"', '"')
        return '"' + inner.replace("\\", "\\\\").replace('"', '\\"') + '"'
    raise ValueError(f"The value {token} is not a number or a quoted string.")


def _columns(
    selected: list[str],
    root: str,
    chosen: list[str],
    catalog: dict[str, dict],
    aliases: dict[str, str],
) -> tuple[list[str], list[str]]:
    if len(selected) == 1 and selected[0] == "*":
        return [], []
    rendered: list[str] = []
    notes: list[str] = []
    for item in selected:
        item = re.sub(r"\s+as\s+\w+$", "", item, flags=re.IGNORECASE).strip()
        star = _STAR.match(item)
        if star:
            table = _resolve(star.group(1), aliases, chosen)
            _known(table, set(chosen), catalog)
            rendered.extend(_every_column(table, root, catalog))
            continue
        qualified = _QUALIFIED.match(item)
        if qualified:
            table, column = _resolve(qualified.group(1), aliases, chosen), qualified.group(2)
            _known(table, set(chosen), catalog)
            column, note = _correct_column(column, catalog[table])
            _remember(notes, note)
            rendered.append(f":{column}" if table == root and _IDENTIFIER.match(column) else f'"{table}.{column}"')
            continue
        if not _IDENTIFIER.match(item):
            raise ValueError(f"The selected value {item} is more than a column.")
        column, note = _correct_column(item, catalog[root])
        _remember(notes, note)
        rendered.append(f":{column}")
    return rendered, notes


def _every_column(table: str, root: str, catalog: dict[str, dict]) -> list[str]:
    names = list(catalog[table].get("columns") or [])
    if not names:
        raise ValueError(f"The {table} table has no columns.")
    if table == root:
        return [f":{name}" if _IDENTIFIER.match(name) else f'"{table}.{name}"' for name in names]
    return [f'"{table}.{name}"' for name in names]


def _correct_column(name: str, table: dict) -> tuple[str, str]:
    columns = set(table.get("columns") or [])
    columns.add("id")
    if name in columns:
        return name, ""
    ranked = sorted(
        ((difflib.SequenceMatcher(None, name, column).ratio(), column) for column in columns),
        reverse=True,
    )
    if not ranked or ranked[0][0] < 0.8:
        raise ValueError(f"The {table['name']} table has no column {name}.")
    if len(ranked) > 1 and ranked[0][0] - ranked[1][0] < 0.06:
        raise ValueError(f"{name} matches more than one column of {table['name']}.")
    return ranked[0][1], f"{name} was read as {ranked[0][1]}."


def _order(
    text: str,
    root: str,
    chosen: list[str],
    catalog: dict[str, dict],
    aliases: dict[str, str],
) -> tuple[str, list[str]]:
    pieces: list[str] = []
    notes: list[str] = []
    for part in _split_csv(text):
        descending = bool(re.search(r"\bdesc\b", part, re.IGNORECASE))
        token = re.sub(r"\s+(?:asc|desc)\b", "", part, flags=re.IGNORECASE).strip()
        qualified = _QUALIFIED.match(token)
        if qualified:
            table_name = _resolve(qualified.group(1), aliases, chosen)
            table = catalog.get(table_name)
            if table is None:
                raise ValueError(f"No table named {table_name}.")
            column, note = _correct_column(qualified.group(2), table)
            pieces.append(f"{table_name}.{column}")
        else:
            column, note = _correct_column(token, catalog[root])
            pieces.append(column)
        _remember(notes, note)
        if descending:
            pieces[-1] += " DESC"
    return '"' + ", ".join(pieces).replace('"', '\\"') + '"', notes


def _ruby(
    model: str,
    inner: dict,
    left: dict,
    wheres: list[str],
    order: str,
    limit: str,
    columns: list[str],
) -> str:
    command = model
    if inner:
        command += f".joins({_joins(inner)})"
    if left:
        command += f".left_joins({_joins(left)})"
    for clause in wheres:
        command += f".where({clause})"
    if order:
        command += f".order({order})"
    if limit:
        command += f".limit({limit})"
    if columns:
        command += f".pluck({', '.join(columns)})"
    return command


def _joins(tree: dict) -> str:
    parts: list[str] = []
    nested = False
    for name, child in tree.items():
        if child is None:
            parts.append(f":{name}")
            continue
        nested = True
        parts.append(f"{name}: {_joins(child)}")
    if len(parts) == 1:
        return parts[0]
    if nested:
        return ", ".join(part if part.startswith(":") else "{ " + part + " }" for part in parts)
    return ", ".join(parts)


def _remember(notes: list[str], note: str) -> None:
    if note and note not in notes:
        notes.append(note)
