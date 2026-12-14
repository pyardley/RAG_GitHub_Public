"""End-to-end flow charts for an indexed checkout.

Three readers share one chart. An application that lists its questions in
``config/settings.yml``, or sends the next page with ``redirect_to``, is read
from those files. A test suite that describes screens as page objects is read
from the page objects and the journey that clicks through them. An application
that chooses the next step in a decision tree is read from that tree. A path
starts at that step. With no path, and no other journey, the opening step is
used. None of the readers names a repository. Each uses
the checkout of the indexed commit, so the chart stays with that commit. A box
links to the file that implements the step.
"""

from __future__ import annotations

import re
from pathlib import Path

_NAV_ITEM = re.compile(r"^[ \t]+-[ \t]+:([A-Za-z0-9_]+)\s*(?:#.*)?$")
_QUESTION_KEY = re.compile(r"^    ([a-z0-9_]+):\s*(?:#.*)?$")
_QUESTION_TEXT = re.compile(r"^      text:\s+(\S.*?)\s*$")
_IF_ELSE = re.compile(
    r"if\b[^\n]*\n\s*:([A-Za-z0-9_]+)\s*\n\s*else\s*\n\s*:([A-Za-z0-9_]+)\b",
    re.M,
)
_TERNARY = re.compile(
    r"(\w+):\s*@online_application\.\w+\s*\?\s*:(\w+)\s*:\s*:(\w+)"
)
_SYMBOL = re.compile(r":([A-Za-z0-9_]+)")

# Suffix ids that a question symbol must not collide with.
_RESERVED = {"home", "checklist", "summary", "submit", "confirmation", "refund", "finish"}

_UNMAPPED = "No end-to-end journey was found in this repository."


def charts_for(root: Path, start: str | None = None) -> list[dict]:
    """Flow charts found in a checkout. An empty list means nothing was found.

    ``start`` is a step path such as ``/steps/opening/start_or_continue``. When
    it names a screen whose controller has a decision tree, that journey is added.
    With no path, and no other journey, the opening step is used.
    """
    if not root.is_dir():
        return []
    charts: list[dict] = []
    public = public_chart(root)
    if public:
        charts.append(public)
    charts.extend(staff_charts(root))
    # Imported here so this module can finish loading before page flows import it back.
    from rag.pageflows import page_object_charts

    charts.extend(page_object_charts(root))
    from rag.decisionflows import decision_chart, decision_entry

    chosen = start or (decision_entry(root) if not charts else "")
    if chosen:
        chart = decision_chart(root, chosen)
        if chart:
            charts.append(chart)
    return charts


_FIELD = re.compile(r"^([A-Z][A-Za-z0-9]*)\.([a-z_][A-Za-z0-9_]*)$")


# Columns the remission calculation reads or writes. The chart does not list
# them when a page stores the value under a label that is not the attribute name.
_CALCULATION_COLUMNS = {
    "Application": [
        "income", "children", "children_age_band",
        "income_min_threshold_exceeded", "income_max_threshold_exceeded",
    ],
    "Detail": ["fee"],
    "Applicant": ["married"],
    "Saving": ["amount", "over_66"],
    "EvidenceCheck": ["income", "amount_to_pay", "outcome", "hmrc_income_used"],
    "OnlineApplication": [
        "income", "fee", "amount", "married", "over_66", "children_age_band",
        "min_threshold_exceeded", "max_threshold_exceeded",
    ],
}


def calculation_columns(root: Path) -> dict[str, list[str]]:
    """Attributes the remission calculation reads or stores.

    An empty result means this checkout has no band or income calculation.
    """
    calculators = (
        root / "app" / "lib" / "band_base_calculation.rb",
        root / "app" / "lib" / "income_calculation.rb",
    )
    if not any(path.is_file() for path in calculators):
        return {}
    return {model: list(columns) for model, columns in _CALCULATION_COLUMNS.items()}


def flow_columns(root: Path) -> dict[str, list[str]]:
    """Attributes a journey writes, reads to choose a step, or uses in a calculation.

    The result is one list of column names per model. A column is kept when a
    page stores it, a decision, an outcome, or a branch reads it, or the
    remission calculation uses it. The order is the order the charts first
    mention it, with calculation columns after those.
    """
    found: dict[str, list[str]] = {}

    def add(model: object, attribute: object) -> None:
        name = str(model or "")
        column = str(attribute or "")
        if not name[:1].isupper() or not column or column in _SKIP_ATTRIBUTES:
            return
        columns = found.setdefault(name, [])
        if column not in columns:
            columns.append(column)

    def add_field(text: object) -> None:
        match = _FIELD.match(str(text or ""))
        if match:
            add(match.group(1), match.group(2))

    def add_rule(rule: object) -> None:
        if not isinstance(rule, dict) or rule.get("else"):
            return
        for key in ("all", "any"):
            for item in rule.get(key) or []:
                add_rule(item)
        if isinstance(rule.get("not"), dict):
            add_rule(rule["not"])
        for key in ("eq", "neq", "cmp", "present", "in"):
            parts = rule.get(key)
            if isinstance(parts, list) and len(parts) >= 2:
                add(parts[0], parts[1])
        blank = rule.get("blank")
        if isinstance(blank, list) and len(blank) >= 2:
            add(blank[0], blank[1])

    for chart in charts_for(root):
        for node in chart.get("nodes") or []:
            for field in node.get("inputs") or []:
                add_field(field)
            for field in node.get("decisions") or []:
                add_field(field)
            outcomes = node.get("outcomes") or {}
            for group in ("headings", "results"):
                for item in outcomes.get(group) or []:
                    for field in item.get("attributes") or []:
                        add_field(field)
        for edge in chart.get("edges") or []:
            add_rule(edge.get("rule"))
    for model, columns in calculation_columns(root).items():
        for column in columns:
            add(model, column)
    return found


def parse_navigation(source: str) -> list[str]:
    """Question symbols under the top-level ``navigation:`` key, in page order."""
    items: list[str] = []
    in_list = False
    for line in source.splitlines():
        if not in_list:
            if re.match(r"^navigation:\s*(?:#.*)?$", line):
                in_list = True
            continue
        if line.strip() and not line.startswith((" ", "\t")):
            break
        match = _NAV_ITEM.match(line)
        if match:
            items.append(match.group(1))
    return items


def question_texts(source: str) -> dict[str, str]:
    """Map a question id to its h1, from ``questions.<id>.text`` in a locale file."""
    labels: dict[str, str] = {}
    in_questions = False
    current: str | None = None
    for line in source.splitlines():
        if not in_questions:
            if re.match(r"^  questions:\s*(?:#.*)?$", line):
                in_questions = True
            continue
        if re.match(r"^  [A-Za-z0-9_]+:\s*", line):
            break
        key = _QUESTION_KEY.match(line)
        if key:
            current = key.group(1)
            continue
        if current is None or current in labels:
            continue
        found = _QUESTION_TEXT.match(line)
        if not found:
            continue
        value = _yaml_scalar(found.group(1))
        if value:
            labels[current] = value
    return labels


def public_chart(root: Path) -> dict | None:
    """Citizen journey, or None when this checkout is not that application."""
    helper = _read(root / "app/services/navigation_helper.rb")
    settings = _read(root / "config/settings.yml")
    pages = parse_navigation(settings)
    if not helper or len(pages) < 2:
        return None
    ni = _read(root / "app/services/navigation_ni_helper.rb")
    navigation = _read(root / "app/services/navigation.rb")
    labels = _locale_labels(root)
    nodes: dict[str, dict] = {}
    for symbol in pages:
        nodes[_page_id(symbol)] = _question_node(root, symbol, settings, labels)

    _prefix_nodes(root, nodes)
    _suffix_nodes(root, nodes)
    edges = _public_edges(pages, nodes, helper, ni, navigation)
    if len(nodes) < 2 or not edges:
        return None
    _annotate_public_rules(edges, root)
    _mark_choices(nodes, edges)
    order = _public_order(pages)
    _place(list(nodes.values()), order, shared={"refund": ("confirmation", 1)})
    _route(list(nodes.values()), edges)
    ordered = [nodes[step_id] for step_id in order if step_id in nodes]
    ordered.extend(node for node in nodes.values() if node not in ordered)
    return seal_chart({
        "title": "Apply for help with fees",
        "note": (
            "Each box opens the file for that step. "
            "A label on an arrow is the answer that chooses it. "
            "An arrow with no label follows the question list in config/settings.yml. "
            "With an attributes file loaded, the path those values take is highlighted, and a box shows the online-application value that step saves."
        ),
        "nodes": ordered,
        "edges": edges,
    }, order)


def staff_charts(root: Path) -> list[dict]:
    """Paper processing, online lookup, evidence check, and part payment, when those controllers exist."""
    charts = []
    for builder in (paper_chart, online_chart, evidence_chart, part_payment_chart):
        chart = builder(root)
        if chart and chart["edges"]:
            charts.append(chart)
    return charts


