"""Fix-batch QA 3: official sample -> `Invoice` -> our FA(3) -> `parse_fa3` -> same facts.

The test-only mapper of `test_invoice_official_samples.py` turns the in-scope official MF
samples into `Invoice` data; `render_ksef_xml` writes them back and the key fields of the
original and of the re-rendered document must agree (what FA(3) carries, not our fixed
`Adnotacje` block or system fields). The PDF renderer must take the same invoices.
"""

import importlib.util
from decimal import Decimal
from pathlib import Path
from typing import Any

import pypdfium2
import pytest

from digital_mailroom.domain.rules.consistency import consistency_problems
from digital_mailroom.domain.types.invoice import Invoice, VatRate
from digital_mailroom.extraction.ksef import parse_fa3
from digital_mailroom.tools.synth.ksef_xml import render_ksef_xml
from digital_mailroom.tools.synth.render_pdf import render_invoice_pdf


def _load_mapper() -> Any:
    """The test-only mapper module (a test module of its own, loaded by path)."""
    path = Path(__file__).with_name("test_invoice_official_samples.py")
    spec = importlib.util.spec_from_file_location("official_samples_mapper", path)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


_MAPPER = _load_mapper()
IN_SCOPE: tuple[int, ...] = _MAPPER.IN_SCOPE
NS: dict[str, str] = _MAPPER.NS
OFFICIAL_DIR: Path = _MAPPER.OFFICIAL_DIR
sample_to_invoice_data = _MAPPER.sample_to_invoice_data


def _original(number: int) -> bytes:
    return (Path(OFFICIAL_DIR) / f"FA_3_Przyklad_{number}.xml").read_bytes()


def _facts(xml: bytes) -> dict[str, Any]:
    """Key fields of an FA(3) document, read straight from the XML."""
    root, problems = parse_fa3(xml)
    assert problems == []
    assert root is not None

    def text(path: str) -> str | None:
        found = root.xpath(f"{path}/text()", namespaces=NS)
        return str(found[0]) if found else None

    rates = {}
    for rate in VatRate:
        net = text(f"fa:Fa/fa:{rate.net_field}")
        if net is not None:
            vat = text(f"fa:Fa/fa:{rate.vat_field}") if rate.vat_field else None
            rates[rate.value] = (Decimal(net), Decimal(vat) if vat else None)
    return {
        "number": text("fa:Fa/fa:P_2"),
        "issue_date": text("fa:Fa/fa:P_1"),
        "seller_nip": text("fa:Podmiot1/fa:DaneIdentyfikacyjne/fa:NIP"),
        "buyer_nip": text("fa:Podmiot2/fa:DaneIdentyfikacyjne/fa:NIP"),
        "seller_name": text("fa:Podmiot1/fa:DaneIdentyfikacyjne/fa:Nazwa"),
        "rates": rates,
        "gross": Decimal(text("fa:Fa/fa:P_15") or "nan"),
        "lines": [
            (
                text(f"fa:Fa/fa:FaWiersz[{i}]/fa:P_7"),
                Decimal(text(f"fa:Fa/fa:FaWiersz[{i}]/fa:P_11") or "nan"),
                text(f"fa:Fa/fa:FaWiersz[{i}]/fa:P_12"),
                text(f"fa:Fa/fa:FaWiersz[{i}]/fa:P_8A") is not None,
                text(f"fa:Fa/fa:FaWiersz[{i}]/fa:P_8B") is not None,
                text(f"fa:Fa/fa:FaWiersz[{i}]/fa:P_9A") is not None,
            )
            for i in range(1, len(root.xpath("fa:Fa/fa:FaWiersz", namespaces=NS)) + 1)
        ],
        "paid": text("fa:Fa/fa:Platnosc/fa:Zaplacono") == "1",
        "payment_date": text("fa:Fa/fa:Platnosc/fa:DataZaplaty"),
        "form": text("fa:Fa/fa:Platnosc/fa:FormaPlatnosci"),
        "due_date": text("fa:Fa/fa:Platnosc/fa:TerminPlatnosci/fa:Termin"),
        "account": text("fa:Fa/fa:Platnosc/fa:RachunekBankowy/fa:NrRB"),
        "has_payment_block": bool(root.xpath("fa:Fa/fa:Platnosc", namespaces=NS)),
        "exemption_basis": text("fa:Fa/fa:Adnotacje/fa:Zwolnienie/fa:P_19A"),
    }


def _invoice(number: int) -> Invoice:
    return Invoice.model_validate(sample_to_invoice_data(_original(number)))


@pytest.mark.parametrize("number", IN_SCOPE)
def test_sample_renders_back_to_fa3_with_the_same_key_fields(number: int) -> None:
    original = _original(number)
    rendered = render_ksef_xml(_invoice(number))
    before, after = _facts(original), _facts(rendered)
    # The sale date of a period sample (OkresFa) is rendered as P_6: not compared here.
    assert after == before


@pytest.mark.parametrize("number", IN_SCOPE)
def test_rendering_the_rendered_sample_again_is_a_fixed_point(number: int) -> None:
    once = render_ksef_xml(_invoice(number))
    again = render_ksef_xml(Invoice.model_validate(sample_to_invoice_data(once)))
    assert again == once


@pytest.mark.parametrize("number", IN_SCOPE)
def test_the_rules_say_the_same_before_and_after_the_round_trip(number: int) -> None:
    rendered = Invoice.model_validate(sample_to_invoice_data(render_ksef_xml(_invoice(number))))
    original = _invoice(number)
    assert rendered.model_dump() == original.model_dump()
    assert consistency_problems(rendered) == consistency_problems(original) == []


@pytest.mark.parametrize("number", IN_SCOPE)
def test_sample_renders_as_a_pdf_with_its_number_and_gross(number: int) -> None:
    invoice = _invoice(number)
    document = pypdfium2.PdfDocument(render_invoice_pdf(invoice))
    try:
        text = " ".join(" ".join(page.get_textpage().get_text_range() for page in document).split())
    finally:
        document.close()
    assert invoice.number in text
    assert "None" not in text
    assert f"{invoice.total_gross:,.2f}".replace(",", " ").replace(".", ",") in text


def test_payment_presence_matches_the_originals() -> None:
    """Sample 1 paid, 9 and 24/25 with details, 26 without any payment block."""
    facts = {n: _facts(render_ksef_xml(_invoice(n))) for n in IN_SCOPE}
    assert facts[1]["paid"] and facts[1]["payment_date"] == "2026-01-27"
    assert facts[1]["account"] is None and facts[1]["due_date"] is None
    assert not facts[26]["has_payment_block"]
    assert facts[9]["account"] == "73111111111111111111111111"
