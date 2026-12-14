"""ActiveRecord tables and the associations that stay in the database.

A flow chart is one request. This is the model that outlives that request:
``db/schema.rb`` for the tables, and ``belongs_to``, ``has_many``, ``has_one``,
and ``has_and_belongs_to_many`` for the lines between them. Form objects and
framework tables such as ``active_storage`` are left out.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

_CREATE = re.compile(r'^create_table\s+"(?P<name>[^"]+)"(?P<opts>.*?)\sdo\s*\|t\|\s*$')
_COLUMN = re.compile(
    r"^t\.(?P<type>bigint|integer|int|string|text|boolean|datetime|date|decimal|"
    r"float|jsonb|json|uuid|binary|inet|time|timestamp|numeric|citext)\s+"
    r'"(?P<name>[^"]+)"'
)
_FOREIGN = re.compile(r'^add_foreign_key\s+"(?P<from>[^"]+)"\s*,\s*"(?P<to>[^"]+)"(?P<rest>.*)$')
_FOREIGN_COLUMN = re.compile(r'column:\s*"([^"]+)"')
_CLASS = re.compile(r"^class\s+(?P<name>\w+)\s*<\s*(?P<parent>[\w:]+)")
_TABLE_NAME = re.compile(r"""self\.table_name\s*=\s*['"]([^'"]+)['"]""")
_ASSOC = re.compile(r"^(?P<kind>belongs_to|has_one|has_many|has_and_belongs_to_many)\s+:(?P<name>\w+)")
_OPEN = re.compile(r"\b(?:class|module|def|do|begin|case)\b")
_CLOSE = re.compile(r"\bend\b")
_CLASS_NAME = re.compile(r"""class_name:\s*(?:['"]([^'"]+)['"]|([A-Z]\w*(?:::[A-Z]\w*)*))""")
_FOREIGN_KEY = re.compile(r"""foreign_key:\s*(?:['"]:?(?P<quoted>\w+)['"]|:(?P<symbol>\w+))""")
_TIMESTAMPS = {"created_at", "updated_at"}
_AUDIT_TIME_TYPES = {"datetime", "timestamp", "timestamptz"}
_ROOTS = {"ApplicationRecord", "ActiveRecord::Base"}
_IRREGULAR_PLURAL = {"person": "people", "child": "children", "man": "men"}
_IRREGULAR_SINGULAR = {"people": "person", "children": "child", "men": "man"}
_FRAMEWORK_PREFIXES = ("active_storage_", "action_text_", "action_mailbox_", "action_cable_")
_FRAMEWORK_NAMES = {"schema_migrations", "ar_internal_metadata"}
_COLUMN_CAP = 6


@dataclass
class _Model:
    name: str
    parent: str
    path: str
    line: int
    table_name: str = ""
    abstract: bool = False


@dataclass
class _Column:
    name: str
    type_name: str
    primary: bool = False
    null: bool = True
    references: str = ""
    line: int = 0
    path: str = ""

    def as_dict(self) -> dict:
        payload = {
            "name": self.name,
            "type": self.type_name,
            "primary": self.primary,
            "null": self.null,
        }
        if self.references:
            payload["references"] = self.references
        return payload


@dataclass
class _Table:
    name: str
    path: str = ""
    line: int = 1
    columns: list[_Column] = field(default_factory=list)
    models: list[str] = field(default_factory=list)
    polymorphic: bool = False
    memory: bool = False

    def as_dict(self, shown: list[_Column], more: int, focused: bool) -> dict:
        payload = {
            "name": self.name,
            "models": list(self.models),
            "subtitle": _subtitle(self),
            "polymorphic": self.polymorphic,
            "path": self.path,
            "line": self.line,
            "columns": [column.as_dict() for column in shown],
            "more": more,
            "focused": focused,
        }
        return payload


@dataclass
class _Edge:
    source: str
    target: str
    kind: str
    label: str
    inverse: str = ""
    column: str = ""
    through: str = ""
    optional: bool = False
    path: str = ""
    line: int = 1
    has_many: bool = False
    has_one: bool = False

    def as_dict(self) -> dict:
        payload = {
            "from": self.source,
            "to": self.target,
            "kind": self.kind,
            "label": self.label,
            "column": self.column,
            "optional": self.optional,
            "path": self.path,
            "line": self.line,
        }
        if self.inverse:
            payload["inverse"] = self.inverse
        if self.through:
            payload["through"] = self.through
        return payload


@dataclass
class _AuditLink:
    other: str
    column: str
    fk_on: str
    type_column: str = ""
    type_values: tuple[str, ...] = ()
    label: str = ""


def entity_diagram(root: Path, focus: str | None = None) -> dict:
    """Tables and associations in one checkout. ``focus`` keeps one table and its neighbours."""
    tables, edges, unresolved, has_schema = _load(root)
    catalogue = _model_catalogue(tables)
    memory = any(table.memory for table in tables.values())
    note = _note(has_schema, bool(tables), unresolved, memory)
    asked = " ".join((focus or "").split())
    chosen = _match_focus(asked, tables) if asked else ""
    total = len(tables)
    message = ""
    if asked and not chosen:
        message = f"No table or model named {asked}."
        tables = {}
        edges = []
    elif chosen:
        tables, edges = _focus(tables, edges, chosen)
        if tables[chosen].memory:
            note = f"{_label(tables[chosen])}. {_memory_note()}"
        else:
            note = f"{_label(tables[chosen])} and the tables it joins. {len(tables)} of {total} tables. {note}"
    shown = [
        _present(table, bool(chosen), chosen)
        for table in sorted(tables.values(), key=lambda item: (item.polymorphic, item.name))
    ]
    associations = [edge.as_dict() for edge in edges if edge.source in tables and edge.target in tables]
    associations.sort(key=lambda item: (item["from"], item["to"], item["label"]))
    return {
        "tables": shown,
        "associations": associations,
        "note": note,
        "message": message,
        "focus": chosen,
        "table_count": total,
        "models": catalogue,
    }


def _model_catalogue(tables: dict[str, _Table]) -> list[dict]:
    """Every application model and the table it stores, for the list below the diagram."""
    rows = [
        {"model": model, "table": table.name, "path": table.path, "line": table.line}
        for table in tables.values()
        if not table.polymorphic
        for model in table.models
    ]
    rows.sort(key=lambda item: (item["model"].lower(), item["table"]))
    return rows


def table_names(root: Path) -> list[dict]:
    """Application tables for the From and To lists, with their model names."""
    tables, _, _, _ = _load(root)
    names = [
        {"name": table.name, "models": list(table.models)}
        for table in tables.values()
        if not table.polymorphic
    ]
    names.sort(key=lambda item: item["name"])
    return names


# schema.rb writes a timestamp column as datetime.
_TYPE_ALIASES = {
    "timestamp": "datetime",
    "timestamps": "datetime",
    "timestamptz": "datetime",
}


def search_columns(root: Path, query: str) -> dict:
    """Columns whose name contains ``query``, or whose type is ``query``.

    A name matches a part of the column, so children finds children and
    children_age_band. A type matches the schema type. timestamp matches
    datetime, which is how schema.rb writes a timestamp.
    """
    asked = " ".join((query or "").split())
    tables, _, _, has_schema = _load(root)
    memory = any(table.memory for table in tables.values())
    note = _column_note(has_schema, memory)
    if not asked:
        return {
            "columns": [],
            "query": "",
            "count": 0,
            "message": "Type part of a column name, or a type such as integer or timestamp.",
            "note": note,
        }
    needle = _search_key(asked)
    alias = _TYPE_ALIASES.get(needle, "")
    if alias:
        note = f"{asked} matches {alias} columns, which is how schema.rb writes a timestamp. {note}"
    ranked: list[tuple] = []
    for table in tables.values():
        if table.polymorphic:
            continue
        for column in table.columns:
            name_key = _search_key(column.name)
            name_hit = bool(needle) and needle in name_key
            type_hit = _search_key(column.type_name) == needle or (bool(alias) and column.type_name == alias)
            if not name_hit and not type_hit:
                continue
            rank = 0 if name_key == needle else 1 if name_hit else 2
            ranked.append((rank, table.name, column.name, {
                "table": table.name,
                "column": column.name,
                "type": column.type_name,
                "path": column.path or table.path,
                "line": column.line or table.line or 1,
            }))
    ranked.sort()
    columns = [item[3] for item in ranked]
    message = "" if columns else f"No column or type matches {asked}."
    return {
        "columns": columns,
        "query": asked,
        "count": len(columns),
        "message": message,
        "note": note,
    }


def join_sql(root: Path, left: str, right: str) -> dict:
    """``SELECT *`` with the foreign-key joins between two tables, through others when needed."""
    tables, edges, _, _ = _load(root)
    start = _match_focus(left, tables)
    finish = _match_focus(right, tables)
    if not start:
        return {"sql": "", "note": "", "message": f"No table or model named {left}."}
    if not finish:
        return {"sql": "", "note": "", "message": f"No table or model named {right}."}
    if start == finish:
        return {"sql": "", "note": "", "message": "Choose two different tables."}
    steps = _join_steps(start, finish, tables, edges)
    if steps is None:
        return {"sql": "", "note": "", "message": f"No association joins {start} to {finish}."}
    return {"sql": _render_join(start, steps), "note": _join_note(steps), "message": ""}


def audit_sql(root: Path, name: str, record_id: str) -> dict:
    """``UNION ALL`` of the times recorded for one row and the tables a foreign key links to it.

    ``created_at`` and ``updated_at`` are named created and updated. Any other datetime
    or timestamp is included when it has a value. A trailing ``_at`` is removed from
    the action, so ``completed_at`` is completed and ``confirmation_sent_at`` is
    confirmation_sent. A name such as ``decision_date`` is left as it is. A date
    column such as ``date_of_birth`` is left out. A second link to the same table
    is named with its column, as in ``users(user_id)``. The statement orders the
    rows by ``Date_Time``.
    It does not follow a ``has_many :through``.
    """
    asked = " ".join((name or "").split())
    raw_id = " ".join((record_id or "").split())
    empty = {"sql": "", "note": "", "message": "", "table": "", "id": raw_id}
    if not asked:
        return {**empty, "message": "Enter a table or model."}
    literal = _sql_id(raw_id)
    if literal is None:
        message = "Enter an id." if not raw_id else "Id must be an integer or a UUID."
        return {**empty, "message": message}
    tables, edges, _, _ = _load(root)
    start = _match_focus(asked, tables)
    if not start:
        return {**empty, "message": f"No table or model named {asked}."}
    chosen = tables[start]
    links = _audit_links(start, tables, edges)
    _name_audit_links(links)
    skipped = _audit_skipped(chosen, links, tables)
    recorded = _has_audit_time(chosen)
    parts: list[str] = []
    if recorded:
        parts.extend(_audit_root_branches(chosen, literal))
    for link in links:
        other = tables.get(link.other)
        if other is None or not _has_audit_time(other):
            continue
        parts.extend(_audit_link_branches(chosen, other, link, literal))
    if not parts:
        return {
            **empty,
            "table": start,
            "message": f"{start} has no datetime or timestamp, and no linked table records one.",
        }
    qualified = _qualified_links(links, tables)
    return {
        "sql": "\nUNION ALL\n".join(parts) + "\nORDER BY Date_Time",
        "note": _audit_note(start, raw_id, recorded, qualified, skipped),
        "message": "",
        "table": start,
        "id": raw_id,
    }


_PRINT_MARKDOWN = r'''def format_md_value(val)
  text = if val.respond_to?(:strftime) && val.respond_to?(:usec)
    # Round fractional seconds to nearest hundredth (0..99)
    hundredths = (val.usec / 10_000.0).round
    if hundredths >= 100
      val = val.change(usec: 0) + 1
      hundredths = 0
    end
    "#{val.strftime('%Y-%m-%d %H:%M:%S')}.#{format('%02d', hundredths)}"
  elsif defined?(BigDecimal) && val.is_a?(BigDecimal)
    format_md_number(val)
  else
    val.inspect
  end
  text
end

def format_md_number(val)
  text = val.to_s("F")
  sign = text.start_with?("-") ? "-" : ""
  text = text.delete_prefix("-")
  whole, frac = text.split(".", 2)
  frac = frac.to_s.sub(/0+\z/, "")
  grouped = whole.gsub(/\B(?=(?:\d{3})+\z)/, ",")
  frac.empty? ? "#{sign}#{grouped}" : "#{sign}#{grouped}.#{frac}"
end

def md_columns(record, columns)
  attrs = record.attributes
  if columns.nil?
    attrs.compact.keys
  else
    columns.map(&:to_s).select { |col| attrs.key?(col) }
  end
end

def md_table_columns(records, columns)
  if columns.nil?
    names = []
    records.each do |record|
      record.attributes.compact.each_key { |col| names << col unless names.include?(col) }
    end
    names
  else
    present = records.flat_map { |record| record.attributes.keys }
    columns.map(&:to_s).select { |col| present.include?(col) }
  end
end

def print_md_vertical(name, data, columns = nil)
  # print_md_vertical(name, data)
  # print_md_vertical(name, data, %w[id reference])
  lines = ["\n=== #{name.upcase} ==="]

  if data.nil?
    lines << "(nil)"
  else
    records = data.respond_to?(:to_a) ? data.to_a : [data]
    if records.empty?
      lines << "(empty collection)"
    else
      records.each_with_index do |record, idx|
        lines << "Record ##{idx + 1}" if records.size > 1
        lines << "| Attribute | Value |"
        lines << "| --- | --- |"
        md_columns(record, columns).each do |col|
          val = record.attributes[col]
          clean_val = format_md_value(val).gsub("|", "\\|").gsub(/[\r\n]+/, " ")
          lines << "| #{col} | #{clean_val} |"
        end
      end
    end
  end

  print lines.map(&:lstrip).join("\n") + "\n"
  nil
end

def print_csv(name, data, columns = nil)
  # print_csv(name, data)
  # print_csv(name, data, %w[id reference])
  require "csv"
  lines = ["\n=== #{name.upcase} ==="]

  if data.nil?
    lines << "(nil)"
  else
    records = data.respond_to?(:to_a) ? data.to_a : [data]
    if records.empty?
      lines << "(empty collection)"
    else
      chosen = md_table_columns(records, columns)
      lines << CSV.generate_line(chosen).chomp
      records.each do |record|
        attrs = record.attributes
        values = chosen.map { |col| attrs[col].nil? ? nil : format_md_value(attrs[col]) }
        lines << CSV.generate_line(values).chomp
      end
    end
  end

  print lines.map(&:lstrip).join("\n") + "\n"
  nil
end

def print_text(name, data, columns = nil)
  # print_text(name, data)
  # print_text(name, data, %w[id reference])
  lines = ["\n=== #{name.upcase} ==="]

  if data.nil?
    lines << "(nil)"
  else
    records = data.respond_to?(:to_a) ? data.to_a : [data]
    if records.empty?
      lines << "(empty collection)"
    else
      records.each_with_index do |record, idx|
        lines << "Record ##{idx + 1}" if records.size > 1
        rows = md_columns(record, columns).map do |col|
          val = record.attributes[col]
          [col.to_s, format_md_value(val).gsub(/[\r\n]+/, " ")]
        end
        width = (["Attribute"] + rows.map(&:first)).map(&:length).max
        lines << "#{"Attribute".ljust(width)}  Value"
        lines << "#{"-" * width}  -----"
        rows.each do |col, val|
          lines << "#{col.ljust(width)}  #{val}"
        end
      end
    end
  end

  print lines.map(&:lstrip).join("\n") + "\n"
  nil
end

def print_text_rows(name, data, columns = nil)
  # print_text_rows(name, data)
  # print_text_rows(name, data, %w[id reference])
  lines = ["\n=== #{name.upcase} ==="]

  if data.nil?
    lines << "(nil)"
  else
    records = data.respond_to?(:to_a) ? data.to_a : [data]
    if records.empty?
      lines << "(empty collection)"
    else
      chosen = md_table_columns(records, columns)
      cells = records.map do |record|
        attrs = record.attributes
        chosen.map { |col| attrs[col].nil? ? "" : format_md_value(attrs[col]).gsub(/[\r\n]+/, " ") }
      end
      widths = chosen.each_with_index.map do |col, index|
        [col.length, *cells.map { |row| row[index].length }].max
      end
      lines << chosen.each_with_index.map { |col, index| col.ljust(widths[index]) }.join("  ").rstrip
      lines << widths.map { |width| "-" * width }.join("  ")
      cells.each do |row|
        lines << row.each_with_index.map { |value, index| value.ljust(widths[index]) }.join("  ").rstrip
      end
    end
  end

  print lines.join("\n") + "\n"
  nil
end'''


def rails_console(root: Path, name: str, reference: str) -> dict:
    """Ruby that loads one row and the models a foreign key links to it.

    The script defines the printers, loads the row with ``find_by(reference:)``,
    prints a line of plus signs, then every loaded model. A line of equals
    signs follows, then ``print_text`` for the attributes a flow enters or
    uses to choose a step. Application also includes reference. A ``has_one`` or
    ``belongs_to`` is ``find_by``. A ``has_many`` is ``where``. A ``has_many :through`` is left out.
    """
    asked = " ".join((name or "").split())
    raw_reference = " ".join((reference or "").split())
    empty = {"code": "", "note": "", "message": "", "table": "", "reference": raw_reference}
    if not asked:
        return {**empty, "message": "Enter a table or model."}
    literal = _ruby_reference(raw_reference)
    if literal is None:
        message = "Enter a reference." if not raw_reference else "Reference must be text."
        return {**empty, "message": message}
    tables, edges, _, _ = _load(root)
    start = _match_focus(asked, tables)
    if not start:
        return {**empty, "message": f"No table or model named {asked}."}
    chosen = tables[start]
    root_class = _model_class(chosen)
    root_var = _underscore(root_class)
    root_key = _primary_key(chosen)
    lines = [f"{root_var} = {root_class}.find_by(reference: {literal})"]
    variables = [root_var]
    used = {root_var}
    links = _audit_links(start, tables, edges)
    for link in links:
        other = tables.get(link.other)
        if other is None:
            continue
        edge = _edge_for_link(start, link, edges)
        many = _link_many(edge, link)
        variable = _rails_variable(edge, link, other, many, used)
        other_class = _model_class(other)
        other_key = _primary_key(other)
        if link.fk_on == "root":
            filters = [(other_key, f"{root_var}.{link.column}")]
        else:
            filters = [(link.column, f"{root_var}.{root_key}")]
            if link.type_column and link.type_values:
                if len(link.type_values) == 1:
                    typed = _ruby_string(link.type_values[0])
                else:
                    typed = "[" + ", ".join(_ruby_string(value) for value in link.type_values) + "]"
                filters.append((link.type_column, typed))
        method = "where" if many else "find_by"
        args = ", ".join(f"{column}: {value}" for column, value in filters)
        lines.append(f"{variable} = {other_class}.{method}({args})")
        variables.append(variable)
    through = sorted({
        edge.label or edge.target
        for edge in edges
        if edge.kind == "through" and edge.source == start
    })
    note = _rails_note(root_class, raw_reference, through)
    if chosen.memory:
        note = (
            f"{root_class} is built in memory in this checkout as the questions are answered, "
            "then posted to the staff application, which stores the row. "
            f"Run this in the staff console to load {raw_reference}."
        )
    sections = ["\n".join(lines), 'puts "+" * 80', _print_calls(variables)]
    prints = _flow_prints(root, lines)
    if prints:
        sections.extend(['puts "=" * 80', prints])
    parts = [_PRINT_MARKDOWN, _silence("\n\n".join(sections))]
    return {
        "code": "\n\n".join(parts),
        "note": note,
        "message": "",
        "table": start,
        "reference": raw_reference,
    }


def _edge_for_link(root_name: str, link: _AuditLink, edges: list[_Edge]) -> _Edge | None:
    for edge in edges:
        if edge.column != link.column:
            continue
        if link.fk_on == "root" and edge.source == root_name and edge.target == link.other:
            return edge
        if link.fk_on == "other" and edge.source == link.other and (
            edge.target == root_name or edge.kind == "polymorphic"
        ):
            return edge
    return None


def _link_many(edge: _Edge | None, link: _AuditLink) -> bool:
    if link.fk_on == "root":
        return False
    if edge is None:
        return True
    if edge.has_one and not edge.has_many:
        return False
    return True


def _rails_variable(edge: _Edge | None, link: _AuditLink, other: _Table, many: bool, used: set[str]) -> str:
    name = ""
    if edge is not None and edge.kind != "polymorphic":
        if link.fk_on == "root" and edge.label:
            name = _first_name(edge.label)
        elif link.fk_on == "other" and edge.inverse:
            name = _first_name(edge.inverse)
    if not name:
        stem = _underscore(_model_class(other))
        name = _pluralize(stem) if many else stem
    return _unique_ruby_var(name, used, link.column)


def _first_name(value: str) -> str:
    return value.split(",")[0].strip()


def _unique_ruby_var(name: str, used: set[str], column: str = "") -> str:
    base = re.sub(r"[^0-9A-Za-z_]", "_", name).strip("_")
    if not base or base[0].isdigit():
        base = f"record_{base}"
    if base not in used:
        used.add(base)
        return base
    stem = column[: -len("_id")] if column.endswith("_id") else column
    qualified = f"{base}_{stem}" if stem and stem not in base else ""
    candidate = qualified or f"{base}_2"
    index = 2
    while candidate in used:
        candidate = f"{qualified or base}_{index}"
        index += 1
    used.add(candidate)
    return candidate


def _model_class(table: _Table) -> str:
    if table.models:
        return table.models[0].split("::")[-1]
    return _classify(_singularize(table.name))


def _ruby_reference(value: str) -> str | None:
    if not value or len(value) > 80 or any(ord(char) < 32 for char in value):
        return None
    return _ruby_string(value)


def _ruby_id(value: str) -> str | None:
    literal = _sql_id(value)
    if literal is None:
        return None
    if literal.startswith("'"):
        return _ruby_string(value)
    return literal


def _ruby_string(value: str) -> str:
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _silence(body: str) -> str:
    """Run the loads and printers without writing each query into the console."""
    indented = "\n".join(f"  {line}" if line else "" for line in body.splitlines())
    return "\n".join([
        "# The SQL log is hidden so it does not appear between the printed sections.",
        "ActiveRecord::Base.logger.silence do",
        indented,
        "end",
    ])


def _flow_prints(root: Path, lines: list[str]) -> str:
    """Printer calls for the columns a flow enters or uses to choose a step.

    Application always includes reference and income_period. The income page
    stores income_period even though no branch reads it. A loaded model that
    no flow writes or reads is left out of the selected-column prints.
    """
    from rag.flows import flow_columns

    fields = flow_columns(root)
    prints = []
    for line in lines:
        match = re.match(r"^(\w+) = ([A-Z]\w*)\.(?:find_by|where)\(", line)
        if not match:
            continue
        variable, class_name = match.group(1), match.group(2)
        columns = list(fields.get(class_name, []))
        if class_name == "Application":
            columns = ["reference", *[name for name in columns if name not in {"reference", "income_period"}]]
            if "income" in columns:
                columns.insert(columns.index("income") + 1, "income_period")
            else:
                columns.append("income_period")
        elif not columns:
            continue
        prints.append(f'print_text("{variable}", {variable}, %w[{" ".join(columns)}])')
    return "\n".join(prints)


def _print_calls(variables: list[str]) -> str:
    """The closing call that prints every variable the script assigned."""
    rows: list[str] = []
    line = "  "
    for name in variables:
        addition = name if line == "  " else f" {name}"
        if line != "  " and len(line) + len(addition) > 80:
            rows.append(line)
            line = f"  {name}"
        else:
            line += addition
    if line.strip():
        rows.append(line)
    listed = "\n".join(rows)
    return (
        "%i[\n"
        f"{listed}\n"
        "].each do |var_name|\n"
        "  record = binding.local_variable_get(var_name)\n"
        "  # To get md output to work, copy the text from the console into a text file,\n"
        "  # then copy it again and paste it into a Jira comment so it formats automatically.\n"
        "  # print_md_vertical(var_name, record)\n"
        "  # print_csv(var_name, record)\n"
        "  # print_text_rows(var_name, record)\n"
        "  print_text(var_name, record)\n"
        "end"
    )


def _rails_note(model: str, record_id: str, through: list[str]) -> str:
    parts = [
        f"Console code for {model} {record_id} and the models a foreign key links to it.",
        "find_by loads one row. where loads every row of a has_many.",
        "A line of plus signs is printed, then every loaded model.",
        "A line of equals signs follows, then print_text for the attributes a flow enters or uses to choose a step, and the attributes a calculation reads or stores.",
        "Application also includes reference and income_period. The income page stores income_period even though no branch reads it.",
        "ActiveRecord::Base.logger.silence hides the SQL log so it does not appear between the printed sections.",
        "Each printer prints every column unless a column list is passed, such as %w[id reference].",
        "A decimal such as 0.16e5 is written as 16,000.",
        "print_md_vertical, print_csv, and print_text_rows are commented out.",
        "print_text_rows writes a header and one spaced line per record.",
        "Markdown formats in a Jira comment after the console text is copied into a text file and copied again.",
    ]
    if len(through) == 1:
        parts.append(f"{through[0]} is reached through another table and is left out.")
    elif through:
        parts.append(f"{_english_list(through)} are reached through another table and are left out.")
    return " ".join(parts)


def _audit_links(root_name: str, tables: dict[str, _Table], edges: list[_Edge]) -> list[_AuditLink]:
    root = tables[root_name]
    owners = set(root.models)
    links: list[_AuditLink] = []
    for edge in edges:
        if edge.kind == "polymorphic":
            child = tables.get(edge.source)
            interface = tables.get(edge.target)
            if child is None or interface is None or not interface.polymorphic or not edge.column:
                continue
            types = tuple(sorted(model for model in interface.models if model in owners))
            if not types:
                continue
            type_column = f"{edge.column[: -len('_id')]}_type" if edge.column.endswith("_id") else ""
            links.append(_AuditLink(child.name, edge.column, "other", type_column, types))
            continue
        if edge.kind not in {"many", "one"} or not edge.column:
            continue
        source = tables.get(edge.source)
        target = tables.get(edge.target)
        if source is None or target is None or source.polymorphic or target.polymorphic:
            continue
        if edge.source == root_name and edge.target == root_name:
            links.append(_AuditLink(root_name, edge.column, "root"))
            links.append(_AuditLink(root_name, edge.column, "other"))
        elif edge.source == root_name:
            links.append(_AuditLink(edge.target, edge.column, "root"))
        elif edge.target == root_name:
            links.append(_AuditLink(edge.source, edge.column, "other"))
    links.sort(key=lambda item: (item.other, item.column, item.fk_on != "root", item.type_values))
    return links


def _name_audit_links(links: list[_AuditLink]) -> None:
    grouped: dict[str, list[_AuditLink]] = {}
    for link in links:
        grouped.setdefault(link.other, []).append(link)
    for other, group in grouped.items():
        qualify = len(group) > 1
        for link in group:
            link.label = f"{other}({link.column})" if qualify else other


def _audit_skipped(root: _Table, links: list[_AuditLink], tables: dict[str, _Table]) -> list[str]:
    names = []
    for link in links:
        if link.other == root.name or link.other in names:
            continue
        other = tables.get(link.other)
        if other is not None and not _has_audit_time(other):
            names.append(link.other)
    return names


def _qualified_links(links: list[_AuditLink], tables: dict[str, _Table]) -> list[tuple[str, list[str]]]:
    grouped: dict[str, list[str]] = {}
    for link in links:
        other = tables.get(link.other)
        if other is None or not _has_audit_time(other) or "(" not in link.label:
            continue
        columns = grouped.setdefault(link.other, [])
        if link.column not in columns:
            columns.append(link.column)
    return [(name, columns) for name, columns in grouped.items()]


def _audit_root_branches(table: _Table, literal: str) -> list[str]:
    key = _primary_key(table)
    return _audit_time_parts(table.name, "", table.name, table, table.name, key, literal, "")


def _audit_link_branches(root: _Table, other: _Table, link: _AuditLink, literal: str) -> list[str]:
    alias = "linked" if other.name == root.name else ""
    selected = alias or other.name
    root_key = _primary_key(root)
    root_sql = _sql_name(root.name)
    other_sql = _sql_name(selected)
    if link.fk_on == "other":
        join_on = f"{other_sql}.{_sql_name(link.column)} = {root_sql}.{_sql_name(root_key)}"
    else:
        join_on = f"{root_sql}.{_sql_name(link.column)} = {other_sql}.{_sql_name(_primary_key(other))}"
    if link.type_column and link.type_values:
        typed = f"{other_sql}.{_sql_name(link.type_column)}"
        if len(link.type_values) == 1:
            join_on += f" AND {typed} = {_sql_string(link.type_values[0])}"
        else:
            listed = ", ".join(_sql_string(value) for value in link.type_values)
            join_on += f" AND {typed} IN ({listed})"
    return _audit_time_parts(other.name, alias, link.label, other, root.name, root_key, literal, join_on)


def _audit_time_parts(
    table: str,
    alias: str,
    label: str,
    timed: _Table,
    where_table: str,
    where_key: str,
    literal: str,
    join_on: str,
) -> list[str]:
    return [
        _audit_part(table, alias, label, action, column, timed, where_table, where_key, literal, join_on, extra)
        for action, column, extra in _audit_moments(timed)
    ]


def _audit_part(
    table: str,
    alias: str,
    label: str,
    action: str,
    time_column: str,
    timed: _Table,
    where_table: str,
    where_key: str,
    literal: str,
    join_on: str,
    extra: str = "",
) -> str:
    selected = alias or table
    lines = [
        "SELECT "
        f"{_sql_name(selected)}.{_sql_name(_primary_key(timed))}, "
        f"{_sql_string(label)} AS tablename, "
        f"{_sql_string(action)} AS action, "
        f"{_sql_name(selected)}.{_sql_name(time_column)} AS Date_Time",
        "FROM " + (f"{_sql_name(table)} AS {alias}" if alias else _sql_name(table)),
    ]
    if join_on:
        lines.append(f"INNER JOIN {_sql_name(where_table)} ON {join_on}")
    lines.append(f"WHERE {_sql_name(where_table)}.{_sql_name(where_key)} = {literal}")
    if extra == "differs":
        lines.append(f"  AND {_sql_name(selected)}.created_at <> {_sql_name(selected)}.updated_at")
    elif extra == "present":
        lines.append(f"  AND {_sql_name(selected)}.{_sql_name(time_column)} IS NOT NULL")
    return "\n".join(lines)


def _audit_moments(table: _Table) -> list[tuple[str, str, str]]:
    """Action, column, and filter for each time the audit reads, in schema order.

    ``created`` and ``updated`` keep those names. ``updated`` is kept only when it
    differs from ``created``. Every other datetime or timestamp is kept when it has a
    value. A trailing ``_at`` is removed from the action. A date column is left out.
    """
    names = {column.name for column in table.columns}
    moments: list[tuple[str, str, str]] = []
    if "created_at" in names and _column_type(table, "created_at") in _AUDIT_TIME_TYPES:
        moments.append((_audit_action("created_at"), "created_at", ""))
    if "updated_at" in names and _column_type(table, "updated_at") in _AUDIT_TIME_TYPES:
        moments.append((_audit_action("updated_at"), "updated_at", "differs" if "created_at" in names else "present"))
    for column in table.columns:
        if column.name in _TIMESTAMPS or column.type_name not in _AUDIT_TIME_TYPES:
            continue
        moments.append((_audit_action(column.name), column.name, "present"))
    return moments


def _audit_action(name: str) -> str:
    """The action label. A trailing ``_at`` is removed, and the rest of the name stays."""
    if name.endswith("_at") and len(name) > 3:
        return name[: -len("_at")]
    return name


def _column_type(table: _Table, name: str) -> str:
    for column in table.columns:
        if column.name == name:
            return column.type_name
    return ""


def _has_audit_time(table: _Table) -> bool:
    return bool(_audit_moments(table))


def _audit_note(
    table: str,
    record_id: str,
    recorded: bool,
    qualified: list[tuple[str, list[str]]],
    skipped: list[str],
) -> str:
    parts = [
        f"Times for {table} {record_id} and the tables linked to it by a foreign key.",
        "Each part reads created_at, updated_at when it differs, and any other datetime or timestamp.",
        "A date column such as date_of_birth is left out.",
    ]
    if not recorded:
        parts.append(f"{table} has no datetime or timestamp, so the row itself is left out.")
    for name, columns in qualified:
        parts.append(f"{name} is reached by {_english_list(columns)}, so each link is named.")
    if len(skipped) == 1:
        parts.append(f"{skipped[0]} has no datetime or timestamp and is left out.")
    elif skipped:
        parts.append(f"{_english_list(skipped)} have no datetime or timestamp and are left out.")
    return " ".join(parts)


def _english_list(items: list[str]) -> str:
    if len(items) == 1:
        return items[0]
    if len(items) == 2:
        return f"{items[0]} and {items[1]}"
    return ", ".join(items[:-1]) + ", and " + items[-1]


def _has_column(table: _Table, name: str) -> bool:
    return any(column.name == name for column in table.columns)


def _sql_id(value: str) -> str | None:
    if re.fullmatch(r"0|[1-9][0-9]{0,18}", value):
        return value
    if re.fullmatch(
        r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}",
        value,
    ):
        return _sql_string(value)
    return None