def paper_chart(root: Path) -> dict | None:
    process = _read(root / "app/controllers/applications/process_controller.rb")
    if not process:
        return None
    nodes: dict[str, dict] = {}
    texts: dict[str, str] = {"start": process}
    _add(nodes, root, "start", "Start a paper application", [
        "app/controllers/applications/process_controller.rb",
    ], ["def create"])
    steps = (
        ("fee_status", "Fee status", "app/controllers/applications/process/fee_status_controller.rb"),
        ("personal", "Personal details", "app/controllers/applications/process/personal_informations_controller.rb"),
        ("partner", "Partner details", "app/controllers/applications/process/partner_informations_controller.rb"),
        ("details", "Application details", "app/controllers/applications/process/details_controller.rb"),
        ("savings", "Savings and investments", "app/controllers/applications/process/savings_investments_controller.rb"),
        ("benefits", "Benefits", "app/controllers/applications/process/benefits_controller.rb"),
        ("evidence", "Benefit evidence", "app/controllers/benefit_overrides_controller.rb"),
        ("dependents", "Children", "app/controllers/applications/process/dependents_controller.rb"),
        ("income_kind", "Applicant income types", "app/controllers/applications/process/income_kind_applicants_controller.rb"),
        ("partner_income", "Partner income types", "app/controllers/applications/process/income_kind_partners_controller.rb"),
        ("incomes", "Income", "app/controllers/applications/process/incomes_controller.rb"),
        ("declaration", "Declaration", "app/controllers/applications/process/declaration_controller.rb"),
        ("representative", "Representative", "app/controllers/applications/process/representative_controller.rb"),
        ("summary", "Summary", "app/controllers/applications/process/summary_controller.rb"),
        ("confirmation", "Confirmation", "app/controllers/applications/process/confirmation_controller.rb"),
    )
    for step_id, label, path in steps:
        texts[step_id] = _add(nodes, root, step_id, label, [path], ["def index", "def show", "def paper_evidence"])
    # Fee approval is an action on the details controller, not its own file.
    if "def approve" in texts.get("details", ""):
        nodes["approve"] = _node(
            "approve", "Fee approval", nodes["details"]["path"], texts["details"], ["def approve"]
        )
    router = _read(root / "app/services/details_router.rb")
    facts = _journey_facts(root)
    edges: list[dict] = []
    _when(edges, nodes, process, "application_fee_status_path", "start", "fee_status", "Band calculation")
    _when(edges, nodes, process, "application_personal_informations_path", "start", "personal", "No band calculation")
    _when(edges, nodes, texts.get("fee_status", ""), "application_personal_informations_path", "fee_status", "personal", "Continue")
    _when(edges, nodes, texts.get("personal", ""), "application_partner_informations_path", "personal", "partner", "Partner details allowed", _partner_rule(facts))
    _when(edges, nodes, texts.get("personal", ""), "application_details_path", "personal", "details", "No partner details", {"else": True} if facts["scheme"] else None)
    _when(edges, nodes, texts.get("partner", ""), "application_details_path", "partner", "details", "Continue")
    if "DetailsRouter" in texts.get("details", ""):
        _when(edges, nodes, router, "application_approve_path", "details", "approve", "Fee needs approval", _fee_rule(facts))
        _when(edges, nodes, router, "application_savings_investments_path", "details", "savings", "Discretion applied", _discretion_rule(facts, after_fee=True))
        _when(edges, nodes, router, "application_summary_path", "details", "summary", "No discretion", {"else": True} if facts["fee"] is not None else None)
    if "savings_or_summary" in texts.get("details", ""):
        _when(edges, nodes, router, "application_savings_investments_path", "approve", "savings", "Discretion applied", _discretion_rule(facts, after_fee=False))
        _when(edges, nodes, router, "application_summary_path", "approve", "summary", "No discretion", {"else": True})
    _when(edges, nodes, texts.get("savings", ""), "application_benefits_path", "savings", "benefits", "Savings within the limit", _savings_within_rule(facts))
    _when(edges, nodes, texts.get("savings", ""), "application_declaration_path", "savings", "declaration", "Savings over the limit", {"else": True} if facts["scheme"] else None)
    _when(edges, nodes, texts.get("benefits", ""), "application_dependents_path", "benefits", "dependents", "Not on benefits", {"eq": ["Application", "benefits", False]})
    _when(edges, nodes, texts.get("benefits", ""), "application_benefit_override_paper_evidence_path", "benefits", "evidence", "Needs evidence", _evidence_rule(facts))
    _when(edges, nodes, texts.get("benefits", ""), "application_declaration_path", "benefits", "declaration", "Benefit confirmed", {"else": True})
    # Paper evidence is one page. Saving it returns to the paper journey.
    _when(edges, nodes, texts.get("evidence", ""), "application_declaration_path", "evidence", "declaration", "UCD scheme", _scheme_rule(facts))
    _when(edges, nodes, texts.get("evidence", ""), "application_summary_path", "evidence", "summary", "Older scheme", {"else": True} if facts["scheme"] else None)
    _when(edges, nodes, texts.get("dependents", ""), "application_income_kind_applicants_path", "dependents", "income_kind", "UCD scheme", _scheme_rule(facts))
    _when(edges, nodes, texts.get("dependents", ""), "application_summary_path", "dependents", "summary", "Older scheme", {"else": True} if facts["scheme"] else None)
    _when(edges, nodes, texts.get("income_kind", ""), "application_income_kind_partners_path", "income_kind", "partner_income", "Married", {"eq": ["Applicant", "married", True]})
    _when(edges, nodes, texts.get("income_kind", ""), "application_incomes_path", "income_kind", "incomes", "Not married", {"else": True})
    _when(edges, nodes, texts.get("partner_income", ""), "application_incomes_path", "partner_income", "incomes", "Continue")
    _when(edges, nodes, texts.get("incomes", ""), "application_declaration_path", "incomes", "declaration", "UCD scheme", _scheme_rule(facts))
    _when(edges, nodes, texts.get("incomes", ""), "application_summary_path", "incomes", "summary", "Older scheme", {"else": True} if facts["scheme"] else None)
    _when(edges, nodes, texts.get("declaration", ""), "application_representative_path", "declaration", "representative", "Has a representative", {
        "all": [
            {"present": ["Detail", "statement_signed_by"]},
            {"neq": ["Detail", "statement_signed_by", "applicant"]},
        ]
    })
    _when(edges, nodes, texts.get("declaration", ""), "application_summary_path", "declaration", "summary", "No representative", {"else": True})
    _when(edges, nodes, texts.get("representative", ""), "application_summary_path", "representative", "summary", "Continue")
    _when(edges, nodes, texts.get("summary", ""), "application_confirmation_path", "summary", "confirmation", "Processed")
    if "confirmation" in nodes:
        nodes["confirmation"]["kind"] = "end"
    _mark_choices(nodes, edges)
    _attach_decisions(root, nodes, edges)
    if "confirmation" in nodes:
        _attach_confirmation_outcomes(root, nodes["confirmation"])
    order = [
        "start", "fee_status", "personal", "partner", "details", "approve", "savings",
        "benefits", "evidence", "dependents", "income_kind", "partner_income", "incomes",
        "declaration", "representative", "summary", "confirmation",
    ]
    _place(list(nodes.values()), order)
    _route(list(nodes.values()), edges)
    return seal_chart({
        "title": "Process a paper application",
        "note": "Staff enter a paper application. An arrow is a redirect in that step's controller. A box lists the questions asked on that page. With an attributes file loaded, each question shows the value it sets, and a decision box shows the values that choose the next step. The last box shows the result text and the attributes that choose it.",
        "nodes": list(nodes.values()),
        "edges": edges,
    }, order)


def online_chart(root: Path) -> dict | None:
    """Staff look up a reference and finish an application the applicant entered online."""
    home = _read(root / "app/controllers/home_controller.rb")
    controller = _read(root / "app/controllers/online_applications_controller.rb")
    helper = _read(root / "app/helpers/online_application_helper.rb")
    search = _read(root / "app/services/online_application_search.rb")
    benefits = _read(root / "app/controllers/online_application_benefits_controller.rb")
    if "def online_search" not in home or "def edit" not in controller or "def decide_next_step" not in helper:
        return None
    nodes: dict[str, dict] = {}
    _add(nodes, root, "start", "Look up an online application", [
        "app/controllers/home_controller.rb",
    ], ["def online_search"])
    _add(nodes, root, "details", "Application details", [
        "app/controllers/online_applications_controller.rb",
    ], ["def edit"])
    if "def approve" in controller:
        nodes["approve"] = _node("approve", "Fee approval", "app/controllers/online_applications_controller.rb", controller, ["def approve"])
    if "def edit" in benefits:
        _add(nodes, root, "evidence", "Benefit evidence", [
            "app/controllers/online_application_benefits_controller.rb",
        ], ["def edit"])
    _add(nodes, root, "summary", "Check details", [
        "app/controllers/online_applications_controller.rb",
    ], ["def show"])
    _add(nodes, root, "confirmation", "Confirmation", [
        "app/controllers/online_applications_controller.rb",
    ], ["def complete"])
    nodes["stopped"] = _node("stopped", "Cannot process", "app/controllers/home_controller.rb", home, ["def online_search"], kind="end")
    nodes["declined"] = _node("declined", "Cannot process", "app/controllers/home_controller.rb", home, ["def online_search"], kind="end")
    if "evidence" in nodes:
        nodes["halted"] = _node("halted", "Cannot process", "app/controllers/online_application_benefits_controller.rb", benefits, ["def edit"], kind="end")
    facts = _journey_facts(root)
    guide = controller + "\n" + helper
    edges: list[dict] = []
    _when(edges, nodes, search, "edit_online_application_path", "start", "details", "Found", _online_found_rule())
    _when(edges, nodes, search, "edit_online_application_path", "start", "stopped", "Already processed", {"not": {"blank": ["Application"]}})
    _when(edges, nodes, search, "not_found", "start", "stopped", "Not found", {"else": True})
    _when(edges, nodes, guide, "root_url", "details", "declined", "No discretion", {"eq": ["OnlineApplication", "discretion_applied", False]})
    _when(edges, nodes, guide, "action: :approve", "details", "approve", "Fee needs approval", _online_fee_rule(facts))
    _when(edges, nodes, guide, "benefits_online_application_path", "details", "evidence", "Needs evidence", _online_evidence_rule(facts))
    _when(edges, nodes, guide, "action: :show", "details", "summary", "Ready to check", {"else": True} if facts["fee"] is not None else None)
    _when(edges, nodes, guide, "action: :show", "approve", "summary", "Approved")
    _when(edges, nodes, benefits, "online_application_path", "evidence", "summary", "Evidence recorded", _online_evidence_continue_rule())
    _when(edges, nodes, benefits, "take_user_home", "evidence", "halted", "Cannot process", {"else": True})
    show = _read(root / "app/views/online_applications/show.html.slim")
    _when(edges, nodes, show, "complete_online_application_path", "summary", "confirmation", "Complete processing")
    if not edges:
        return None
    if "confirmation" in nodes:
        nodes["confirmation"]["kind"] = "end"
        _attach_confirmation_outcomes(root, nodes["confirmation"])
    _mark_choices(nodes, edges)
    _attach_decisions(root, nodes, edges)
    # The path staff follow when the reference is new sits in one column.
    # Fee approval, benefit evidence, and the lookup stop sit beside the step that sends them there.
    order = ["start", "details", "summary", "confirmation"]
    _place_online(nodes, order)
    _apply_routes(list(nodes.values()), edges)
    return seal_chart({
        "title": "Process an online application",
        "note": (
            "Staff look up a reference from the home page. The applicant has already entered the details. "
            "An arrow is a redirect. A reference that already has an application stops here, because it has been processed."
        ),
        "nodes": list(nodes.values()),
        "edges": edges,
    }, order)


def _place_online(nodes: dict[str, dict], order: list[str]) -> None:
    """Main path in column 0. Each way out sits beside the step that sends the case there."""
    _place(list(nodes.values()), order)
    row = {"start": 0, "stopped": 0, "details": 1, "approve": 1, "declined": 2}
    if "evidence" in nodes:
        row["evidence"] = 3
        row["halted"] = 4
        row["summary"] = 5
    else:
        row["summary"] = 3
    row["confirmation"] = row["summary"] + 1
    column = {
        "start": 0, "details": 0, "summary": 0, "confirmation": 0,
        "stopped": 1, "approve": 1, "declined": 1, "evidence": 1, "halted": 1,
    }
    for node in nodes.values():
        if node["id"] in row:
            node["row"] = row[node["id"]]
        node["column"] = column.get(node["id"], 1)


