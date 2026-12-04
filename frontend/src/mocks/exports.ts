// The invoice exports of the mock (openapi.yaml, `exportInvoicesCsv`/`Xml`): approved and
// exported invoices received in the range, from `final`, with the contract's rules for
// who may export and which ranges are valid. The files are short but well-formed; the
// panel only hands them to the browser.
import type { Invoice } from '../api/generated/schema';
import type { User } from '../api/types';
import { MockApiError, type MockDb } from './db';
import type { DocumentRecord } from './fixtures';
import { canSee } from './scope';

/** The longest range the contract accepts (`invalid_date_range` beyond). */
const MAX_DAYS = 366;

const CSV_COLUMNS = [
  'document_id', 'received_date', 'number', 'issue_date', 'sale_date', 'seller_name', 'seller_nip', 'buyer_nip',
  'total_net', 'total_vat', 'total_gross', 'currency', 'due_date', 'bank_account', 'paid', 'approved_at', 'approved_by',
] as const;

function isDay(value: string | null): value is string {
  return value !== null && /^\d{4}-\d{2}-\d{2}$/.test(value) && !Number.isNaN(Date.parse(`${value}T00:00:00Z`));
}

/** `from`/`to` of the query, or 422: missing or malformed is `invalid_request`, backwards or too long `invalid_date_range`. */
function readRange(url: URL): { from: string; to: string } {
  const from = url.searchParams.get('from');
  const to = url.searchParams.get('to');
  if (!isDay(from) || !isDay(to)) {
    throw new MockApiError(422, 'invalid_request', { errors: [{ path: isDay(from) ? 'to' : 'from', type: 'date_from_datetime_parsing' }] });
  }
  const days = (Date.parse(`${to}T00:00:00Z`) - Date.parse(`${from}T00:00:00Z`)) / 86_400_000 + 1;
  if (days < 1 || days > MAX_DAYS) throw new MockApiError(422, 'invalid_date_range');
  return { from, to };
}

/** Admins and the accounting reviewers export (`403 forbidden` for anyone else). */
function requireExporter(user: User): void {
  if (user.role !== 'admin' && user.department !== 'accounting') throw new MockApiError(403, 'forbidden');
}

function selected(db: MockDb, user: User, range: { from: string; to: string }): { document: DocumentRecord; invoice: Invoice }[] {
  return db
    .all()
    .filter((document) => canSee(user, document) && document.docType === 'invoice')
    .filter((document) => document.status === 'APPROVED' || document.status === 'EXPORTED')
    .filter((document) => document.referenceDate >= range.from && document.referenceDate <= range.to)
    .flatMap((document) => (document.final && 'number' in document.final ? [{ document, invoice: document.final }] : []))
    .sort((a, b) => a.document.receivedAt.localeCompare(b.document.receivedAt));
}

/** RFC 4180 cell, with the contract's guard against spreadsheet formulas. */
function cell(value: string | boolean | null | undefined): string {
  if (value === null || value === undefined) return '';
  let text = String(value);
  if (/^[=+\-@\t\r]/.test(text)) text = `'${text}`;
  return /[",\r\n]/.test(text) ? `"${text.replaceAll('"', '""')}"` : text;
}

function escapeXml(text: string): string {
  return text.replaceAll('&', '&amp;').replaceAll('<', '&lt;').replaceAll('>', '&gt;').replaceAll('"', '&quot;');
}

function attachment(body: string, type: string, filename: string, skipped: number): Response {
  return new Response(body, {
    status: 200,
    headers: {
      'Content-Type': type,
      'Content-Disposition': `attachment; filename="${filename}"`,
      'X-Export-Skipped': String(skipped),
    },
  });
}

/** Line positions the XML schema refuses: a position repeated (openapi.yaml, ExportSkipped). */
function repeatsPositions(invoice: Invoice): boolean {
  const positions = invoice.lines.map((line) => line.position);
  return new Set(positions).size !== positions.length;
}

export function exportInvoices(db: MockDb, request: Request, format: 'csv' | 'xml'): Response {
  const user = db.requireUser();
  requireExporter(user);
  const range = readRange(new URL(request.url));
  const rows = selected(db, user, range);
  const filename = `invoices-${range.from}-${range.to}.${format}`;
  if (format === 'csv') {
    const lines = [CSV_COLUMNS.join(',')];
    for (const { document, invoice } of rows) {
      lines.push(
        [
          document.id, document.referenceDate, invoice.number, invoice.issueDate, invoice.saleDate, invoice.seller.name,
          invoice.seller.nip, invoice.buyer.nip, invoice.totalNet, invoice.totalVat, invoice.totalGross, invoice.currency,
          invoice.payment.dueDate, invoice.payment.bankAccount, invoice.payment.paid, document.review?.reviewedAt ?? document.updatedAt,
          document.review?.reviewer?.email ?? '',
        ]
          .map(cell)
          .join(','),
      );
    }
    return attachment(`${lines.join('\r\n')}\r\n`, 'text/csv; charset=utf-8', filename, 0);
  }
  const written = rows.filter(({ invoice }) => !repeatsPositions(invoice));
  const invoices = written
    .map(
      ({ document, invoice }) =>
        `  <invoice document-id="${document.id}" received-date="${document.referenceDate}">\n` +
        `    <number>${escapeXml(invoice.number)}</number>\n` +
        `    <issue_date>${invoice.issueDate}</issue_date>\n` +
        `    <seller><name>${escapeXml(invoice.seller.name)}</name><nip>${invoice.seller.nip}</nip></seller>\n` +
        `    <total_gross>${invoice.totalGross}</total_gross>\n` +
        `  </invoice>\n`,
    )
    .join('');
  const xml =
    `<?xml version="1.0" encoding="UTF-8"?>\n` +
    `<invoices xmlns="urn:digital-mailroom:export:invoices:1" from="${range.from}" to="${range.to}">\n${invoices}</invoices>\n`;
  return attachment(xml, 'application/xml; charset=utf-8', filename, rows.length - written.length);
}