def _sql_string(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def _load(root: Path) -> tuple[dict[str, _Table], list[_Edge], int, bool]:
    schema_path = root / "db" / "schema.rb"
    schema_text = ""
    if schema_path.is_file() and schema_path.stat().st_size <= 1_000_000:
        schema_text = schema_path.read_text(encoding="utf-8", errors="replace")
    tables = _parse_schema(schema_text, "db/schema.rb") if schema_text else {}
    models = _parse_models(root)
    _attach_models(tables, models)
    edges, unresolved = _associations(tables, models, "db/schema.rb")
    if not tables:
        tables = _memory_tables(root)
        edges, unresolved = [], 0
    _mark_references(tables, edges)
    return tables, edges, unresolved, bool(schema_text)


def _join_steps(start: str, finish: str, tables: dict[str, _Table], edges: list[_Edge]) -> list[tuple] | None:
    hops: dict[str, list[tuple]] = {}
    for edge in edges:
        if edge.kind not in {"many", "one"} or not edge.column:
            continue
        if edge.source not in tables or edge.target not in tables:
            continue
        spec = (
            edge.source,
            edge.column,
            edge.target,
            _primary_key(tables[edge.target]),
            edge.optional,
        )
        hops.setdefault(edge.source, []).append((edge.target, spec))
        hops.setdefault(edge.target, []).append((edge.source, spec))
    grouped: dict[str, dict[str, list[tuple]]] = {}
    for origin, links in hops.items():
        by_arrival: dict[str, list[tuple]] = {}
        for arrival, spec in links:
            by_arrival.setdefault(arrival, []).append(spec)
        grouped[origin] = by_arrival
    seen = {start}
    previous: dict[str, tuple] = {}
    queue = [start]
    while queue:
        current = queue.pop(0)
        neighbours = []
        for arrival, specs in grouped.get(current, {}).items():
            chosen, alternatives = _prefer_foreign_key(specs)
            neighbours.append((arrival, chosen, alternatives))
        neighbours.sort(key=lambda item: (item[1][1] != f"{_singularize(item[1][2])}_id", item[0], item[1][1]))
        for arrival, chosen, alternatives in neighbours:
            if arrival in seen:
                continue
            seen.add(arrival)
            previous[arrival] = (current, chosen, alternatives)
            if arrival == finish:
                queue = []
                break
            queue.append(arrival)
    if finish not in previous:
        return None
    steps = []
    cursor = finish
    while cursor != start:
        origin, chosen, alternatives = previous[cursor]
        steps.append((cursor, chosen, alternatives))
        cursor = origin
    steps.reverse()
    return steps


def _prefer_foreign_key(specs: list[tuple]) -> tuple[tuple, list[tuple]]:
    def rank(spec: tuple) -> tuple:
        conventional = f"{_singularize(spec[2])}_id"
        return (0 if spec[1] == conventional else 1, spec[1])

    ordered = sorted(specs, key=rank)
    chosen = ordered[0]
    alternatives = [spec for spec in ordered[1:] if spec[1] != chosen[1]]
    return chosen, alternatives


def _primary_key(table: _Table) -> str:
    for column in table.columns:
        if column.primary:
            return column.name
    return "id"


def _render_join(start: str, steps: list[tuple]) -> str:
    lines = ["SELECT *", f"FROM {_sql_name(start)}"]
    for _arrival, spec, _alternatives in steps:
        fk_table, fk_column, pk_table, pk, _optional = spec
        lines.append(
            "INNER JOIN "
            f"{_sql_name(_arrival)} ON {_sql_name(fk_table)}.{_sql_name(fk_column)} = {_sql_name(pk_table)}.{_sql_name(pk)}"
        )
    return "\n".join(lines)


def _join_note(steps: list[tuple]) -> str:
    notes: list[str] = []
    between = [arrival for arrival, _spec, _alternatives in steps[:-1]]
    if len(between) == 1:
        notes.append(f"The join passes through {between[0]}.")
    elif between:
        notes.append(f"The join passes through {', '.join(between)}.")
    for _arrival, spec, alternatives in steps:
        fk_table, fk_column, pk_table, _pk, optional = spec
        if optional:
            notes.append(f"{fk_table}.{fk_column} is optional.")
        for other in alternatives:
            notes.append(f"{fk_table}.{fk_column} was used. {other[0]}.{other[1]} also points at {pk_table}.")
    return " ".join(notes)


def _sql_name(name: str) -> str:
    if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name):
        return name
    return '"' + name.replace('"', '""') + '"'