def _apply_routes(nodes: list[dict], edges: list[dict]) -> None:
    """Use the spread routes so a clear column stays a straight arrow."""
    placed = [{"id": node["id"], "row": node["row"], "column": node["column"]} for node in nodes]
    routed = {(item["from"], item["to"], item["label"]): item for item in _spread_routes(placed, edges)}
    for edge in edges:
        item = routed.get((edge["from"], edge["to"], edge.get("label") or ""))
        if not item:
            continue
        edge["route"] = item["route"]
        for key in ("lane", "channel", "gutter"):
            if key in item:
                edge[key] = item[key]
    by_id = {node["id"]: node for node in nodes}
    for edge in edges:
        source = by_id.get(edge["from"])
        target = by_id.get(edge["to"])
        if source and target and abs(source["column"] - target["column"]) == 1 and abs(source["row"] - target["row"]) == 1:
            edge["route"] = "side"
            for key in ("lane", "channel", "gutter"):
                edge.pop(key, None)


def evidence_chart(root: Path) -> dict | None:
    path = "app/controllers/evidence_controller.rb"
    source = _read(root / path)
    if not source:
        return None
    nodes: dict[str, dict] = {}
    for step_id, label, needle in (
        ("accuracy", "Check the details", "def accuracy"),
        ("income", "Check income", "def income"),
        ("result", "Income result", "def result"),
        ("summary", "Evidence summary", "def summary"),
        ("confirmation", "Evidence decision", "def confirmation"),
    ):
        if needle in source:
            nodes[step_id] = _node(step_id, label, path, source, [needle])
    incorrect_path, incorrect = _first(root, [
        "app/controllers/evidence/accuracy_incorrect_reason_controller.rb",
        "app/views/evidence/accuracy_incorrect_reason/show.html.slim",
    ])
    if incorrect:
        nodes["incorrect"] = _node(
            "incorrect", "Details do not match", incorrect_path, incorrect, ["def show", "def update", "class"]
        )
    edges: list[dict] = []
    _when(edges, nodes, source, "income_evidence_path", "accuracy", "income", "Details match", {"eq": ["EvidenceCheck", "correct", True]})
    _when(edges, nodes, source, "evidence_accuracy_incorrect_reason_path", "accuracy", "incorrect", "Details do not match", {"else": True})
    _when(edges, nodes, source, "result_evidence_path", "income", "result", "Next")
    result_view = _read(root / "app/views/evidence/result.html.slim")
    _when(edges, nodes, result_view, "summary_evidence_path", "result", "summary", "Next")
    _when(edges, nodes, source, "confirmation_evidence_path", "summary", "confirmation", "Complete")
    if "confirmation" in nodes:
        nodes["confirmation"]["kind"] = "end"
    _mark_choices(nodes, edges)
    _attach_decisions(root, nodes, edges)
    if "confirmation" in nodes:
        nodes["confirmation"]["kind"] = "end"
    evidence_order = ["accuracy", "incorrect", "income", "result", "summary", "confirmation"]
    _place(list(nodes.values()), evidence_order)
    _route(list(nodes.values()), edges)
    return seal_chart({
        "title": "Check evidence",
        "note": "An evidence check. Arrows are the redirects, and the Next button on the income result.",
        "nodes": list(nodes.values()),
        "edges": edges,
    }, evidence_order)


def part_payment_chart(root: Path) -> dict | None:
    path = "app/controllers/part_payments_controller.rb"
    source = _read(root / path)
    if not source:
        return None
    nodes: dict[str, dict] = {}
    for step_id, label, needle in (
        ("accuracy", "Check the payment", "def accuracy"),
        ("summary", "Part-payment summary", "def summary"),
        ("confirmation", "Part-payment decision", "def confirmation"),
    ):
        if needle in source:
            nodes[step_id] = _node(step_id, label, path, source, [needle])
    edges: list[dict] = []
    # The redirect lives in the save action, not on the page that renders the form.
    _when(edges, nodes, _method(source, "accuracy_save"), "summary_part_payment_path", "accuracy", "summary", "Saved")
    _when(edges, nodes, _method(source, "summary_save"), "confirmation_part_payment_path", "summary", "confirmation", "Complete")
    if "confirmation" in nodes:
        nodes["confirmation"]["kind"] = "end"
    _mark_choices(nodes, edges)
    _attach_decisions(root, nodes, edges)
    if "confirmation" in nodes:
        nodes["confirmation"]["kind"] = "end"
    payment_order = ["accuracy", "summary", "confirmation"]
    _place(list(nodes.values()), payment_order)
    _route(list(nodes.values()), edges)
    return seal_chart({
        "title": "Check a part payment",
        "note": "A part-payment check. An arrow is a redirect in the part-payment controller.",
        "nodes": list(nodes.values()),
        "edges": edges,
    }, payment_order)


def _public_edges(
    pages: list[str],
    nodes: dict[str, dict],
    helper: str,
    ni: str,
    navigation: str,
) -> list[dict]:
    replaced: set[str] = set()
    labels: dict[str, str] = {}
    extra: list[tuple[str, str, str]] = []

    def branch(src: str, dst: str, label: str, *, instead: bool = False) -> None:
        if src not in pages:
            return
        if dst != "summary" and dst not in pages:
            return
        if instead:
            replaced.add(src)
        extra.append((src, dst, label))

    yes, no = _if_else(_method(ni, "ni_next_question"))
    related = _method(ni, "ni_related_question?")
    if yes and no and "applying_on_behalf:" in related:
        branch("applying_on_behalf", yes, "On behalf", instead=True)
        branch("applying_on_behalf", no, "For themselves", instead=True)
    else:
        for question, yes_id, no_id in _TERNARY.findall(_method(helper, "legal_representative?")):
            if question == "applying_on_behalf":
                branch(question, yes_id, "On behalf", instead=True)
                branch(question, no_id, "For themselves", instead=True)

    no_ni, has_ni = _false_ternary(_method(ni, "no_ni_number_page"))
    if no_ni and has_ni and "national_insurance:" in related:
        branch("national_insurance", no_ni, "No NI number", instead=True)
        branch("national_insurance", has_ni, "Has an NI number", instead=True)

    married, single = _if_else(_method(ni, "partner_ni_related_question?"))
    if married and single and ":marital_status" in _method(ni, "partner_ni_related_question?"):
        branch("marital_status", married, "Married", instead=True)
        branch("marital_status", single, "Not married", instead=True)

    adult, child = _if_else(_method(helper, "over_16?"))
    if adult and child and ":over_16" in _method(helper, "over_16?"):
        branch("over_16", adult, "16 or over", instead=True)
        branch("over_16", child, "Under 16", instead=True)

    for question, yes_id, no_id in _TERNARY.findall(_method(helper, "legal_representative?")):
        if question == "applicant_address":
            branch(question, yes_id, "Legal representative", instead=True)
            branch(question, no_id, "Not a representative", instead=True)

    if _method(helper, "skip_savings_and_investment_extra?") and "savings_and_investment_extra" in pages:
        labels["savings_and_investment"] = "Further savings"
        branch("savings_and_investment", "benefit", "No further savings")
        if "ho_number" in _method(helper, "skip_benefit?") or "over_16" in _method(helper, "skip_benefit?"):
            branch("savings_and_investment", "dependent", "Under 16 or HO number")
            branch("savings_and_investment_extra", "dependent", "Under 16 or HO number", instead=True)
            branch("savings_and_investment_extra", "benefit", "Otherwise", instead=True)

    probate = _first_symbol(_method(helper, "probate_or_claim"))
    skip_income = _method(helper, "skip_income?")
    if probate and ":benefit" in skip_income and "benefits?" in skip_income:
        nxt = _next_page(pages, "benefit")
        if nxt:
            branch("benefit", nxt, "Not on those benefits", instead=True)
        branch("benefit", probate, "On a listed benefit", instead=True)

    income_kind = _method(helper, "skip_income_range?")
    if ":income_kind" in income_kind and probate:
        labels["income_kind"] = "Has income"
        branch("income_kind", probate, "No income")

    if "refund?" in _method(helper, "skip_apply_type?") and ":contact" in navigation and "skip_apply_type?" in navigation:
        labels["contact"] = "Not a refund"
        branch("contact", "summary", "Refund")

    edges = _default_edges(pages, replaced, labels)
    for src, dst, label in extra:
        _link(edges, nodes, src, dst, label)
    _link_prefix(edges, nodes, pages)
    _link_suffix(edges, nodes, pages)
    return _dedupe(edges)


def _default_edges(pages: list[str], replaced: set[str], labels: dict[str, str]) -> list[dict]:
    edges = []
    for src, dst in zip(pages, pages[1:]):
        if src in replaced:
            continue
        edges.append({"from": _page_id(src), "to": _page_id(dst), "label": labels.get(src, "")})
    return edges


def _link_prefix(edges: list[dict], nodes: dict[str, dict], pages: list[str]) -> None:
    first = _page_id(pages[0])
    if "home" in nodes and "checklist" in nodes:
        edges.append({"from": "home", "to": "checklist", "label": "Start now"})
    if "checklist" in nodes:
        edges.append({"from": "checklist", "to": first, "label": "Continue"})
    elif "home" in nodes:
        edges.append({"from": "home", "to": first, "label": "Start"})


def _link_suffix(edges: list[dict], nodes: dict[str, dict], pages: list[str]) -> None:
    last = _page_id(pages[-1])
    if "summary" in nodes and not any(edge["from"] == last and edge["to"] == "summary" for edge in edges):
        # navigation.rb sends the last question to summary_path. The summary
        # controller is enough when that file does not name the method.
        edges.append({"from": last, "to": "summary", "label": ""})
    if "summary" in nodes and "submit" in nodes:
        edges.append({"from": "summary", "to": "submit", "label": "Sign and submit"})
    if "submit" in nodes and "confirmation" in nodes:
        edges.append({"from": "submit", "to": "confirmation", "label": "Accepted"})
    if "submit" in nodes and "refund" in nodes:
        edges.append({"from": "submit", "to": "refund", "label": "Refund accepted"})
    if "submit" in nodes and "summary" in nodes:
        edges.append({"from": "submit", "to": "summary", "label": "Could not submit"})
    if "confirmation" in nodes and "finish" in nodes:
        edges.append({"from": "confirmation", "to": "finish", "label": "Reference confirmed"})
    if "refund" in nodes and "finish" in nodes:
        edges.append({"from": "refund", "to": "finish", "label": "Reference confirmed"})


def _link(edges: list[dict], nodes: dict[str, dict], src: str, dst: str, label: str) -> None:
    source = src if src in nodes else _page_id(src)
    target = dst if dst in nodes else _page_id(dst)
    if source in nodes and target in nodes and source != target:
        edges.append({"from": source, "to": target, "label": label})


