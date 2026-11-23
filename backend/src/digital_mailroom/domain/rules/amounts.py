"""Invoice arithmetic, following the FA(3) conventions (FIELD_MAP section 10).

- line: `net_value = round_half_up(quantity * unit_net_price, 2)`
- per VAT rate: `net = sum of line net values`, `vat = round_half_up(net * rate / 100, 2)`
  (VAT is computed on the per-rate sum, not per line)
- invoice: `total_net = sum of rate nets`, `total_vat = sum of rate VATs`,
  `total_gross = total_net + total_vat`

Money is `Decimal` everywhere, never float.
"""

from collections.abc import Sequence
from decimal import ROUND_HALF_UP, Decimal

from digital_mailroom.domain.types.invoice import CENT, InvoiceLine, RateTotal, VatRate


def round_money(value: Decimal) -> Decimal:
    """Round half up to 0.01, the convention for every computed amount."""
    return value.quantize(CENT, rounding=ROUND_HALF_UP)


def line_net_value(quantity: Decimal, unit_net_price: Decimal) -> Decimal:
    return round_money(quantity * unit_net_price)


def vat_for(net: Decimal, rate: VatRate) -> Decimal:
    """VAT of a per-rate net sum; 0.00 for `0 KR` and `zw`."""
    percent = rate.percent
    if percent is None:
        return round_money(Decimal(0))
    return round_money(net * percent / 100)


def compute_rate_totals(lines: Sequence[InvoiceLine]) -> tuple[RateTotal, ...]:
    """Per-rate totals in `VatRate` declaration order, only for the rates present."""
    totals: list[RateTotal] = []
    for rate in VatRate:
        nets = [line.net_value for line in lines if line.vat_rate is rate]
        if nets:
            net = sum(nets, Decimal("0.00"))
            totals.append(RateTotal(rate=rate, net=net, vat=vat_for(net, rate)))
    return tuple(totals)