def _present(table: _Table, focused_view: bool, chosen: str) -> dict:
    # A focused table shows a few more columns than its neighbours. The rest
    # stay counted in ``more`` so a hub such as Application does not become a poster.
    cap = 12 if focused_view and table.name == chosen else _COLUMN_CAP
    if table.polymorphic or table.memory:
        shown, more = table.columns, 0
    else:
        shown, more = _overview(table.columns, cap)
    return table.as_dict(shown, more, bool(chosen) and table.name == chosen)


def _overview(columns: list[_Column], cap: int = _COLUMN_CAP) -> tuple[list[_Column], int]:
    keys = [
        column for column in columns
        if column.primary or column.references or column.name.endswith("_id") or column.name.endswith("_type")
    ]
    others = [column for column in columns if column not in keys and column.name not in _TIMESTAMPS]
    hidden = [column for column in columns if column not in keys and column not in others]
    extra = others[:cap]
    return keys + extra, len(others[cap:]) + len(hidden)


def _subtitle(table: _Table) -> str:
    if table.polymorphic:
        names = ", ".join(table.models)
        return f"polymorphic: {names}" if names else "polymorphic"
    return ", ".join(table.models)


def _note(has_schema: bool, has_tables: bool, unresolved: int, memory: bool = False) -> str:
    if memory:
        return _memory_note()
    if not has_tables:
        if has_schema:
            return "The schema has no application tables."
        return "This checkout has no ActiveRecord models and no db/schema.rb."
    if has_schema:
        text = "Tables come from db/schema.rb and the ActiveRecord models. Framework tables are left out."
    else:
        text = "No db/schema.rb was found, so the tables come from the models and have no columns."
    if unresolved == 1:
        text += " 1 association was left out because its table is not in this checkout."
    elif unresolved:
        text += f" {unresolved} associations were left out because their tables are not in this checkout."
    return text