def _annotate_public_rules(edges: list[dict], root: Path) -> None:
    """Record the online-application value that chooses each answer."""
    scheme = _ucd_scheme(root)
    no_income: dict = {"eq": ["OnlineApplication", "income", 0]}
    if scheme:
        no_income = {"all": [
            no_income,
            {"not": {"eq": ["OnlineApplication", "calculation_scheme", scheme]}},
        ]}
    extra = {"all": [
        _truthy("min_threshold_exceeded"),
        {"not": _truthy("max_threshold_exceeded")},
    ]}
    skip = {"any": [
        {"present": ["OnlineApplication", "ho_number"]},
        {"eq": ["OnlineApplication", "over_16", False]},
    ]}
    rules = {
        ("applying_on_behalf", "On behalf"): _truthy("applying_on_behalf"),
        ("applying_on_behalf", "For themselves"): {"else": True},
        ("national_insurance", "No NI number"): {"eq": ["OnlineApplication", "ni_number_present", False]},
        ("national_insurance", "Has an NI number"): {"else": True},
        ("marital_status", "Married"): {"all": [_truthy("married"), _truthy("ni_number_present")]},
        ("marital_status", "Not married"): {"else": True},
        ("over_16", "16 or over"): _truthy("over_16"),
        ("over_16", "Under 16"): {"else": True},
        ("applicant_address", "Legal representative"): _truthy("legal_representative"),
        ("applicant_address", "Not a representative"): {"else": True},
        ("savings_and_investment", "Under 16 or HO number"): {"all": [{"not": extra}, skip]},
        ("savings_and_investment", "No further savings"): {"all": [{"not": extra}, {"not": skip}]},
        ("savings_and_investment", "Further savings"): {"else": True},
        ("savings_and_investment_extra", "Under 16 or HO number"): skip,
        ("savings_and_investment_extra", "Otherwise"): {"else": True},
        ("benefit", "On a listed benefit"): _truthy("benefits"),
        ("benefit", "Not on those benefits"): {"else": True},
        ("income_kind", "No income"): no_income,
        ("income_kind", "Has income"): {"else": True},
        ("contact", "Refund"): _truthy("refund"),
        ("contact", "Not a refund"): {"else": True},
        ("submit", "Refund accepted"): _truthy("refund"),
        ("submit", "Accepted"): {"else": True},
    }
    for edge in edges:
        rule = rules.get((edge["from"], edge.get("label") or ""))
        if rule:
            edge["rule"] = rule


def _truthy(attribute: str) -> dict:
    """True in Ruby, or the string the staff table stores for that boolean."""
    return {"any": [
        {"eq": ["OnlineApplication", attribute, True]},
        {"eq": ["OnlineApplication", attribute, "true"]},
    ]}


def _ucd_scheme(root: Path) -> str:
    match = re.search(r"ucd_schema\s*=\s*:([A-Za-z0-9_]+)", _read(root / "config/application.rb"))
    return match.group(1) if match else ""


def _prefix_nodes(root: Path, nodes: dict[str, dict]) -> None:
    home = _read(root / "app/views/home/index.html.slim")
    checklist = _read(root / "app/views/home/checklist/_checklist.html.slim")
    if not checklist:
        checklist_path = "app/views/home/checklist.html.slim"
        checklist = _read(root / checklist_path)
    else:
        checklist_path = "app/views/home/checklist/_checklist.html.slim"
    if home and "checklist_path" in home:
        nodes["home"] = _node("home", "Start page", "app/views/home/index.html.slim", home, ["checklist_path"])
    if checklist and "start_session_path" in checklist:
        nodes["checklist"] = _node("checklist", "Checklist", checklist_path, checklist, ["start_session_path"])


def _suffix_nodes(root: Path, nodes: dict[str, dict]) -> None:
    summary = _read(root / "app/controllers/summaries_controller.rb")
    submit = _read(root / "app/controllers/submissions_controller.rb")
    confirmation = _read(root / "app/controllers/confirmations_controller.rb")
    finish = _read(root / "app/controllers/sessions_controller.rb")
    routes = _read(root / "config/routes.rb")
    if summary and "def show" in summary:
        nodes["summary"] = _node("summary", "Check your answers", "app/controllers/summaries_controller.rb", summary, ["def show"])
    if submit and ("resource :submission" in routes or "def create" in submit):
        nodes["submit"] = _node("submit", "Submit the application", "app/controllers/submissions_controller.rb", submit, ["def create"])
    if confirmation and "def show" in confirmation:
        nodes["confirmation"] = _node(
            "confirmation", "Confirmation", "app/controllers/confirmations_controller.rb", confirmation, ["def show"], kind="end"
        )
    if confirmation and "def refund" in confirmation and "refund_confirmation_path" in submit:
        nodes["refund"] = _node(
            "refund", "Refund confirmation", "app/controllers/confirmations_controller.rb", confirmation, ["def refund"], kind="end"
        )
    if finish and "def finish" in finish and "finish_session_path" in confirmation:
        nodes["finish"] = _node("finish", "Finish", "app/controllers/sessions_controller.rb", finish, ["def finish"], kind="end")


def _question_node(root: Path, symbol: str, settings: str, labels: dict[str, str]) -> dict:
    full = labels.get(symbol, "")
    label = _short(full) if full else _humanize(symbol)
    relatives = [f"app/models/forms/{symbol}.rb"]
    if symbol == "claim":
        relatives = [
            "app/models/forms/claim/default.rb",
            "app/models/forms/claim.rb",
        ]
    path, text = _first(root, relatives)
    if not text:
        view = f"app/views/questions/forms/_{symbol}.html.slim"
        path, text = _first(root, [view])
    if not text:
        path, text = "config/settings.yml", settings
        needles = [f"- :{symbol}"]
    else:
        needles = ["class ", "module "]
    node = _node(
        _page_id(symbol),
        label,
        path,
        text,
        needles,
        detail=f"{full or label}\n{path}",
    )
    _attach_saved_attributes(root, node, path, text)
    return node


def _attach_saved_attributes(root: Path, node: dict, path: str, text: str) -> None:
    """Name each column this question form writes onto the online application."""
    if not text or not path.endswith(".rb"):
        return
    keys = _exported_attributes(root, path, text)
    if not keys:
        return
    node["questions"] = keys
    node["inputs"] = [f"OnlineApplication.{key}" for key in keys]
    node["detail"] = f"{node['detail']}\n" + "\n".join(keys)


def _exported_attributes(root: Path, path: str, text: str) -> list[str]:
    """Columns named by export_params, including a hash returned by a method it calls."""
    sources = _form_sources(root, path, text)
    symbols = _symbol_methods(sources)
    body = ""
    for source in sources:
        found = _method(source, "export_params")
        if found and "raise " not in found:
            body = found
            break
    if not body:
        return []
    keys: list[str] = []

    def add(name: str) -> None:
        if name and name not in keys:
            keys.append(name)

    def add_symbols(found: str) -> None:
        for name in _top_hash_keys(found):
            if _rocket_only(found, name):
                add(symbols.get(name, ""))
            else:
                add(name)

    def add_assigns(found: str) -> None:
        for name in re.findall(r"\[:([a-z_][a-z0-9_]*)\]", found):
            add(name)

    add_symbols(body)
    for called in re.findall(r"\b([a-z_][a-z0-9_]*)\b", body):
        if called in _EXPORT_WORDS or called in keys:
            continue
        for source in sources:
            method = _method(source, called)
            if method:
                add_symbols(method)
                add_assigns(method)
                break
    add_assigns(body)
    return keys


_EXPORT_WORDS = {
    "if", "unless", "return", "end", "true", "false", "nil", "export", "case", "when",
    "else", "and", "or", "not", "do", "self", "raise", "super",
}


def _rocket_only(body: str, name: str) -> bool:
    """A name used as ``method => value`` is not itself a column."""
    return bool(re.search(rf"\b{re.escape(name)}\s*=>", body)) and not re.search(
        rf"(?:^|[{{,\n])\s*{re.escape(name)}\s*:", body
    )


def _form_sources(root: Path, path: str, text: str) -> list[str]:
    sources = [text]
    seen = {path.replace("\\", "/")}
    current = text
    forms = root / "app" / "models" / "forms"
    for _level in range(4):
        match = re.search(r"class \w+ < ([\w:]+)", current)
        if not match or not forms.is_dir():
            break
        parent = re.sub(r"(?<!^)(?=[A-Z])", "_", match.group(1).split("::")[-1]).lower()
        found = next(forms.rglob(f"{parent}.rb"), None)
        if found is None:
            break
        relative = str(found.relative_to(root)).replace("\\", "/")
        if relative in seen:
            break
        seen.add(relative)
        current = _read(found)
        sources.append(current)
    return sources


def _symbol_methods(sources: list[str]) -> dict[str, str]:
    symbols: dict[str, str] = {}
    for source in sources:
        for match in re.finditer(r"def ([a-z_][a-z0-9_]*)\??\s*\n\s*:([a-z_][a-z0-9_]*)\b", source):
            symbols.setdefault(match.group(1), match.group(2))
    return symbols


def _top_hash_keys(body: str) -> list[str]:
    """Symbol keys of hashes in ``body``, ignoring a hash nested inside another."""
    keys: list[str] = []
    depth = 0
    index = 0
    while index < len(body):
        char = body[index]
        if char in "'\"":
            quote = char
            index += 1
            while index < len(body) and body[index] != quote:
                index += 2 if body[index] == "\\" else 1
            index += 1
            continue
        if char == "#":
            end = body.find("\n", index)
            index = len(body) if end < 0 else end
            continue
        if char == "{":
            depth += 1
            index += 1
            continue
        if char == "}":
            depth = max(0, depth - 1)
            index += 1
            continue
        if depth == 1 and _starts_hash_entry(body, index):
            match = re.match(r"([a-z_][a-z0-9_]*)\s*:", body[index:])
            if match:
                keys.append(match.group(1))
                index += match.end()
                continue
            rocket = re.match(r"([a-z_][a-z0-9_]*)\s*=>", body[index:])
            if rocket:
                keys.append(rocket.group(1))
                index += rocket.end()
                continue
        index += 1
    return keys


def _starts_hash_entry(body: str, index: int) -> bool:
    """A key follows ``{``, a comma, or a new line. ``value : nil`` is a ternary."""
    cursor = index - 1
    while cursor >= 0 and body[cursor] in " \t":
        cursor -= 1
    return cursor < 0 or body[cursor] in "{\n,"


def _locale_labels(root: Path) -> dict[str, str]:
    labels: dict[str, str] = {}
    locale = root / "config" / "locales"
    if not locale.is_dir():
        return labels
    for path in sorted(locale.rglob("en.yml")):
        for key, value in question_texts(_read(path)).items():
            labels.setdefault(key, value)
    return labels


def _public_order(pages: list[str]) -> list[str]:
    return ["home", "checklist", *[_page_id(page) for page in pages], "summary", "submit", "confirmation", "finish"]


def _page_id(symbol: str) -> str:
    if symbol in _RESERVED:
        return f"page-{symbol}"
    return symbol


def _next_page(pages: list[str], symbol: str) -> str | None:
    try:
        index = pages.index(symbol)
    except ValueError:
        return None
    if index + 1 >= len(pages):
        return None
    return pages[index + 1]


