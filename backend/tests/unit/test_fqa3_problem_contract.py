"""Fix-batch QA 3: the `Problem` contract of `consistency_problems`.

Every (code, kind) of the README table ("Consistency problems") is reachable by a
constructed invoice, its `field` resolves to a real attribute path of that invoice, its
`params` are the documented ones (all strings), the README table lists exactly what the
code can produce, and problems come in the documented order (the table's, except that
`rate_totals` reports row by row with `missing_rate` last).
"""

import copy
import re
from collections.abc import Callable
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from digital_mailroom.domain.rules.consistency import (
    ConsistencyCheck,
    Problem,
    ProblemKind,
    consistency_problems,
)
from digital_mailroom.domain.types.invoice import Invoice
from digital_mailroom.tools.synth import records

README = Path(records.__file__).parent / "README.md"
Key = tuple[str, str]


def _base() -> dict[str, Any]:
    return {
        "number": "FV/1/11/2026",
        "issue_date": "2026-11-10",
        "sale_date": "2026-11-10",
        "place_of_issue": "Kraków",
        "currency": "PLN",
        "seller": {
            "name": "Ubezpieczenia Budzyń S.A.",
            "nip": "3779358054",
            "address_line1": "plac Niepodległości 21",
            "address_line2": "17-340 Żywiec",
            "country_code": "PL",
        },
        "buyer": {
            "name": "Centrum Szkoleń Zawodowych Wektra",
            "nip": "5832741092",
            "address_line1": "ul. Wektorowa 12",
            "address_line2": "90-361 Łódź",
            "country_code": "PL",
        },
        "lines": [
            {
                "position": 1,
                "name": "Usługa serwisowa",
                "unit": "usł.",
                "quantity": "2",
                "unit_net_price": "100.00",
                "net_value": "200.00",
                "vat_rate": "23",
            },
            {
                "position": 2,
                "name": "Materiały",
                "unit": "szt.",
                "quantity": "1",
                "unit_net_price": "50.00",
                "net_value": "50.00",
                "vat_rate": "8",
            },
        ],
        "rate_totals": [
            {"rate": "23", "net": "200.00", "vat": "46.00"},
            {"rate": "8", "net": "50.00", "vat": "4.00"},
        ],
        "total_net": "250.00",
        "total_vat": "50.00",
        "total_gross": "300.00",
        "payment": {
            "due_date": "2026-11-24",
            "form": "6",
            "bank_account": "65098128657135216173113632",
            "paid": False,
            "payment_date": None,
        },
        "exemption_basis": None,
    }


def _exempt(data: dict[str, Any]) -> None:
    """Line 2 exempt: 23 % row plus a `zw` row, basis given."""
    data["lines"][1]["vat_rate"] = "zw"
    data["rate_totals"][1] = {"rate": "zw", "net": "50.00", "vat": "0.00"}
    data["total_vat"] = "46.00"
    data["total_gross"] = "296.00"
    data["exemption_basis"] = "art. 43 ust. 1 pkt 37 ustawy o VAT"


def _breaks(change: Callable[[dict[str, Any]], None]) -> dict[str, Any]:
    data = _base()
    change(data)
    return data


def _set(path: tuple[Any, ...], value: Any) -> Callable[[dict[str, Any]], None]:
    def apply(data: dict[str, Any]) -> None:
        node: Any = data
        for step in path[:-1]:
            node = node[step]
        node[path[-1]] = value

    return apply


def _duplicate_rate(data: dict[str, Any]) -> None:
    data["rate_totals"].append(copy.deepcopy(data["rate_totals"][0]))


def _unexpected_rate(data: dict[str, Any]) -> None:
    data["rate_totals"].append({"rate": "5", "net": "10.00", "vat": "0.50"})


def _missing_rate(data: dict[str, Any]) -> None:
    del data["rate_totals"][1]


def _unpaid_transfer_without_account(data: dict[str, Any]) -> None:
    data["payment"]["bank_account"] = None


def _exempt_without_basis(data: dict[str, Any]) -> None:
    _exempt(data)
    data["exemption_basis"] = None