def _label(table: _Table) -> str:
    if table.models:
        return table.models[0]
    return table.name


def _match_focus(asked: str, tables: dict[str, _Table]) -> str:
    key = asked.lower().replace(" ", "").replace("_", "")
    exact_table = ""
    exact_model = ""
    for table in tables.values():
        if table.polymorphic:
            continue
        if _compact(table.name) == key:
            exact_table = table.name
        for model in table.models:
            if _compact(model) == key:
                exact_model = table.name
    return exact_table or exact_model


def _compact(value: str) -> str:
    return value.lower().replace("_", "")


def _search_key(value: str) -> str:
    return value.lower().replace("_", "").replace(" ", "")


def _column_note(has_schema: bool, memory: bool = False) -> str:
    if memory:
        return "Columns are the attributes declared on the in-memory model. This checkout has no db/schema.rb."
    if not has_schema:
        return "No db/schema.rb was found, so there are no columns to search."
    return "Columns come from db/schema.rb. Framework tables are left out."


def _memory_note() -> str:
    return (
        "This checkout has no database. The model is built in memory as the questions are answered, "
        "then posted to the staff application, which stores the row."
    )


_ACTIVE_TYPES = {
    "boolean": "boolean",
    "integer": "integer",
    "string": "string",
    "date": "date",
    "datetime": "datetime",
    "decimal": "decimal",
    "float": "float",
    "hash_value": "jsonb",
}