def _method(source: str, name: str) -> str:
    """Body of a Ruby method, through the start of the next method."""
    if not source:
        return ""
    match = re.search(
        rf"(?m)^[ \t]*def {re.escape(name)}[^\n]*\n(.*?)(?=^[ \t]*def |\Z)",
        source,
        re.S,
    )
    return match.group(1) if match else ""


def _if_else(body: str) -> tuple[str, str]:
    match = _IF_ELSE.search(body)
    if not match:
        return "", ""
    return match.group(1), match.group(2)


def _false_ternary(body: str) -> tuple[str, str]:
    """Symbols of ``== false ? :a : :b``. The first is the negative answer."""
    match = re.search(r"==\s*false\s*\?\s*:(\w+)\s*:\s*:(\w+)", body)
    if not match:
        return "", ""
    return match.group(1), match.group(2)


def _first_symbol(body: str) -> str:
    match = _SYMBOL.search(body)
    return match.group(1) if match else ""


def _add(
    nodes: dict[str, dict],
    root: Path,
    step_id: str,
    label: str,
    relatives: list[str],
    needles: list[str],
    kind: str = "step",
) -> str:
    path, text = _first(root, relatives)
    if not text:
        return ""
    nodes[step_id] = _node(step_id, label, path, text, needles, kind=kind)
    _attach_questions(root, nodes[step_id], path)
    return text


def _when(
    edges: list[dict],
    nodes: dict[str, dict],
    source: str,
    token: str,
    src: str,
    dst: str,
    label: str,
    rule: dict | None = None,
) -> None:
    if token and token in source and src in nodes and dst in nodes:
        edge = {"from": src, "to": dst, "label": label, "_source": source, "_token": token}
        if rule:
            edge["rule"] = rule
        edges.append(edge)


def _journey_facts(root: Path) -> dict:
    """Numbers and names a paper application compares when it chooses the next page."""
    settings = _read(root / "config/settings.yml")
    fee_match = re.search(r"(?m)^fee_approval_threshold:\s*([0-9]+(?:\.[0-9]+)?)", settings)
    switching = _read(root / "app/models/feature_switching.rb")
    schemes = re.search(r"CALCULATION_SCHEMAS\s*=\s*\[([^\]]*)\]", switching)
    symbols = re.findall(r":([A-Za-z0-9_]+)", schemes.group(1)) if schemes else []
    checks = _read(root / "app/models/benefit_check.rb")
    listed = re.search(r"BENEFIT_CHECK_NO_VALUES\s*=\s*\[([^\]]*)\]", checks)
    no_values = re.findall(r"'([^']*)'", listed.group(1)) if listed else [
        "No", "Undetermined", "Deceased", "Deleted", "Superseded", "",
    ]
    return {
        "fee": float(fee_match.group(1)) if fee_match else None,
        "scheme": symbols[1] if len(symbols) > 1 else "",
        "no_benefit": no_values,
    }


def _scheme_rule(facts: dict) -> dict | None:
    if not facts["scheme"]:
        return None
    return {"eq": ["Detail", "calculation_scheme", facts["scheme"]]}


def _partner_rule(facts: dict) -> dict | None:
    scheme = _scheme_rule(facts)
    if not scheme:
        return None
    return {"all": [
        scheme,
        {"eq": ["Applicant", "married", True]},
        {"present": ["Applicant", "ni_number"]},
    ]}


def _online_fee_rule(facts: dict) -> dict | None:
    if facts["fee"] is None:
        return None
    return {"cmp": ["OnlineApplication", "fee", ">=", facts["fee"]]}


def _online_found_rule() -> dict:
    income_missing = {"all": [
        {"eq": ["OnlineApplication", "benefits", False]},
        {"eq": ["OnlineApplication", "income", None]},
        {"eq": ["OnlineApplication", "income_min_threshold_exceeded", None]},
        {"eq": ["OnlineApplication", "income_max_threshold_exceeded", None]},
    ]}
    return {"all": [
        {"not": {"blank": ["OnlineApplication"]}},
        {"blank": ["Application"]},
        {"not": income_missing},
    ]}


def _online_evidence_rule(facts: dict) -> dict:
    return {"all": [
        {"eq": ["OnlineApplication", "benefits", True]},
        {"neq": ["OnlineApplication", "min_threshold_exceeded", True]},
        {"any": [
            {"blank": ["BenefitCheck"]},
            {"in": ["BenefitCheck", "dwp_result", facts["no_benefit"]]},
        ]},
    ]}


def _online_evidence_continue_rule() -> dict:
    return {"not": {"all": [
        {"eq": ["OnlineApplication", "benefits_override", False]},
        {"present": ["BenefitCheck", "error_message"]},
    ]}}


def _fee_rule(facts: dict) -> dict | None:
    if facts["fee"] is None:
        return None
    return {"cmp": ["Detail", "fee", ">=", facts["fee"]]}


def _discretion_rule(facts: dict, *, after_fee: bool) -> dict | None:
    discretion = {"neq": ["Detail", "discretion_applied", False]}
    if not after_fee or facts["fee"] is None:
        return discretion
    # A fee the file leaves out is nil, and nil is not at the threshold.
    return {"all": [{"not": _fee_rule(facts)}, discretion]}


def _savings_within_rule(facts: dict) -> dict | None:
    scheme = _scheme_rule(facts)
    if not scheme:
        return None
    return {"not": {"all": [scheme, {"eq": ["Saving", "passed", False]}]}}


def _evidence_rule(facts: dict) -> dict:
    return {"all": [
        {"eq": ["Application", "benefits", True]},
        {"any": [
            {"blank": ["BenefitCheck"]},
            {"in": ["BenefitCheck", "dwp_result", facts["no_benefit"]]},
            {"present": ["BenefitCheck", "error_message"]},
        ]},
    ]}


def _node(
    step_id: str,
    label: str,
    path: str,
    text: str,
    needles: list[str],
    kind: str = "step",
    detail: str = "",
) -> dict:
    line = _line_number(text, needles)
    return {
        "id": step_id,
        "label": label,
        "kind": kind,
        "path": path,
        "start_line": line,
        "end_line": line,
        "column": 0,
        "detail": detail or f"{label}\n{path}",
    }


_SKIP_ATTRIBUTES = frozenset({
    "all", "any", "blank", "build", "count", "delete", "destroy", "each", "empty",
    "errors", "except", "find", "find_by", "first", "id", "includes", "join", "keys",
    "last", "length", "map", "merge", "new", "none", "order", "permit", "present",
    "reload", "require", "save", "size", "slice", "to_a", "to_h", "to_s", "try",
    "update", "valid", "values", "where",
})


def _attach_decisions(root: Path, nodes: dict[str, dict], edges: list[dict]) -> None:
    """Name the model and attributes a decision box reads to choose its next step."""
    outgoing: dict[str, int] = {}
    for edge in edges:
        outgoing[edge["from"]] = outgoing.get(edge["from"], 0) + 1
    tables = _schema_tables(root)
    for edge in edges:
        source = edge.pop("_source", "")
        token = edge.pop("_token", "")
        node = nodes.get(edge["from"])
        if not node or node.get("kind") == "end" or outgoing.get(edge["from"], 0) < 2:
            continue
        if not source or not token:
            continue
        for line in _decision_lines(root, source, token, tables):
            decisions = node.setdefault("decisions", [])
            if line not in decisions:
                decisions.append(line)
    for node in nodes.values():
        decisions = node.get("decisions") or []
        if decisions:
            node["detail"] = f"{node['detail']}\n" + "\n".join(decisions)


def _decision_lines(root: Path, source: str, token: str, tables: dict[str, set[str]]) -> list[str]:
    text = _decision_text(root, source, token)
    lines: list[str] = []
    for association, attribute in _attribute_pairs(root, text, tables, source):
        line = f"{_model_name(association)}.{attribute}"
        if line not in lines:
            lines.append(line)
    return lines


def _decision_text(root: Path, source: str, token: str) -> str:
    """The method that redirects, plus the conditions it calls.

    A method that only returns a path contributes nothing on its own. The
    condition is on the method that calls it. A condition inherited from the
    parent controller is included too.
    """
    methods = _ruby_methods(source)
    inherited = _parent_methods(root, source)
    by_name = {name: body for name, body in inherited}
    by_name.update({name: body for name, body in methods})
    names = set(by_name)
    parts: list[str] = []
    seen: set[str] = set()

    def expand(name: str, depth: int) -> None:
        body = by_name.get(name, "")
        if not body or name in seen or depth > 4:
            return
        seen.add(name)
        parts.append(body)
        for call in _condition_calls(body, names):
            expand(call, depth + 1)

    for name, body in methods:
        if token not in body:
            continue
        if re.search(r"\b(?:if|unless|elsif)\b", body):
            expand(name, 0)
            continue
        walked = False
        for caller, caller_body in methods:
            if caller == name or not re.search(rf"\b{re.escape(name)}\b", caller_body):
                continue
            for call in _condition_calls(caller_body, names):
                expand(call, 0)
                walked = True
        if not walked and body not in parts:
            parts.append(body)
    return "\n".join(parts)


def _parent_methods(root: Path, source: str) -> list[tuple[str, str]]:
    match = re.search(r"class [\w:]+ < ([\w:]+)", source)
    if not match:
        return []
    path = _ruby_class_path(root, match.group(1))
    if path is None:
        return []
    return _ruby_methods(_read(path))


def _ruby_class_path(root: Path, const: str) -> Path | None:
    parts = const.split("::")
    file = re.sub(r"(?<!^)(?=[A-Z])", "_", parts[-1]).lower() + ".rb"
    folder = Path(*(re.sub(r"(?<!^)(?=[A-Z])", "_", part).lower() for part in parts[:-1]))
    for base in ("app/controllers", "app/services", "app/models", "app"):
        path = root / base / folder / file
        if path.is_file():
            return path
    return None


def _condition_calls(body: str, names: set[str]) -> list[str]:
    found: list[str] = []
    for match in re.finditer(r"\b(?:if|unless|elsif)\s+(?:not\s+|!\s*)?([a-z_]+\??)", body):
        call = match.group(1)
        if call in names and call not in found:
            found.append(call)
    for match in re.finditer(r"\b([a-z_]+\?)", body):
        call = match.group(1)
        if call in names and call not in found:
            found.append(call)
    return found


