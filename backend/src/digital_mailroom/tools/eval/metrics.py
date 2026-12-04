"""Compare structured values and report the effect of each approval policy."""

import math
import re
import unicodedata
from collections import defaultdict
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation

from digital_mailroom.domain.rules.bank_account import normalize_nrb
from digital_mailroom.domain.rules.customer_email import CustomerEmailRule
from digital_mailroom.domain.rules.nip import normalize_nip
from digital_mailroom.domain.rules.trainee_request import TraineeRequestRule
from digital_mailroom.domain.status import DocumentStatus, Stage
from digital_mailroom.tools.synth.emails import EmailDefect
from digital_mailroom.tools.synth.manifest import ManifestEntry
from digital_mailroom.tools.synth.records import DEFECT_RULES, Defect
from digital_mailroom.tools.synth.trainee_requests import TraineeDefect

_DECIMAL_FIELD = re.compile(
    r"(?:total_(?:net|vat|gross)|lines\[\d+\]\.(?:quantity|unit_net_price|net_value)"
    r"|rate_totals\[\d+\]\.(?:net|vat))"
)

# Policy rows of the report, named as the evaluation plan names its variants.
EXTRACTION_ONLY = "Extraction only"
EXTRACTION_AND_RULES = "Extraction + rules"
FULL_PIPELINE = "Extraction + rules + grounding (full pipeline)"


def _leaves(value: object, path: str = "") -> Iterator[tuple[str, object]]:
    if isinstance(value, Mapping) and value:
        for key, item in value.items():
            yield from _leaves(item, f"{path}.{key}" if path else str(key))
    elif isinstance(value, list) and value:
        for index, item in enumerate(value):
            yield from _leaves(item, f"{path}[{index}]")
    elif value is not None:
        yield path, value


def _normalized(path: str, value: object) -> object:
    if not isinstance(value, str):
        return value
    if path.endswith(".nip"):
        return normalize_nip(value)
    if path == "payment.bank_account":
        return normalize_nrb(value)
    if _DECIMAL_FIELD.fullmatch(path):
        try:
            return Decimal(value)
        except InvalidOperation:
            return value
    normalized = " ".join(unicodedata.normalize("NFC", value).split())
    return (
        normalized if path in ("number", "course_code", "trainee_number") else normalized.casefold()
    )


def _same(path: str, expected: object, actual: object) -> bool:
    if type(expected) is not type(actual):
        return False
    return bool(_normalized(path, expected) == _normalized(path, actual))


@dataclass(frozen=True)
class Observation:
    manifest: ManifestEntry
    doc_type: str | None
    status: DocumentStatus
    extracted: Mapping[str, object] | None
    approved: bool
    rules_passed: bool
    seconds: Mapping[Stage, float]
    variant_approvals: Mapping[str, bool] = field(default_factory=dict)
    # Codes of the failed validation findings (field states left out).
    failed_rules: frozenset[str] = frozenset()

    @property
    def fields(self) -> tuple[int, int]:
        expected = dict(
            _leaves({k: v for k, v in self.manifest.expected.items() if k != "defects"})
        )
        actual = dict(_leaves(self.extracted)) if self.extracted is not None else {}
        if self.doc_type != self.manifest.doc_type.value:
            return 0, len(expected.keys() | actual.keys())
        return (
            sum(
                _same(path, value, actual[path])
                for path, value in expected.items()
                if path in actual
            ),
            len(expected.keys() | actual.keys()),
        )

    @property
    def correct(self) -> bool:
        matches, total = self.fields
        return (
            self.extracted is not None
            and self.doc_type == self.manifest.doc_type.value
            and total > 0
            and matches == total
            and not self.manifest.defects
        )

    @property
    def total_seconds(self) -> float:
        """Time in the measured stages, retries included."""
        return sum(self.seconds.values())


@dataclass(frozen=True)
class HistoryCounts:
    """Dev invoices of the evaluated sellers run before the evaluated documents."""

    automatic: int = 0  # approved by the pipeline
    reviewed: int = 0  # sent to review, approved by the evaluation reviewer
    missing: int = 0  # failed: not part of the history
    lost: int = 0  # approved, but no longer approved at the end (a failed export)

    @property
    def total(self) -> int:
        return self.automatic + self.reviewed + self.missing


def _ratio(part: int, total: int) -> str:
    return f"{part}/{total} ({part / total:.1%})" if total else "0/0 (—)"


def percentile(values: Sequence[float], share: float) -> float:
    """Nearest-rank percentile (`share` in 0..1) of a non-empty sequence."""
    if not values:
        raise ValueError("no values")
    ordered = sorted(values)
    return ordered[max(math.ceil(share * len(ordered)), 1) - 1]


# The rule each trainee request and e-mail defect breaks (invoices: `DEFECT_RULES`).
OTHER_DEFECT_RULES: dict[str, str] = {
    TraineeDefect.TRAINEE_NUMBER_FORMAT: TraineeRequestRule.TRAINEE_NUMBER_FORMAT,
    TraineeDefect.UNKNOWN_TRAINEE: TraineeRequestRule.TRAINEE_REGISTRY,
    TraineeDefect.UNKNOWN_COURSE: TraineeRequestRule.TRAINEE_REGISTRY,
    TraineeDefect.TRAINEE_COURSE_MISMATCH: TraineeRequestRule.TRAINEE_REGISTRY,
    EmailDefect.INVALID_SENDER_ADDRESS: CustomerEmailRule.SENDER_ADDRESS,
}