def _memory_tables(root: Path) -> dict[str, _Table]:
    """ActiveModel classes that hold answers when the checkout has no database."""
    folder = root / "app" / "models"
    tables: dict[str, _Table] = {}
    if not folder.is_dir():
        return tables
    for path in sorted(folder.rglob("*.rb")):
        relative = path.relative_to(root).as_posix()
        if "/forms/" in f"/{relative}" or "/concerns/" in f"/{relative}":
            continue
        if not path.is_file() or path.stat().st_size > 500_000:
            continue
        table = _memory_table(path.read_text(encoding="utf-8", errors="replace"), relative)
        if table and table.name not in tables:
            tables[table.name] = table
    return tables


def _memory_table(text: str, path: str) -> _Table | None:
    class_name = ""
    class_line = 1
    active = False
    columns: list[_Column] = []
    depth = 0
    class_depth: int | None = None
    for number, raw in enumerate(text.splitlines(), start=1):
        code = _strip_comment(raw).strip()
        if class_depth is None and code:
            match = re.match(r"^class\s+(\w+)\b", code)
            if match:
                class_name = match.group(1)
                class_line = number
                class_depth = depth
        elif class_depth is not None and depth == class_depth + 1 and code:
            if re.match(r"^include\s+ActiveModel::Model\b", code):
                active = True
            attribute = re.match(r"^attribute\s+:(\w+)\s*,\s*:(\w+)", code)
            if attribute:
                columns.append(_Column(
                    name=attribute.group(1),
                    type_name=_ACTIVE_TYPES.get(attribute.group(2), "string"),
                    path=path,
                    line=number,
                ))
        if code:
            depth += len(_OPEN.findall(code)) + code.count("{")
            depth -= len(_CLOSE.findall(code)) + code.count("}")
            if depth < 0:
                depth = 0
        if class_depth is not None and depth <= class_depth and number > class_line:
            break
    if not active or not class_name or not columns:
        return None
    return _Table(
        name=_pluralize(_underscore(class_name)),
        path=path,
        line=class_line,
        columns=columns,
        models=[class_name],
        memory=True,
    )