def _attribute_pairs(root: Path, text: str, tables: dict[str, set[str]], source: str) -> list[tuple[str, str]]:
    pairs: list[tuple[str, str]] = []
    for match in re.finditer(r"\bapplication\.([a-z_]+)(?:\.([a-z_]+))?(\?)?", text):
        association, attribute, predicate = match.group(1), match.group(2), bool(match.group(3))
        if attribute is None:
            pairs.extend(_root_attributes(root, tables, association, predicate))
        else:
            pairs.extend(_association_attributes(root, tables, association, attribute, predicate))
    for match in re.finditer(r"\bonline_application\.([a-z_]+)\??", text):
        pairs.extend(_association_attributes(root, tables, "online_application", match.group(1), False))
    for match in re.finditer(r"\bapplication\.([a-z_]+)\.update\(([^)]*)\)", text):
        columns = _table_columns(tables, match.group(1))
        for key in re.findall(r"\b([a-z_]+):", match.group(2)):
            if _kept_attribute(key, columns):
                pairs.append((match.group(1), key))
    pairs.extend(_form_attributes(source, text, tables))
    return pairs


def _association_attributes(
    root: Path,
    tables: dict[str, set[str]],
    association: str,
    name: str,
    predicate: bool,
) -> list[tuple[str, str]]:
    columns = _table_columns(tables, association)
    if predicate or _model_method(root, association, name):
        method = _model_method(root, association, f"{name}?" if predicate else name)
        if method and columns:
            return [(association, column) for column in _columns_in(method, columns)]
        if name in columns:
            return [(association, name)]
        return []
    if not _kept_attribute(name, columns):
        return []
    return [(association, name)]


def _form_attributes(source: str, text: str, tables: dict[str, set[str]]) -> list[tuple[str, str]]:
    """Attributes read from the form when that is what the branch tests."""
    association = _form_association(source)
    if not association:
        return []
    columns = _table_columns(tables, association)
    pairs: list[tuple[str, str]] = []
    for match in re.finditer(r"(?:@form|\bform)\.([a-z_]+)", text):
        name = match.group(1)
        if _kept_attribute(name, columns):
            pairs.append((association, name))
    return pairs


def _form_association(source: str) -> str:
    match = re.search(r"@form\s*=\s*[\w:]+\.new\(\s*([a-z_][\w.]*)", source)
    if not match:
        return ""
    receiver = match.group(1)
    if receiver.startswith("application."):
        return receiver.split(".", 1)[1]
    if receiver == "application":
        return "application"
    window = re.search(rf"def {re.escape(receiver)}\b.*?(?=\n[ \t]*def |\Z)", source, re.S)
    found = re.search(r"([A-Z]\w+)\.find", window.group(0)) if window else None
    if not found:
        return ""
    return re.sub(r"(?<!^)(?=[A-Z])", "_", found.group(1)).lower()


def _root_attributes(
    root: Path,
    tables: dict[str, set[str]],
    name: str,
    predicate: bool,
) -> list[tuple[str, str]]:
    columns = tables.get("applications", set())
    if predicate or _model_method(root, "application", name):
        method = _model_method(root, "application", f"{name}?" if predicate else name)
        if method and columns:
            return [("application", column) for column in _columns_in(method, columns)]
        if name in columns:
            return [("application", name)]
        return []
    if not _kept_attribute(name, columns):
        return []
    return [("application", name)]


def _kept_attribute(name: str, columns: set[str]) -> bool:
    if name in _SKIP_ATTRIBUTES or name in {"created_at", "updated_at", "application_id"}:
        return False
    if columns and name not in columns:
        return False
    return True


def _columns_in(body: str, columns: set[str]) -> list[str]:
    names = [
        column for column in columns
        if column not in _SKIP_ATTRIBUTES and column not in {"created_at", "updated_at", "application_id"}
    ]
    if not names:
        return []
    pattern = re.compile(r"\b(" + "|".join(re.escape(name) for name in sorted(names, key=len, reverse=True)) + r")\??\b")
    found: list[str] = []
    for match in pattern.finditer(body):
        column = match.group(1)
        if column not in found:
            found.append(column)
    return found


def _model_method(root: Path, association: str, name: str) -> str:
    models = root / "app" / "models"
    if not models.is_dir():
        return ""
    path = models / f"{association}.rb"
    if not path.is_file():
        matches = list(models.rglob(f"{association}.rb"))
        path = matches[0] if matches else path
    return _method(_read(path), name) if path.is_file() else ""


def _table_columns(tables: dict[str, set[str]], association: str) -> set[str]:
    if not tables:
        return set()
    plural = _plural(association)
    if plural in tables:
        return tables[plural]
    return tables.get(association, set())


def _plural(word: str) -> str:
    if word.endswith("y") and len(word) > 1 and word[-2] not in "aeiou":
        return word[:-1] + "ies"
    if word.endswith(("s", "x", "ch", "sh")):
        return word + "es"
    return word + "s"


def _model_name(association: str) -> str:
    return "".join(part.capitalize() for part in association.split("_"))


def _schema_tables(root: Path) -> dict[str, set[str]]:
    text = _read(root / "db" / "schema.rb")
    tables: dict[str, set[str]] = {}
    current = ""
    for line in text.splitlines():
        match = re.match(r'\s*create_table "(\w+)"', line)
        if match:
            current = match.group(1)
            tables[current] = set()
            continue
        if current and line.strip() == "end":
            current = ""
            continue
        column = re.match(r'\s*t\.\w+ "(\w+)"', line)
        if current and column:
            tables[current].add(column.group(1))
    return tables


def _ruby_methods(source: str) -> list[tuple[str, str]]:
    matches = list(re.finditer(r"(?m)^[ \t]*def ([^\s(]+)", source))
    methods: list[tuple[str, str]] = []
    for index, match in enumerate(matches):
        end = matches[index + 1].start() if index + 1 < len(matches) else len(source)
        methods.append((match.group(1), source[match.end():end]))
    return methods


def _mark_choices(nodes: dict[str, dict], edges: list[dict]) -> None:
    outgoing: dict[str, int] = {}
    for edge in edges:
        outgoing[edge["from"]] = outgoing.get(edge["from"], 0) + 1
    for node in nodes.values():
        if node["kind"] == "end":
            continue
        if outgoing.get(node["id"], 0) > 1:
            node["kind"] = "choice"


def _place(nodes: list[dict], order: list[str], shared: dict[str, tuple[str, int]] | None = None) -> None:
    """Give each node a row in journey order. ``shared`` copies another node's row."""
    shared = shared or {}
    row_of: dict[str, int] = {}
    row = 0
    for step_id in order:
        if any(node["id"] == step_id for node in nodes):
            row_of[step_id] = row
            row += 1
    for node in nodes:
        if node["id"] in shared and shared[node["id"]][0] in row_of:
            node["row"] = row_of[shared[node["id"]][0]]
            node["column"] = shared[node["id"]][1]
            continue
        if node["id"] in row_of:
            node["row"] = row_of[node["id"]]
        else:
            node["row"] = row
            row += 1
        node.setdefault("column", 0)


def _route(nodes: list[dict], edges: list[dict]) -> None:
    """Mark an edge as a straight step, a side step, or a lane around the spine."""
    row = {node["id"]: node["row"] for node in nodes}
    column = {node["id"]: node.get("column", 0) for node in nodes}
    lanes: list[int] = []
    skipping: list[dict] = []
    for edge in edges:
        src, dst = edge["from"], edge["to"]
        if src not in row or dst not in row:
            edge["route"] = "straight"
            continue
        if column[src] != column[dst] and abs(row[dst] - row[src]) <= 1:
            edge["route"] = "side"
            continue
        if column[src] == column[dst] and row[dst] == row[src] + 1:
            edge["route"] = "straight"
            continue
        edge["route"] = "lane"
        skipping.append(edge)
    skipping.sort(key=lambda edge: (min(row[edge["from"]], row[edge["to"]]), row[edge["from"]]))
    for edge in skipping:
        start = min(row[edge["from"]], row[edge["to"]])
        end = max(row[edge["from"]], row[edge["to"]])
        lane = 0
        while lane < len(lanes) and lanes[lane] >= start:
            lane += 1
        if lane == len(lanes):
            lanes.append(end)
        else:
            lanes[lane] = end
        edge["lane"] = lane


_COLUMN_CAP = 4


def count_crossings(nodes: list[dict], edges: list[dict]) -> int:
    """How many arrow segments cross. Touching at a box does not count."""
    placed = {node["id"]: (node.get("column", 0), node.get("row", 0)) for node in nodes}
    segments: list[tuple] = []
    for edge in edges:
        if edge["from"] not in placed or edge["to"] not in placed:
            continue
        segments.extend(_segments(edge, placed))
    crossings = 0
    horizontals = [segment for segment in segments if segment[0] == "h"]
    verticals = [segment for segment in segments if segment[0] == "v"]
    for _kind, y, x1, x2 in horizontals:
        left, right = (x1, x2) if x1 <= x2 else (x2, x1)
        if left == right:
            continue
        for _other, x, y1, y2 in verticals:
            top, bottom = (y1, y2) if y1 <= y2 else (y2, y1)
            if top == bottom:
                continue
            if left < x < right and top < y < bottom:
                crossings += 1
    return crossings


def _segments(edge: dict, placed: dict[str, tuple[int, int]]) -> list[tuple]:
    source_column, source_row = placed[edge["from"]]
    target_column, target_row = placed[edge["to"]]
    route = edge.get("route") or "straight"
    if route == "straight":
        return [("v", source_column, source_row, target_row)]
    if route == "side":
        if source_row == target_row:
            return [("h", source_row, source_column, target_column)]
        mid = (source_row + target_row) / 2
        return [
            ("v", source_column, source_row, mid),
            ("h", mid, source_column, target_column),
            ("v", target_column, mid, target_row),
        ]
    channel = edge.get("channel")
    if channel is None:
        channel = source_column if source_column == target_column else min(source_column, target_column)
    lane = edge.get("lane") or 0
    if edge.get("gutter") == "left":
        gutter = channel - 0.5 - (lane + 1) * 0.01
    else:
        gutter = channel + 0.5 + (lane + 1) * 0.01
    return [
        ("h", source_row, source_column, gutter),
        ("v", gutter, source_row, target_row),
        ("h", target_row, gutter, target_column),
    ]


