"""A static cost limit for GraphQL operations (validation rule `QueryCostLimit`).

The estimate, computed on the document before anything runs (fragments expanded):

- every selected field costs 1, times the multiplier of where it is;
- below a list root field (`documents`, `failedDocuments`), the multiplier is the page
  size it asks for: `page: {first: N}` as a literal, `MAX_PAGE_SIZE` when `first` comes
  from a variable (validation does not see variable values), the default page size
  otherwise.

Nested lists inside one document (findings, lines, stage runs) are bounded by the data,
not by the query, and count once. An operation over `MAX_COST` is refused with
`invalid_request` before any statement runs. The panel's largest query (the document
details, about 150 fields) and its list pages (100 rows of about 20 fields) stay well
below the limit; dozens of aliased full lists do not.
"""

from typing import Any, Final

from graphql import (
    FieldNode,
    FragmentDefinitionNode,
    FragmentSpreadNode,
    GraphQLError,
    InlineFragmentNode,
    IntValueNode,
    ObjectValueNode,
    OperationDefinitionNode,
    SelectionSetNode,
    ValidationContext,
    ValidationRule,
    VariableNode,
)

from digital_mailroom.api.graphql.documents import DEFAULT_PAGE_SIZE, MAX_PAGE_SIZE

MAX_COST: Final = 10_000
LIST_ROOT_FIELDS: Final = frozenset({"documents", "failedDocuments"})


def _page_size(field: FieldNode) -> int:
    for argument in field.arguments or ():
        if argument.name.value != "page":
            continue
        value = argument.value
        if isinstance(value, VariableNode):
            return MAX_PAGE_SIZE
        if isinstance(value, ObjectValueNode):
            for item in value.fields:
                if item.name.value != "first":
                    continue
                if isinstance(item.value, IntValueNode):
                    return max(1, min(int(item.value.value), MAX_PAGE_SIZE))
                return MAX_PAGE_SIZE
    return DEFAULT_PAGE_SIZE


class QueryCostLimit(ValidationRule):
    def __init__(self, context: ValidationContext) -> None:
        super().__init__(context)
        self._fragments = {
            definition.name.value: definition.selection_set
            for definition in context.document.definitions
            if isinstance(definition, FragmentDefinitionNode)
        }

    def _cost(
        self,
        selection_set: SelectionSetNode | None,
        multiplier: int,
        seen: frozenset[str],
        root: bool,
    ) -> int:
        if selection_set is None:
            return 0
        total = 0
        for selection in selection_set.selections:
            if isinstance(selection, FieldNode):
                inner = multiplier
                if root and selection.name.value in LIST_ROOT_FIELDS:
                    inner = multiplier * _page_size(selection)
                total += multiplier + self._cost(selection.selection_set, inner, seen, False)
            elif isinstance(selection, InlineFragmentNode):
                total += self._cost(selection.selection_set, multiplier, seen, root)
            elif isinstance(selection, FragmentSpreadNode):
                name = selection.name.value
                if name in seen:  # a cycle; NoFragmentCyclesRule reports it
                    continue
                total += self._cost(self._fragments.get(name), multiplier, seen | {name}, root)
            if total > MAX_COST:
                return total
        return total

    def enter_operation_definition(self, node: OperationDefinitionNode, *_: Any) -> None:
        cost = self._cost(node.selection_set, 1, frozenset(), True)
        if cost > MAX_COST:
            self.report_error(
                GraphQLError(
                    f"The query is too expensive (estimated cost over {MAX_COST}).",
                    node,
                )
            )