def _focus(tables: dict[str, _Table], edges: list[_Edge], chosen: str) -> tuple[dict[str, _Table], list[_Edge]]:
    keep = {chosen}
    models = set(tables[chosen].models)
    for edge in edges:
        if edge.source == chosen or edge.target == chosen:
            keep.add(edge.source)
            keep.add(edge.target)
        elif edge.kind == "polymorphic" and edge.target in tables:
            if models.intersection(tables[edge.target].models):
                keep.add(edge.source)
                keep.add(edge.target)
    kept = {name: table for name, table in tables.items() if name in keep}
    return kept, [edge for edge in edges if edge.source in keep and edge.target in keep]


def _parse_schema(text: str, path: str) -> dict[str, _Table]:
    tables: dict[str, _Table] = {}
    current: _Table | None = None
    for number, raw in enumerate(text.splitlines(), start=1):
        line = _strip_comment(raw).strip()
        if current is None:
            match = _CREATE.match(line)
            if match is None:
                foreign = _FOREIGN.match(line)
                if foreign is not None:
                    _add_foreign_key(tables, foreign, path, number)
                continue
            name = match.group("name")
            if _framework(name):
                current = _Table(name="__skip__")
                continue
            current = _Table(name=name, path=path, line=number)
            primary = _implicit_primary_key(match.group("opts"))
            if primary is not None:
                current.columns.append(_Column(primary[0], primary[1], primary=True, null=False, line=number, path=path))
            continue
        if line == "end":
            if current.name != "__skip__":
                tables[current.name] = current
            current = None
            continue
        if current.name == "__skip__":
            continue
        column = _COLUMN.match(line)
        if column is None:
            continue
        name = column.group("name")
        if any(item.name == name for item in current.columns):
            continue
        current.columns.append(_Column(
            name,
            column.group("type"),
            null="null: false" not in line,
            line=number,
            path=path,
        ))
    return tables