def spread_layout(nodes: list[dict], edges: list[dict]) -> tuple[list[dict], list[dict]]:
    """Rows and columns that put each branch beside the step that reaches it.

    The spine stays in column 0, in its present order. A step past four columns
    stays in the last column and is reached by a lane.
    """
    by_id = {node["id"]: node for node in nodes}
    spine_ids = [
        node["id"]
        for node in sorted(nodes, key=lambda item: (item.get("row", 0), item.get("column", 0)))
        if node.get("spine")
    ]
    if not spine_ids:
        spine_ids = [
            node["id"] for node in sorted(nodes, key=lambda item: (item.get("row", 0), item["id"]))
            if node.get("column", 0) == 0
        ]
    spine = set(spine_ids)
    outgoing: dict[str, list[dict]] = {}
    for edge in edges:
        outgoing.setdefault(edge["from"], []).append(edge)
    for items in outgoing.values():
        items.sort(key=lambda edge: (edge.get("label") or "", edge["to"]))
    column: dict[str, int] = {step_id: 0 for step_id in spine_ids}
    children: dict[str, list[str]] = {step_id: [] for step_id in by_id}
    seen = set(spine_ids)
    queue = list(spine_ids)
    head = 0
    while head < len(queue):
        source = queue[head]
        head += 1
        for edge in outgoing.get(source, []):
            target = edge["to"]
            if target in seen or target not in by_id or target in spine:
                continue
            seen.add(target)
            column[target] = min(_COLUMN_CAP, column[source] + 1)
            children[source].append(target)
            queue.append(target)

    def rows_needed(step_id: str) -> int:
        kids = children.get(step_id, [])
        if not kids:
            return 1
        beside = [kid for kid in kids if column[kid] != column[step_id]]
        below = [kid for kid in kids if column[kid] == column[step_id]]
        beside_span = sum(rows_needed(kid) for kid in beside)
        below_span = sum(rows_needed(kid) for kid in below)
        return max(beside_span or 1, 1 + below_span)

    row_of: dict[str, int] = {}
    cursor = 0
    for step_id in spine_ids:
        row_of[step_id] = cursor
        cursor += rows_needed(step_id)

    def place(step_id: str) -> None:
        kids = children.get(step_id, [])
        beside = [kid for kid in kids if column[kid] != column[step_id]]
        below = [kid for kid in kids if column[kid] == column[step_id]]
        row = row_of[step_id]
        for kid in beside:
            row_of[kid] = row
            place(kid)
            row += rows_needed(kid)
        row = row_of[step_id] + 1
        for kid in below:
            row_of[kid] = row
            place(kid)
            row += rows_needed(kid)

    for step_id in spine_ids:
        place(step_id)
    last = max(row_of.values(), default=-1)
    for node in nodes:
        if node["id"] in row_of:
            continue
        last += 1
        row_of[node["id"]] = last
        column.setdefault(node["id"], 1)
    placed = [
        {"id": step_id, "row": row_of[step_id], "column": column.get(step_id, 0)}
        for step_id in row_of
    ]
    return placed, _spread_routes(placed, edges)


def _spread_routes(placed: list[dict], edges: list[dict]) -> list[dict]:
    position = {node["id"]: node for node in placed}
    routed: list[dict] = []
    lanes: list[dict] = []
    for edge in edges:
        source = position.get(edge["from"])
        target = position.get(edge["to"])
        if source is None or target is None:
            continue
        item = {"from": edge["from"], "to": edge["to"], "label": edge.get("label") or ""}
        source_column, source_row = source["column"], source["row"]
        target_column, target_row = target["column"], target["row"]
        column_clear = source_column == target_column and target_row > source_row and not any(
            node["column"] == source_column and source_row < node["row"] < target_row
            for node in placed
        )
        if column_clear:
            item["route"] = "straight"
        elif abs(source_column - target_column) == 1 and source_row == target_row:
            item["route"] = "side"
        else:
            item["route"] = "lane"
            if source_column == target_column:
                item["channel"] = source_column
                item["gutter"] = "left"
            else:
                item["channel"] = min(source_column, target_column)
            lanes.append(item)
        routed.append(item)
    grouped: dict[tuple, list[dict]] = {}
    for item in lanes:
        grouped.setdefault((item["channel"], item.get("gutter") or ""), []).append(item)

    def span(item: dict) -> int:
        return abs(position[item["to"]]["row"] - position[item["from"]]["row"])

    for group in grouped.values():
        lanes_open: list[list[tuple[int, int, str]]] = []
        for item in sorted(group, key=lambda edge: (span(edge), edge["from"], edge["to"], edge["label"])):
            start = min(position[item["from"]]["row"], position[item["to"]]["row"])
            end = max(position[item["from"]]["row"], position[item["to"]]["row"])
            chosen = None
            for index, occupied in enumerate(lanes_open):
                # Answers leaving one step share a line. A second step needs the next line.
                clear = all(
                    end <= other_start or start >= other_end or other_from == item["from"]
                    for other_start, other_end, other_from in occupied
                )
                if clear:
                    occupied.append((start, end, item["from"]))
                    chosen = index
                    break
            if chosen is None:
                lanes_open.append([(start, end, item["from"])])
                chosen = len(lanes_open) - 1
            item["lane"] = chosen
    return routed


def seal_chart(chart: dict, spine_ids: list[str]) -> dict:
    """Record the spine, and attach Spread when it crosses less than Spine."""
    for edge in chart.get("edges") or []:
        edge.pop("_source", None)
        edge.pop("_token", None)
    spine = set(spine_ids)
    for node in chart.get("nodes") or []:
        if node.get("id") in spine:
            node["spine"] = True
    chart["crossings"] = count_crossings(chart.get("nodes") or [], chart.get("edges") or [])
    spread_nodes, spread_edges = spread_layout(chart.get("nodes") or [], chart.get("edges") or [])
    spread_count = count_crossings(spread_nodes, spread_edges)
    spine_column = {node["id"]: node.get("column", 0) for node in chart.get("nodes") or []}
    moved = any(node.get("column", 0) != spine_column.get(node["id"], 0) for node in spread_nodes)
    if spread_count < chart["crossings"] and moved:
        chart["layouts"] = {
            "spread": {
                "crossings": spread_count,
                "nodes": spread_nodes,
                "edges": spread_edges,
            }
        }
    return chart


def _dedupe(edges: list[dict]) -> list[dict]:
    """Keep one arrow for each pair and label. An unlabeled copy of a labeled arrow goes."""
    kept: dict[tuple[str, str, str], dict] = {}
    for edge in edges:
        kept[(edge["from"], edge["to"], edge.get("label") or "")] = edge
    labeled = {(edge["from"], edge["to"]) for edge in kept.values() if edge.get("label")}
    return [
        edge for edge in kept.values()
        if edge.get("label") or (edge["from"], edge["to"]) not in labeled
    ]


def _first(root: Path, relatives: list[str]) -> tuple[str, str]:
    for relative in relatives:
        text = _read(root / relative)
        if text:
            return relative, text
    return "", ""


def _read(path: Path) -> str:
    try:
        if not path.is_file():
            return ""
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def _line_number(text: str, needles: list[str]) -> int:
    lines = text.splitlines()
    for needle in needles:
        for number, line in enumerate(lines, 1):
            if needle in line:
                return number
    return 1


def _attach_confirmation_outcomes(root: Path, node: dict) -> None:
    """Result heading and optional result rows on the completed-application page."""
    view = _read(root / "app/views/applications/process/confirmation/index.html.slim")
    if "part_refund" not in view or "build_section" not in view:
        return
    labels = _attribute_labels(root, "views/confirmation/result")
    refund = {"all": [{"eq": ["Detail", "refund", True]}, {"eq": ["Application", "outcome", "part"]}]}
    node["outcomes"] = {
        "headings": [
            {
                "text": _remission_text(root, "part_refund_html", "The amount to be refunded should be £n"),
                "rule": refund,
                "amount": "refund",
                "attributes": ["Detail.refund", "Application.outcome", "Detail.fee", "Application.amount_to_pay"],
            },
            {
                "text": _remission_text(root, "granted_html", "Granted help with fees"),
                "rule": {"not": {"blank": ["DecisionOverride"]}},
                "attributes": ["DecisionOverride"],
            },
            {
                "text": _remission_text(root, "callout_html", "Evidence of income needs to be checked"),
                "rule": {"eq": ["Application", "state", "waiting_for_evidence"]},
                "attributes": ["Application.state"],
            },
            {
                "text": _remission_text(root, "full_html", "Eligible for help with fees"),
                "rule": {"eq": ["Application", "outcome", "full"]},
                "attributes": ["Application.outcome", "Detail.refund"],
            },
            {
                "text": _remission_text(root, "part_html", "The applicant must pay £n towards the fee"),
                "rule": {"eq": ["Application", "outcome", "part"]},
                "amount": "pay",
                "attributes": ["Application.outcome", "Application.amount_to_pay", "Detail.refund"],
            },
            {
                "text": _remission_text(root, "none_html", "Not eligible for help with fees"),
                "rule": {"any": [
                    {"eq": ["Application", "outcome", "none"]},
                    {"eq": ["Application", "outcome", None]},
                ]},
                "attributes": ["Application.outcome", "Detail.refund"],
            },
        ],
        "results": [
            {
                "label": labels.get("discretion_applied?", "Delivery Manager Discretion"),
                "kind": "discretion",
                "attributes": ["Detail.discretion_applied"],
            },
            {
                "label": labels.get("savings_passed?", "Savings and investments"),
                "kind": "savings",
                "attributes": ["Saving.passed", "Detail.discretion_applied"],
            },
            {
                "label": labels.get("benefits_passed?", "Benefits"),
                "kind": "benefits",
                "attributes": [
                    "Application.benefits",
                    "Application.application_type",
                    "BenefitCheck.dwp_result",
                    "BenefitOverride.correct",
                ],
            },
            {
                "label": labels.get("income_passed?", "Income"),
                "kind": "income",
                "attributes": ["Application.application_type", "Application.outcome"],
            },
        ],
    }


def _remission_text(root: Path, key: str, fallback: str) -> str:
    text = _locale_value(root, "remissions", key) or fallback
    text = re.sub(r"<[^>]+>", "", text)
    text = text.replace("&nbsp;", " ").replace("✗", "").replace("✓", "")
    text = re.sub(r"\s+", " ", text).strip()
    return text.replace("%{amount_to_pay}", "£n")


def _locale_value(root: Path, parent: str, key: str) -> str:
    locale = root / "config" / "locales"
    if not locale.is_dir():
        return ""
    for path in sorted(locale.rglob("*.yml")):
        parent_indent = -1
        for line in _read(path).splitlines():
            if not line.strip() or line.lstrip().startswith("#"):
                continue
            indent = len(line) - len(line.lstrip(" "))
            stripped = line.strip()
            if re.match(rf"{re.escape(parent)}:\s*$", stripped):
                parent_indent = indent
                continue
            if parent_indent < 0:
                continue
            if indent <= parent_indent:
                parent_indent = -1
                continue
            match = re.match(rf"{re.escape(key)}:\s*(.*?)\s*$", stripped)
            if match and indent == parent_indent + 2:
                return _yaml_scalar(match.group(1))
    return ""


def _attach_questions(root: Path, node: dict, controller: str) -> None:
    fields = page_fields(root, controller)
    if not fields:
        return
    node["questions"] = [text for text, _attribute in fields]
    node["detail"] = f"{node['detail']}\n" + "\n".join(node["questions"])
    source = _read(root / controller) if controller.endswith("_controller.rb") else ""
    model = _model_name(_form_association(source)) if source else ""
    if not model:
        return
    form_text = _form_class_source(root, source)
    inputs = []
    for _text, attribute in fields:
        stored = _stored_attribute(form_text, attribute)
        inputs.append(f"{model}.{stored}" if stored else "")
    if any(inputs):
        node["inputs"] = inputs