def _bad_nip(party: str) -> Callable[[dict[str, Any]], None]:
    def apply(data: dict[str, Any]) -> None:
        nip = data[party]["nip"]
        data[party]["nip"] = nip[:-1] + str((int(nip[-1]) + 1) % 10)

    return apply


# (code, kind) -> constructor of an invoice that has that problem.
CASES: dict[Key, Callable[[], dict[str, Any]]] = {
    ("line_positions", "not_sequential"): lambda: _breaks(_set(("lines", 1, "position"), 3)),
    ("line_net_value", "mismatch"): lambda: _breaks(_set(("lines", 1, "net_value"), "51.00")),
    ("rate_totals", "duplicate_rate"): lambda: _breaks(_duplicate_rate),
    ("rate_totals", "unexpected_rate"): lambda: _breaks(_unexpected_rate),
    ("rate_totals", "net_mismatch"): lambda: _breaks(_set(("rate_totals", 1, "net"), "49.00")),
    ("rate_totals", "vat_mismatch"): lambda: _breaks(_set(("rate_totals", 0, "vat"), "47.00")),
    ("rate_totals", "missing_rate"): lambda: _breaks(_missing_rate),
    ("totals", "net_mismatch"): lambda: _breaks(_set(("total_net",), "251.00")),
    ("totals", "vat_mismatch"): lambda: _breaks(_set(("total_vat",), "51.00")),
    ("totals", "gross_mismatch"): lambda: _breaks(_set(("total_gross",), "301.00")),
    ("due_date", "before_issue_date"): lambda: _breaks(_set(("payment", "due_date"), "2026-11-09")),
    ("payment", "paid_without_date"): lambda: _breaks(_set(("payment", "paid"), True)),
    ("payment", "date_without_paid"): lambda: _breaks(
        _set(("payment", "payment_date"), "2026-11-12")
    ),
    ("seller_nip", "checksum"): lambda: _breaks(_bad_nip("seller")),
    ("buyer_nip", "checksum"): lambda: _breaks(_bad_nip("buyer")),
    ("bank_account", "missing"): lambda: _breaks(_unpaid_transfer_without_account),
    ("bank_account", "checksum"): lambda: _breaks(
        _set(("payment", "bank_account"), "65098128657135216173113633")
    ),
    ("exemption_basis", "missing"): lambda: _breaks(_exempt_without_basis),
    ("exemption_basis", "unexpected"): lambda: _breaks(_set(("exemption_basis",), "art. 1")),
}


def resolve(invoice: Invoice, path: str) -> object:
    """Follow `a.b[2].c` through attributes and 0-based list indexes; raises when any step
    is not a real attribute or index."""
    node: object = invoice
    for part in path.split("."):
        match = re.fullmatch(r"([a-z_]+)((?:\[\d+\])*)", part)
        assert match, f"bad path step {part!r} in {path!r}"
        name, indexes = match.groups()
        assert name in type(node).model_fields, f"{type(node).__name__} has no field {name!r}"  # type: ignore[attr-defined]
        node = getattr(node, name)
        for index in re.findall(r"\[(\d+)\]", indexes):
            assert isinstance(node, tuple), f"{part!r} is not a list in {path!r}"
            node = node[int(index)]  # IndexError when out of range
    return node


def _problems(
    data: dict[str, Any], tolerance: Decimal = Decimal(0)
) -> tuple[Invoice, list[Problem]]:
    invoice = Invoice.model_validate(data)
    return invoice, consistency_problems(invoice, tolerance=tolerance)


def test_the_base_invoice_is_consistent() -> None:
    assert _problems(_base())[1] == []
    data = _base()
    _exempt(data)
    assert _problems(data)[1] == []


# --------------------------------------------------------------- README table


def _readme_table() -> list[tuple[str, str, str, tuple[str, ...]]]:
    """(code, kind, field, params) of the table rows under "### Consistency problems"."""
    text = README.read_text(encoding="utf-8")
    section = (
        text.split("### Consistency problems", 1)[1].split("\n### ", 1)[0].split("\n## ", 1)[0]
    )
    rows = []
    for line in section.splitlines():
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if len(cells) == 5 and cells[0].startswith("`") and cells[0] != "`code`":
            code, kind, field = (c.strip("`") for c in cells[:3])
            params = tuple(re.findall(r"`(\w+)`", cells[3]))
            rows.append((code, kind, field, params))
    return rows