def _implicit_primary_key(options: str) -> tuple[str, str] | None:
    if re.search(r"\bid:\s*false\b", options):
        return None
    name = "id"
    named = re.search(r'primary_key:\s*"([^"]+)"', options)
    if named:
        name = named.group(1)
    kind = re.search(r"\bid:\s*:(\w+)", options)
    return name, kind.group(1) if kind else "bigint"


def _add_foreign_key(tables: dict[str, _Table], match: re.Match[str], path: str, line: int) -> None:
    source = match.group("from")
    target = match.group("to")
    if source not in tables or _framework(target):
        return
    column_name = _FOREIGN_COLUMN.search(match.group("rest"))
    column = column_name.group(1) if column_name else f"{_singularize(target)}_id"
    for item in tables[source].columns:
        if item.name == column:
            item.references = target
            return
    tables[source].columns.append(_Column(column, "bigint", null=True, references=target, line=line, path=path))
    # The foreign key is declared, even when the column line was not recognised.
    _ = (path, line)


def _parse_models(root: Path) -> dict[str, _Model]:
    folder = root / "app" / "models"
    models: dict[str, _Model] = {}
    if not folder.is_dir():
        return models
    for path in sorted(folder.rglob("*.rb")):
        if not path.is_file() or path.stat().st_size > 500_000:
            continue
        relative = path.relative_to(root).as_posix()
        _parse_model_file(path.read_text(encoding="utf-8", errors="replace"), relative, models)
    return models


def _parse_model_file(text: str, path: str, models: dict[str, _Model]) -> None:
    current: _Model | None = None
    class_depth = 0
    depth = 0
    for number, raw in enumerate(text.splitlines(), start=1):
        code = _strip_comment(raw).strip()
        if code and current is not None and depth == class_depth + 1:
            table_name = _TABLE_NAME.search(code)
            if table_name:
                current.table_name = table_name.group(1)
            elif "self.abstract_class" in code and "true" in code:
                current.abstract = True
            else:
                association = _ASSOC.match(code)
                if association:
                    current_associations(current).append({
                        "kind": association.group("kind"),
                        "name": association.group("name"),
                        "code": code,
                        "path": path,
                        "line": number,
                    })
        if code and current is None:
            match = _CLASS.match(code)
            if match:
                name = match.group("name")
                parent = match.group("parent")
                existing = models.get(name)
                # A form object can reuse a model name, as Forms::Evidence::HmrcCheck
                # does. The ActiveRecord class is the one that stores a table.
                current = _Model(name, parent, path, number)
                if existing is None or (_is_root(parent) and not _is_root(existing.parent)):
                    models[name] = current
                class_depth = depth
        if code:
            depth += len(_OPEN.findall(code)) + code.count("{")
            depth -= len(_CLOSE.findall(code)) + code.count("}")
            if depth < 0:
                depth = 0
        if current is not None and depth <= class_depth:
            current = None


def current_associations(model: _Model) -> list[dict]:
    associations = getattr(model, "associations", None)
    if associations is None:
        associations = []
        setattr(model, "associations", associations)
    return associations


def _attach_models(tables: dict[str, _Table], models: dict[str, _Model]) -> None:
    grouped: dict[str, list[_Model]] = {}
    for model in models.values():
        if model.abstract or _is_root(model.name) or not _record_chain(model, models):
            continue
        table_name = _table_for(model.name, models)
        if not table_name or _framework(table_name):
            continue
        grouped.setdefault(table_name, []).append(model)
    for table_name, group in grouped.items():
        group.sort(key=lambda model: (_model_rank(model, table_name), model.name))
        table = tables.get(table_name)
        if table is None:
            primary = group[0]
            table = _Table(name=table_name, path=primary.path, line=primary.line)
            tables[table_name] = table
        elif not table.path or table.path.endswith("schema.rb"):
            primary = group[0]
            if primary.path:
                table.path = primary.path
                table.line = primary.line
        table.models = [model.name for model in group]


def _model_rank(model: _Model, table_name: str) -> int:
    if model.table_name == table_name:
        return 0
    if not model.table_name and _tableize(model.name) == table_name and _is_root(model.parent):
        return 0
    return 1


def _associations(
    tables: dict[str, _Table],
    models: dict[str, _Model],
    schema_path: str,
) -> tuple[list[_Edge], int]:
    merged: dict[tuple[str, str, str], _Edge] = {}
    through: list[_Edge] = []
    polymorphic: dict[str, _Table] = {}
    unresolved = 0
    declared = [
        (model, item)
        for model in models.values()
        if _record_chain(model, models) and not model.abstract and not _is_root(model.name)
        for item in current_associations(model)
    ]
    for model, item in declared:
        if item["kind"] == "belongs_to" and "polymorphic: true" in item["code"]:
            _polymorphic_belongs(model, item, tables, models, polymorphic, merged)
            continue
        if item.get("kind") in {"has_many", "has_one"} and _option_symbol(item["code"], "as"):
            _polymorphic_inverse(model, item, tables, models, polymorphic, merged)
            continue
        source = _table_for(model.name, models)
        if not source or _framework(source):
            continue
        target = _association_table(item, tables, models)
        if item["kind"] in {"has_many", "has_one"} and _option_symbol(item["code"], "through"):
            if target and target in tables and source in tables and not _framework(target):
                through.append(_Edge(
                    source,
                    target,
                    "through",
                    item["name"],
                    through=_option_symbol(item["code"], "through"),
                    path=item["path"],
                    line=item["line"],
                ))
            else:
                unresolved += 1
            continue
        if not target or target not in tables or _framework(target) or source not in tables:
            unresolved += 1
            continue
        if item["kind"] == "has_and_belongs_to_many":
            through.append(_Edge(
                source,
                target,
                "many_to_many",
                item["name"],
                path=item["path"],
                line=item["line"],
            ))
            continue
        _merge_direct(merged, model, item, source, target, models)
    for name, table in polymorphic.items():
        tables[name] = table
    _foreign_key_edges(tables, merged, schema_path)
    edges = list(merged.values()) + through
    return edges, unresolved


def _foreign_key_edges(tables: dict[str, _Table], merged: dict[tuple[str, str, str], _Edge], path: str) -> None:
    """A foreign key in the schema is an association even when no model declares it."""
    for table in tables.values():
        for column in table.columns:
            if not column.references or column.references not in tables or _framework(column.references):
                continue
            key = (table.name, column.references, column.name)
            if key in merged:
                continue
            label = column.name[: -len("_id")] if column.name.endswith("_id") else column.name
            merged[key] = _Edge(
                table.name,
                column.references,
                "many",
                _singularize(label),
                column=column.name,
                path=table.path or path,
                line=table.line,
            )