def page_questions(root: Path, controller: str) -> list[str]:
    """Visible questions on the page a controller renders.

    A label or a fieldset legend is a question. Day, month, and year parts of a
    date are not, and neither is a question shown only when a condition is false.
    The wording comes from the form's locale, or from the legend text itself.
    """
    return [text for text, _attribute in page_fields(root, controller)]


def page_fields(root: Path, controller: str) -> list[tuple[str, str]]:
    """Each visible question and the attribute its control writes."""
    if not controller.endswith("_controller.rb"):
        return []
    source = _read(root / controller)
    view = _controller_view(root, controller)
    if not view:
        return []
    labels = _attribute_labels(root, _form_scope(source))
    return _questions_in_view(view, labels, set())


def _controller_view(root: Path, controller: str) -> Path | None:
    relative = controller[len("app/controllers/"):-len("_controller.rb")]
    folder = root / "app" / "views" / relative
    for name in ("index.html.slim", "show.html.slim", "new.html.slim"):
        path = folder / name
        if path.is_file():
            return path
    pages = [path for path in sorted(folder.glob("*.html.slim")) if not path.name.startswith("_")]
    if len(pages) == 1:
        return pages[0]
    return None


def _form_scope(source: str) -> str:
    match = re.search(r"@form\s*=\s*((?:[A-Z]\w*::)+[A-Z]\w*)\.new", source)
    if not match:
        return ""
    parts = []
    for piece in match.group(1).split("::"):
        parts.append(re.sub(r"(?<!^)(?=[A-Z])", "_", piece).lower())
    return "/".join(parts)


def _attribute_labels(root: Path, scope: str) -> dict[str, str]:
    if not scope:
        return {}
    locale = root / "config" / "locales"
    if not locale.is_dir():
        return {}
    labels: dict[str, str] = {}
    for path in sorted(locale.rglob("*.yml")):
        for key, value in _yaml_attributes(_read(path), scope).items():
            labels.setdefault(key, value)
    return labels


def _yaml_attributes(text: str, scope: str) -> dict[str, str]:
    lines = text.splitlines()
    found = -1
    indent = 0
    for index, line in enumerate(lines):
        stripped = line.strip()
        if stripped in {f"{scope}:", f"'{scope}':", f'"{scope}":'}:
            found = index
            indent = len(line) - len(line.lstrip(" "))
            break
    if found < 0:
        return {}
    labels: dict[str, str] = {}
    for line in lines[found + 1:]:
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        current = len(line) - len(line.lstrip(" "))
        if current <= indent:
            break
        match = re.match(r"^(\s*)([A-Za-z0-9_]+(?:\?)?):\s*(.*?)\s*$", line)
        if not match or len(match.group(1)) != indent + 2:
            continue
        value = _yaml_scalar(match.group(3))
        if value:
            labels[match.group(2)] = value
    return labels


def _questions_in_view(view: Path, labels: dict[str, str], seen: set[Path]) -> list[tuple[str, str]]:
    if view in seen or not view.is_file():
        return []
    seen.add(view)
    lines = _read(view).splitlines()
    questions: list[tuple[str, str]] = []
    skipped: list[tuple[int, bool]] = []

    def skipping() -> bool:
        return any(skip for _, skip in skipped)

    for index, line in enumerate(lines):
        indent = len(line) - len(line.lstrip(" "))
        while skipped and indent <= skipped[-1][0]:
            skipped.pop()
        stripped = line.strip()
        if not stripped or stripped.startswith("/"):
            continue
        if _opens_skip(stripped) or _opens_else(stripped) or stripped.startswith("aside"):
            skipped.append((indent, True))
            continue
        if _opens_if(stripped):
            skipped.append((indent, False))
            continue
        if skipping():
            continue
        partial = _rendered_partial(view, stripped)
        if partial is not None:
            for question, attribute in _questions_in_view(partial, labels, seen):
                _add_question(questions, question, attribute)
            continue
        block = _block(lines, index, indent)
        legend = re.match(r"^legend\.govuk-fieldset__legend(?:\s+(\S.*))?$", stripped)
        if legend:
            text = (legend.group(1) or "").strip()
            if text.startswith("="):
                text = ""
            _add_question(
                questions,
                text or _translated(block, labels, ""),
                _legend_attribute(lines, index),
            )
            continue
        label = re.search(r"=\s*f\.label\s+:(\w+)", stripped)
        if not label or _skipped_label(label.group(1), stripped) or _option_label(block):
            continue
        _add_question(
            questions,
            _translated(block, labels, label.group(1)),
            _control_attribute(lines, index, indent, label.group(1)),
        )
    return questions


def _opens_skip(line: str) -> bool:
    return bool(re.match(r"^-\s*if\s*!", line) or re.match(r"^-\s*unless\b", line))


def _opens_else(line: str) -> bool:
    return bool(re.match(r"^-\s*else\b", line))


def _opens_if(line: str) -> bool:
    return bool(re.match(r"^-\s*if\b", line)) and not _opens_skip(line)


def _option_label(block: list[str]) -> bool:
    """A yes or no answer beside a radio, not the question itself."""
    for line in block:
        match = re.search(r"""\bt\(\s*['"]([A-Za-z0-9_]+)['"]""", line)
        if match and (match.group(1).endswith(("_true", "_false", "_html")) or "_html" in match.group(1)):
            return True
    return False


def _skipped_label(name: str, line: str) -> bool:
    if name.startswith(("day_", "month_", "year_")):
        return True
    return "errors" in line or "class: 'error'" in line or 'class: "error"' in line


def _block(lines: list[str], index: int, indent: int) -> list[str]:
    collected = [lines[index]]
    for line in lines[index + 1:]:
        if not line.strip():
            collected.append(line)
            continue
        if len(line) - len(line.lstrip(" ")) <= indent:
            break
        collected.append(line)
    return collected


def _translated(block: list[str], labels: dict[str, str], attribute: str) -> str:
    for line in block:
        match = re.search(r"""\bt\(\s*['"]([A-Za-z0-9_]+)['"]""", line)
        if not match or match.group(1).endswith("_hint"):
            continue
        return labels.get(match.group(1)) or labels.get(attribute, "")
    return labels.get(attribute, "")


def _rendered_partial(view: Path, line: str) -> Path | None:
    match = re.search(r"""=\s*render\(\s*['"]([^'"]+)['"]|=\s*render\s+['"]([^'"]+)['"]""", line)
    if not match:
        return None
    name = match.group(1) or match.group(2)
    if name.startswith(("shared/", "/")):
        return None
    parts = name.split("/")
    file = parts[-1]
    if not file.startswith("_"):
        file = f"_{file}"
    if not file.endswith(".slim"):
        file += ".html.slim"
    path = view.parent.joinpath(*parts[:-1]) / file
    return path if path.is_file() else None


def _add_question(questions: list[tuple[str, str]], text: str, attribute: str = "") -> None:
    cleaned = " ".join(text.split())
    if cleaned and all(existing != cleaned for existing, _attribute in questions):
        questions.append((cleaned, attribute))


def _legend_attribute(lines: list[str], index: int) -> str:
    """The field a fieldset legend asks for, from its translation or its controls.

    The radios often sit at the same indent as the legend, so the search continues
    past the legend line until the next question.
    """
    indent = len(lines[index]) - len(lines[index].lstrip(" "))
    control = _control_attribute(lines, index, indent, "")
    if control:
        return control
    for line in _block(lines, index, indent):
        match = re.search(r"""\bt\(\s*['"]([A-Za-z0-9_]+)['"]""", line)
        if not match:
            continue
        key = match.group(1)
        if key.endswith(("_hint", "_html")) or re.search(r"_(?:true|false)$", key):
            continue
        if key.startswith(("day_", "month_", "year_")):
            continue
        return key
    return ""


def _control_attribute(lines: list[str], index: int, indent: int, label_attr: str) -> str:
    """Attribute the radios or field after a label write.

    A savings question labels one attribute and stores the answer on another,
    such as a threshold explanation whose radios are ``choice``.
    """
    found: list[str] = []
    for line in lines[index + 1:]:
        stripped = line.strip()
        if not stripped or stripped.startswith("/"):
            continue
        current = len(line) - len(line.lstrip(" "))
        if indent >= 0 and current < indent:
            break
        if re.match(r"legend\b", stripped) or stripped.startswith("h1"):
            break
        label = re.search(r"=\s*f\.label\s+:(\w+)", stripped)
        if label and not _skipped_label(label.group(1), stripped) and label.group(1) != label_attr:
            break
        match = re.search(
            r"=\s*f\.(?:radio_button|check_box|text_field|text_area|number_field)\s+:(\w+)",
            stripped,
        )
        if match and not _skipped_label(match.group(1), stripped):
            if match.group(1) not in found:
                found.append(match.group(1))
            continue
        if indent >= 0 and current <= indent and found:
            break
    if len(found) == 1:
        return found[0]
    return label_attr


def _form_class_source(root: Path, source: str) -> str:
    match = re.search(r"@form\s*=\s*((?:[A-Z]\w*::)+[A-Z]\w*)\.new", source)
    if not match:
        return ""
    parts = [
        re.sub(r"(?<!^)(?=[A-Z])", "_", piece).lower()
        for piece in match.group(1).split("::")
    ]
    return _read(root / "app" / "models" / Path(*parts).with_suffix(".rb"))


def _stored_attribute(form_text: str, attribute: str) -> str:
    """Column a form field is saved as, when the form renames it."""
    if not attribute:
        return ""
    body = _method(form_text, "fields_to_update")
    pairs = re.findall(r"\b([a-z_][a-z0-9_]*):\s*([a-z_][a-z0-9_]*)\b", body)
    for stored, field in pairs:
        if field == attribute and stored != attribute:
            return stored
    stored_names = {stored for stored, _field in pairs}
    if attribute in stored_names:
        return attribute
    prefixes = [stored for stored in stored_names if attribute.startswith(f"{stored}_")]
    if prefixes:
        return max(prefixes, key=len)
    return attribute


def _yaml_scalar(raw: str) -> str:
    text = raw.strip()
    if len(text) >= 2 and text[0] == text[-1] and text[0] in ("'", '"'):
        text = text[1:-1]
    if text.startswith(("|", ">")):
        return ""
    return re.sub(r"\s+", " ", text.replace("''", "'")).strip()


def _short(text: str, limit: int = 72) -> str:
    text = re.sub(r"\s+", " ", text).strip()
    if len(text) <= limit:
        return text
    return text[: limit - 1].rstrip() + "…"


def _humanize(symbol: str) -> str:
    words = {"dob": "Date of birth", "ni": "National Insurance"}
    if symbol in words:
        return words[symbol]
    return symbol.replace("_", " ").capitalize()


def unmapped_message(names: list[str]) -> str:
    if not names:
        return _UNMAPPED
    if len(names) == 1:
        return _UNMAPPED.replace("this repository", names[0], 1)
    joined = ", ".join(names)
    return _UNMAPPED.replace("this repository", joined, 1)