def test_the_readme_table_was_parsed() -> None:
    assert len(_readme_table()) == len(CASES) == 19


def test_the_readme_table_lists_exactly_the_reachable_pairs() -> None:
    table = [(code, kind) for code, kind, _, _ in _readme_table()]
    assert len(set(table)) == len(table)
    assert set(table) == set(CASES)


def test_every_code_and_kind_of_the_enums_is_in_the_table() -> None:
    table = _readme_table()
    assert {c for c, _, _, _ in table} == {c.value for c in ConsistencyCheck}
    assert {k for _, k, _, _ in table} == {k.value for k in ProblemKind}


def _broken_invoice_problems() -> list[Problem]:
    """An invoice with 14 of the 19 kinds (all but gross_mismatch, missing_rate,
    paid_without_date and the two `missing` kinds)."""
    data = _base()
    data["lines"][1]["position"] = 3
    data["lines"][0]["net_value"] = "201.00"
    data["rate_totals"][0]["vat"] = "49.00"
    data["rate_totals"].append(copy.deepcopy(data["rate_totals"][0]))
    data["rate_totals"].append({"rate": "5", "net": "10.00", "vat": "0.50"})
    data["rate_totals"][1]["net"] = "49.00"
    data["total_net"], data["total_vat"], data["total_gross"] = "1.00", "2.00", "3.00"
    data["payment"]["due_date"] = "2026-11-01"
    data["payment"]["payment_date"] = "2026-11-12"
    data["seller"]["nip"] = "3779358055"
    data["buyer"]["nip"] = "5832741093"
    data["payment"]["bank_account"] = "65098128657135216173113633"
    data["exemption_basis"] = "art. 1"
    return _problems(data)[1]


def test_codes_come_in_the_order_of_the_readme_table() -> None:
    table_codes = list(dict.fromkeys(code for code, _, _, _ in _readme_table()))
    found = list(dict.fromkeys(p.code.value for p in _broken_invoice_problems()))
    assert len(found) == 10
    assert [code for code in table_codes if code in found] == found


def _documented_position(problem: Problem, table: list[Key]) -> tuple[int, float, int]:
    """Where the README puts `problem`: codes in table order; within `rate_totals` row by
    row (a row's kinds in table order) and `missing_rate` last; other kinds in table order."""
    pair = (problem.code.value, problem.kind.value)
    code_rank = next(i for i, (code, _) in enumerate(table) if code == pair[0])
    row: float = 0
    if problem.code is ConsistencyCheck.RATE_TOTALS:
        match = re.match(r"rate_totals\[(\d+)\]", problem.field)
        row = int(match.group(1)) if match else float("inf")
    return code_rank, row, table.index(pair)


def test_kinds_come_in_the_documented_order() -> None:
    table = [(code, kind) for code, kind, _, _ in _readme_table()]
    problems = _broken_invoice_problems()
    assert len({(p.code, p.kind) for p in problems}) == 14
    # Outside rate_totals the kinds follow the table exactly.
    found = list(dict.fromkeys((p.code.value, p.kind.value) for p in problems))
    others = [pair for pair in found if pair[0] != "rate_totals"]
    assert [pair for pair in table if pair in others] == others
    # With missing_rate too: positions never go back.
    data = _base()
    data["rate_totals"][0]["vat"] = "47.00"
    data["rate_totals"].append({"rate": "5", "net": "10.00", "vat": "0.50"})
    data["rate_totals"].append(copy.deepcopy(data["rate_totals"][0]))
    data["rate_totals"][0]["net"] = "199.00"
    del data["rate_totals"][1]
    for case in (problems, _problems(data)[1]):
        positions = [_documented_position(p, table) for p in case]
        assert positions == sorted(positions)
    rate_kinds = [p.kind for p in _problems(data)[1] if p.code is ConsistencyCheck.RATE_TOTALS]
    assert rate_kinds == [
        ProblemKind.NET_MISMATCH,
        ProblemKind.VAT_MISMATCH,
        ProblemKind.UNEXPECTED_RATE,
        ProblemKind.DUPLICATE_RATE,
        ProblemKind.MISSING_RATE,
    ]


