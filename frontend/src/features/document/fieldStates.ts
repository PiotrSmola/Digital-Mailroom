// Where each finding and field state is shown: at a leaf field (`totalGross`), at a section
// or row (`lines`, `rateTotals[1]`), or for the whole document (no field). See
// docs/api/README.md, "Findings and field states".
import type { FieldState, FieldStateBasis, FindingCode } from '../../api/enums';
import type { DetailFindingFragment, DocumentDetailQuery } from './documentDetail.generated';

export type DetailDocument = NonNullable<DocumentDetailQuery['document']>;

export interface FieldInfo {
  /**
   * The state of the value; null when the leaf has no state row (an absent optional
   * value: the contract gives those none) but a failed finding points at it, e.g.
   * `bank_account`/`missing` at `payment.bankAccount`.
   */
  state: FieldState | null;
  /** Failed findings pointing at this exact path. */
  findings: DetailFindingFragment[];
  /** What the state rests on (contract 1.2): XML, the source text or a rule. */
  basis: FieldStateBasis | null;
  /** With basis `rule`: the rule that vouched for (or failed) the value. */
  rule: FindingCode | null;
}

export interface FindingIndex {
  /**
   * What is known about a leaf path (`lines[0].netValue`): its state with the failed
   * findings at it, or only the findings when the value is absent. Undefined when neither.
   */
  field: (path: string) => FieldInfo | undefined;
  /** Failed findings whose `field` is exactly `path` (leaves and containers alike). */
  at: (path: string) => DetailFindingFragment[];
  /** Failed findings without a field: about the whole document. */
  document: DetailFindingFragment[];
  /** Every failed finding, in the order the stages wrote them. */
  failed: DetailFindingFragment[];
  /** Rules that held. */
  passedCount: number;
  /** How many leaf fields are in each state. */
  stateCounts: Partial<Record<FieldState, number>>;
}

export function indexFindings(document: Pick<DetailDocument, 'findings' | 'fieldStates'>): FindingIndex {
  const states = new Map(document.fieldStates.map((entry) => [entry.path, entry]));
  const failed = document.findings.filter((finding) => !finding.passed);
  const byField = new Map<string, DetailFindingFragment[]>();
  for (const finding of failed) {
    if (!finding.field) continue;
    byField.set(finding.field, [...(byField.get(finding.field) ?? []), finding]);
  }
  const stateCounts: Partial<Record<FieldState, number>> = {};
  for (const entry of document.fieldStates) stateCounts[entry.state] = (stateCounts[entry.state] ?? 0) + 1;
  return {
    field: (path) => {
      const entry = states.get(path);
      const findings = byField.get(path);
      if (!entry) return findings ? { state: null, findings, basis: null, rule: null } : undefined;
      return { state: entry.state, findings: findings ?? entry.findings, basis: entry.basis ?? null, rule: entry.rule ?? null };
    },
    at: (path) => byField.get(path) ?? [],
    document: failed.filter((finding) => !finding.field),
    failed,
    passedCount: document.findings.filter((finding) => finding.passed).length,
    stateCounts,
  };
}

/** The finding's field path with list indexes, e.g. `lines[2].netValue` -> ['lines', 2, 'netValue']. */
export function pathSegments(path: string): (string | number)[] {
  const segments: (string | number)[] = [];
  for (const part of path.split('.')) {
    const match = /^([^[]+)((?:\[\d+\])*)$/.exec(part);
    if (!match) {
      segments.push(part);
      continue;
    }
    segments.push(match[1] ?? part);
    for (const index of (match[2] ?? '').matchAll(/\[(\d+)\]/g)) segments.push(Number(index[1]));
  }
  return segments;
}
