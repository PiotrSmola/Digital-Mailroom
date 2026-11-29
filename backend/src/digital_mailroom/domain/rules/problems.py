"""The problem a rule of a non-invoice document type reports.

Same shape as the invoice problems (`consistency.Problem`, `invoice.InvoiceProblem`): a
stable `code` (the rule), a stable `kind` (which of the rule's cases), a `field` path into
the extracted data, an English message for logs and string `params` for the panel's
texts. The pipeline stores it as `{rule, params}` (a `Finding` with `code`, `kind`,
`field` and `params`); the panel picks its sentence by `(code, kind)`.
"""

import dataclasses
from collections.abc import Mapping


@dataclasses.dataclass(frozen=True, slots=True)
class RuleProblem:
    code: str
    kind: str
    field: str
    message: str
    params: Mapping[str, str] = dataclasses.field(default_factory=dict)

    def __str__(self) -> str:
        return f"{self.code}: {self.message}"