def test_rate_totals_problems_are_in_row_order_and_missing_rate_comes_last() -> None:
    problems = [p for p in _broken_invoice_problems() if p.code is ConsistencyCheck.RATE_TOTALS]
    rows = [int(re.search(r"\[(\d+)\]", p.field).group(1)) for p in problems]  # type: ignore[union-attr]
    assert rows == sorted(rows)
    data = _base()
    data["rate_totals"][0]["net"] = "199.00"
    del data["rate_totals"][1]
    kinds = [p.kind for p in _problems(data)[1] if p.code is ConsistencyCheck.RATE_TOTALS]
    assert kinds[-1] is ProblemKind.MISSING_RATE


# ------------------------------------------------------------- reachability


@pytest.mark.parametrize("key", list(CASES), ids=lambda key: "/".join(key))
def test_each_code_and_kind_is_reachable_with_a_resolvable_field(key: Key) -> None:
    invoice, problems = _problems(CASES[key]())
    matching = [p for p in problems if (p.code.value, p.kind.value) == key]
    assert len(matching) == 1, [(p.code.value, p.kind.value, p.field) for p in problems]
    problem = matching[0]
    resolve(invoice, problem.field)
    assert isinstance(problem.message, str)
    assert problem.message
    assert str(problem) == f"{problem.code.value}: {problem.message}"


@pytest.mark.parametrize("key", list(CASES), ids=lambda key: "/".join(key))
def test_field_and_params_match_the_readme_row(key: Key) -> None:
    row = next(r for r in _readme_table() if (r[0], r[1]) == key)
    _, _, field_pattern, params = row
    _, problems = _problems(CASES[key]())
    problem = next(p for p in problems if (p.code.value, p.kind.value) == key)
    # `lines[i].net_value` stands for any index.
    assert re.fullmatch(re.escape(field_pattern).replace(r"\[i\]", r"\[\d+\]"), problem.field)
    assert set(problem.params) == set(params)
    assert all(isinstance(v, str) for v in problem.params.values())


def test_a_problem_names_the_offending_line_by_its_index_not_its_position() -> None:
    data = _base()
    data["lines"][0]["position"] = 7
    data["lines"][1]["position"] = 9
    data["lines"][1]["net_value"] = "51.00"
    _, problems = _problems(data)
    mismatch = next(p for p in problems if p.code is ConsistencyCheck.LINE_NET_VALUE)
    assert mismatch.field == "lines[1].net_value"
    assert mismatch.params["position"] == "9"
    assert {p.field for p in problems if p.code is ConsistencyCheck.LINE_POSITIONS} == {"lines"}


def test_every_problem_of_a_heavily_broken_invoice_resolves() -> None:
    data = _base()
    for case in CASES.values():
        other = case()
        for key in ("seller", "buyer", "payment", "total_net", "total_vat", "total_gross"):
            if other[key] != _base()[key]:
                data[key] = other[key]
    invoice, problems = _problems(data)
    assert problems
    for problem in problems:
        resolve(invoice, problem.field)


def test_a_paid_invoice_is_not_checked_for_due_date_or_a_missing_account() -> None:
    for key in (("due_date", "before_issue_date"), ("bank_account", "missing")):
        data = CASES[key]()
        data["payment"].update(paid=True, payment_date="2026-11-12")
        assert _problems(data)[1] == []
    # A printed account is checked (mod 97) whether the invoice is paid or not.
    data = CASES[("bank_account", "checksum")]()
    data["payment"].update(paid=True, payment_date="2026-11-12")
    assert [(p.code.value, p.kind.value) for p in _problems(data)[1]] == [
        ("bank_account", "checksum")
    ]


def test_an_absent_due_date_or_payment_is_not_a_problem() -> None:
    data = _base()
    data["payment"] = {"form": "1"}
    assert _problems(data)[1] == []
    data["payment"] = {}
    assert _problems(data)[1] == []