def defect_rule(name: str) -> str:
    """The rule (finding code) the manifest defect `name` breaks."""
    if name in OTHER_DEFECT_RULES:
        return str(OTHER_DEFECT_RULES[name])
    return DEFECT_RULES[Defect(name)]


def markdown(
    observations: Sequence[Observation],
    *,
    provider: str,
    models: Sequence[str] = (),
    history: HistoryCounts | None = None,
) -> str:
    groups: dict[tuple[str, str], list[Observation]] = defaultdict(list)
    for row in observations:
        groups[(row.manifest.doc_type.value, row.manifest.form.value)].append(row)
    lines = [
        "# Digital Mailroom evaluation",
        "",
        f"Language model provider `{provider}`"
        + (f", models {', '.join(f'`{model}`' for model in models)}" if models else "")
        + f". Documents evaluated **{len(observations)}**.",
    ]
    if history is not None and history.total:
        lines += [
            "",
            f"Supplier account history: {history.total} earlier (dev) invoices of the "
            "evaluated sellers went through the pipeline before the run, not scored: "
            f"{history.automatic} approved automatically, {history.reviewed} approved by a "
            f"reviewer after review, {history.missing} not approved"
            + (f", {history.lost} no longer approved at the end" if history.lost else "")
            + ".",
        ]
    lines += [
        "",
        "A document needs attention when it has a deliberate defect, the classification is wrong, "
        "or an extracted field differs from the manifest after normalization.",
        "",
        "| Document type | Form | Field accuracy | Failures before export |",
        "| --- | --- | ---: | ---: |",
    ]
    for (doc_type, form), rows in sorted(groups.items()):
        scores = [row.fields for row in rows]
        accuracy = _ratio(sum(ok for ok, _ in scores), sum(total for _, total in scores))
        failures = sum(row.status is DocumentStatus.FAILED for row in rows)
        lines.append(f"| {doc_type} | {form} | {accuracy} | {failures} |")

    correct = [row.correct for row in observations]
    good = sum(correct)
    lines.extend(
        [
            "",
            "The first two policies are comparisons on the same run. They use the observed "
            "extraction and rule results. The full pipeline row shows actual approvals.",
            "",
            "| Policy | Accurate approvals | Documents needing attention withheld "
            "| Correct documents withheld |",
            "| --- | ---: | ---: | ---: |",
        ]
    )
    policies = [
        (EXTRACTION_ONLY, [row.extracted is not None for row in observations]),
        (EXTRACTION_AND_RULES, [row.rules_passed for row in observations]),
        (FULL_PIPELINE, [row.approved for row in observations]),
    ]
    variants = dict.fromkeys(label for row in observations for label in row.variant_approvals)
    policies.extend(
        (label, [row.variant_approvals.get(label, False) for row in observations])
        for label in variants
    )
    for label, approvals in policies:
        paired = list(zip(correct, approvals, strict=True))
        accurate = _ratio(sum(ok and approved for ok, approved in paired), sum(approvals))
        attention = _ratio(
            sum(not ok and not approved for ok, approved in paired), len(observations) - good
        )
        unnecessary = _ratio(sum(ok and not approved for ok, approved in paired), good)
        lines.append(f"| {label} | {accurate} | {attention} | {unnecessary} |")

    defective: dict[str, list[Observation]] = defaultdict(list)
    for row in observations:
        for name in row.manifest.defects:
            defective[name].append(row)
    if defective:
        lines.extend(
            [
                "",
                "Deliberate defects. Withheld: the pipeline did not approve the document. "
                "Rule failed: the rule the defect breaks reported it.",
                "",
                "| Defect | Rule | Documents | Withheld | Rule failed |",
                "| --- | --- | ---: | ---: | ---: |",
            ]
        )
        for name, rows in sorted(defective.items()):
            rule = defect_rule(name)
            withheld = sum(not row.approved for row in rows)
            fired = sum(rule in row.failed_rules for row in rows)
            lines.append(
                f"| {name} | `{rule}` | {len(rows)} | {_ratio(withheld, len(rows))} "
                f"| {_ratio(fired, len(rows))} |"
            )

    lines.extend(["", "| Stage | Documents | Mean seconds per document |", "| --- | ---: | ---: |"])
    for stage in Stage:
        values = [row.seconds[stage] for row in observations if stage in row.seconds]
        if values:
            lines.append(f"| {stage.value} | {len(values)} | {sum(values) / len(values):.3f} |")
    totals = [row.total_seconds for row in observations if row.seconds]
    if totals:
        lines.extend(
            [
                "",
                "| Seconds per document (all stages) | Mean | p50 | p95 | Max |",
                "| --- | ---: | ---: | ---: | ---: |",
                f"| {len(totals)} documents | {sum(totals) / len(totals):.3f} "
                f"| {percentile(totals, 0.5):.3f} | {percentile(totals, 0.95):.3f} "
                f"| {max(totals):.3f} |",
            ]
        )
    return "\n".join(lines) + "\n"