def _polymorphic_belongs(model, item, tables, models, polymorphic, merged) -> None:
    source = _table_for(model.name, models)
    if not source or source not in tables:
        return
    interface = item["name"]
    node = f"poly:{interface}"
    if node not in polymorphic:
        polymorphic[node] = _Table(name=node, polymorphic=True, path=item["path"], line=item["line"])
    key = (source, node, interface)
    merged[key] = _Edge(
        source,
        node,
        "polymorphic",
        interface,
        column=f"{interface}_id",
        path=item["path"],
        line=item["line"],
    )


def _polymorphic_inverse(model, item, tables, models, polymorphic, merged) -> None:
    interface = _option_symbol(item["code"], "as")
    node = f"poly:{interface}"
    if node not in polymorphic:
        polymorphic[node] = _Table(name=node, polymorphic=True, path=item["path"], line=item["line"])
    owner = _table_for(model.name, models)
    if owner and model.name not in polymorphic[node].models:
        polymorphic[node].models.append(model.name)
    other = _class_named(_classify(_singularize(item["name"])), models)
    if other is None:
        return
    source = _table_for(other.name, models)
    if not source or source not in tables:
        return
    key = (source, node, interface)
    if key not in merged:
        merged[key] = _Edge(
            source,
            node,
            "polymorphic",
            interface,
            column=f"{interface}_id",
            path=item["path"],
            line=item["line"],
        )


def _merge_direct(merged, model, item, source: str, target: str, models: dict[str, _Model]) -> None:
    if item["kind"] == "belongs_to":
        column = _foreign_key(item["code"]) or f"{item['name']}_id"
        owner_table = source
        other_table = target
        belongs_name = item["name"]
        inverse_name = ""
        has_one = False
        has_many = False
    else:
        column = _foreign_key(item["code"]) or f"{_singularize(source)}_id"
        owner_table = target
        other_table = source
        belongs_name = ""
        inverse_name = item["name"]
        has_one = item["kind"] == "has_one"
        has_many = item["kind"] == "has_many"
    key = (owner_table, other_table, column)
    edge = merged.get(key)
    optional = _optional(item["code"])
    if edge is None:
        edge = _Edge(
            owner_table,
            other_table,
            "many",
            belongs_name or _singularize(column[: -len("_id")]) if column.endswith("_id") else column,
            inverse=inverse_name,
            column=column,
            optional=bool(optional),
            path=item["path"],
            line=item["line"],
            has_many=has_many,
            has_one=has_one,
        )
        _set_kind(edge)
        merged[key] = edge
        return
    if belongs_name and belongs_name not in _split(edge.label):
        edge.label = ", ".join(part for part in (edge.label, belongs_name) if part)
        edge.path = item["path"]
        edge.line = item["line"]
    if inverse_name and inverse_name not in _split(edge.inverse):
        edge.inverse = ", ".join(part for part in (edge.inverse, inverse_name) if part)
    edge.has_many = edge.has_many or has_many
    edge.has_one = edge.has_one or has_one
    _set_kind(edge)
    if optional is True:
        edge.optional = True
    _ = model


def _set_kind(edge: _Edge) -> None:
    # A belongs_to on its own is many-to-one. has_one narrows that to one-to-one
    # unless a has_many uses the same foreign key.
    edge.kind = "many" if edge.has_many or not edge.has_one else "one"


def _split(value: str) -> list[str]:
    return [part.strip() for part in value.split(",") if part.strip()]


def _association_table(item: dict, tables: dict[str, _Table], models: dict[str, _Model]) -> str:
    named = _CLASS_NAME.search(item["code"])
    if named:
        class_name = named.group(1) or named.group(2)
        return _table_for(class_name.split("::")[-1], models) or ""
    if item["name"] in tables:
        return item["name"]
    candidate = _classify(_singularize(item["name"]))
    if candidate in models or _class_named(candidate, models) is not None:
        return _table_for(candidate, models) or ""
    table_name = _tableize(candidate)
    if table_name in tables:
        return table_name
    return ""


def _mark_references(tables: dict[str, _Table], edges: list[_Edge]) -> None:
    for edge in edges:
        if not edge.column or edge.kind in {"through", "polymorphic", "many_to_many"}:
            continue
        table = tables.get(edge.source)
        if table is None:
            continue
        for column in table.columns:
            if column.name == edge.column:
                column.references = edge.target


def _table_for(class_name: str, models: dict[str, _Model]) -> str:
    seen: set[str] = set()
    current = class_name.split("::")[-1]
    while current and current not in seen:
        seen.add(current)
        if _is_root(current):
            return ""
        model = models.get(current)
        if model is None:
            return _tableize(current)
        if model.table_name:
            return model.table_name
        if model.abstract or _is_root(model.parent):
            return _tableize(current)
        current = model.parent.split("::")[-1]
    return ""


def _record_chain(model: _Model, models: dict[str, _Model]) -> bool:
    seen: set[str] = set()
    current = model
    while current and current.name not in seen:
        seen.add(current.name)
        if _is_root(current.parent):
            return True
        parent = models.get(current.parent.split("::")[-1])
        if parent is None:
            return False
        current = parent
    return False


def _class_named(name: str, models: dict[str, _Model]) -> _Model | None:
    found = models.get(name)
    if found is not None:
        return found
    return models.get(name.split("::")[-1])


def _is_root(name: str) -> bool:
    return name in _ROOTS or name.endswith("::ApplicationRecord")


def _framework(name: str) -> bool:
    return name in _FRAMEWORK_NAMES or name.startswith(_FRAMEWORK_PREFIXES)


def _foreign_key(code: str) -> str:
    match = _FOREIGN_KEY.search(code)
    if match is None:
        return ""
    return match.group("quoted") or match.group("symbol") or ""


def _option_symbol(code: str, key: str) -> str:
    match = re.search(rf"{key}:\s*:(\w+)", code)
    return match.group(1) if match else ""


def _optional(code: str) -> bool | None:
    match = re.search(r"optional:\s*(true|false)", code)
    if match is None:
        return None
    return match.group(1) == "true"


def _tableize(class_name: str) -> str:
    return _pluralize(_underscore(class_name.split("::")[-1]))


def _underscore(name: str) -> str:
    underscored = re.sub(r"(?<=[A-Z])(?=[A-Z][a-z])", "_", name)
    underscored = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "_", underscored)
    return underscored.lower()


def _pluralize(word: str) -> str:
    if "_" in word:
        head, _, tail = word.rpartition("_")
        return f"{head}_{_pluralize(tail)}"
    if word in _IRREGULAR_PLURAL:
        return _IRREGULAR_PLURAL[word]
    if word.endswith("y") and len(word) > 1 and word[-2] not in "aeiou":
        return word[:-1] + "ies"
    if word.endswith(("s", "x", "z", "ch", "sh")):
        return word + "es"
    return word + "s"


def _singularize(word: str) -> str:
    if "_" in word:
        head, _, tail = word.rpartition("_")
        return f"{head}_{_singularize(tail)}"
    if word in _IRREGULAR_SINGULAR:
        return _IRREGULAR_SINGULAR[word]
    if word.endswith("ies") and len(word) > 3:
        return word[:-3] + "y"
    if word.endswith(("ches", "shes", "sses", "xes", "zes")):
        return word[:-2]
    if word.endswith("s") and not word.endswith("ss"):
        return word[:-1]
    return word


def _classify(word: str) -> str:
    return "".join(part.capitalize() for part in word.split("_") if part)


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
