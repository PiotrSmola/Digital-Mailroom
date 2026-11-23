"""The `0 KR` rate (0 % domestic) through the record, the KSeF XML and the PDF."""

from decimal import Decimal

import pypdfium2
from lxml import etree

from digital_mailroom.extraction.ksef import FA3_NAMESPACE, validate_fa3
from digital_mailroom.tools.synth.ksef_xml import render_ksef_xml
from digital_mailroom.tools.synth.records import (
    InvoiceLine,
    InvoiceRecord,
    VatRate,
    compute_rate_totals,
    generate_invoice_records,
)
from digital_mailroom.tools.synth.render_pdf import render_invoice_pdf

NS = {"fa": FA3_NAMESPACE}


def _record() -> InvoiceRecord:
    base = next(r for r in generate_invoice_records(seed=3, count=30) if not r.has_exempt_lines)
    lines = (
        InvoiceLine(
            position=1,
            name="Wynajem sali szkoleniowej",
            unit="godz.",
            quantity=Decimal(4),
            unit_net_price=Decimal("150.00"),
            net_value=Decimal("600.00"),
            vat_rate=VatRate.RATE_23,
        ),
        InvoiceLine(
            position=2,
            name="Usługa opodatkowana stawką 0%",
            unit="usł.",
            quantity=Decimal(1),
            unit_net_price=Decimal("1250.00"),
            net_value=Decimal("1250.00"),
            vat_rate=VatRate.RATE_0,
        ),
    )
    totals = compute_rate_totals(lines)
    net = sum((t.net for t in totals), Decimal("0.00"))
    vat = sum((t.vat for t in totals), Decimal("0.00"))
    data = base.model_dump() | {
        "lines": lines,
        "rate_totals": totals,
        "total_net": net,
        "total_vat": vat,
        "total_gross": net + vat,
    }
    return InvoiceRecord.model_validate(data)


def test_record_with_rate_zero_is_consistent() -> None:
    record = _record()
    assert [(t.rate, str(t.net), str(t.vat)) for t in record.rate_totals] == [
        (VatRate.RATE_23, "600.00", "138.00"),
        (VatRate.RATE_0, "1250.00", "0.00"),
    ]
    assert str(record.total_gross) == "1988.00"
    assert record.exemption_basis is None


def test_ksef_xml_puts_rate_zero_into_p_13_6_1_without_vat() -> None:
    xml = render_ksef_xml(_record())
    assert validate_fa3(xml) == []
    root = etree.fromstring(xml, etree.XMLParser(no_network=True, resolve_entities=False))
    summary = [
        etree.QName(child).localname
        for child in root.find("fa:Fa", NS)
        if etree.QName(child).localname.startswith(("P_13", "P_14", "P_15"))
    ]
    assert summary == ["P_13_1", "P_14_1", "P_13_6_1", "P_15"]
    assert root.findtext("fa:Fa/fa:P_13_6_1", namespaces=NS) == "1250.00"
    rates = [
        row.findtext("fa:P_12", namespaces=NS) for row in root.iterfind("fa:Fa/fa:FaWiersz", NS)
    ]
    assert rates == ["23", "0 KR"]


def test_pdf_prints_rate_zero_as_zero_percent() -> None:
    document = pypdfium2.PdfDocument(render_invoice_pdf(_record()))
    try:
        assert len(document) == 1
        text = document[0].get_textpage().get_text_range()
    finally:
        document.close()
    assert "0%" in text
    assert "1 250,00" in text
    assert "1 988,00" in text
