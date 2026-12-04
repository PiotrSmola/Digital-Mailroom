// Approved invoices as a file (openapi.yaml, `exports`): `GET /api/exports/invoices.csv`
// and `.xml` for a range of received days. Fetched, not linked: a link would show the
// error's raw JSON as a page (an expired session, a range over 366 days); fetched, an
// error is an ApiError the view reports in a notification.
import { apiFetch } from './http';

export type ExportFormat = 'csv' | 'xml';

const ACCEPT: Record<ExportFormat, string> = {
  csv: 'text/csv, */*;q=0.1',
  xml: 'application/xml, */*;q=0.1',
};

/** The file name of `Content-Disposition: attachment; filename="..."`, if any. */
export function attachmentName(header: string | null): string | null {
  if (!header) return null;
  const match = /filename\*?=(?:UTF-8'')?"?([^";]+)"?/i.exec(header);
  return match?.[1] ? decodeURIComponent(match[1]) : null;
}

/** Hands a blob to the browser as a download. */
function save(blob: Blob, filename: string): void {
  const url = URL.createObjectURL(blob);
  const link = document.createElement('a');
  link.href = url;
  link.download = filename;
  link.hidden = true;
  document.body.append(link);
  link.click();
  link.remove();
  // After the click has handed the bytes over.
  setTimeout(() => {
    URL.revokeObjectURL(url);
  }, 0);
}

/**
 * Downloads the approved invoices received between `from` and `to` (inclusive, Europe/Warsaw
 * days). Resolves with the file name once the browser has the file; rejects with an
 * ApiError (`forbidden`, `invalid_date_range`, `not_authenticated`, `network_error`, ...).
 */
export async function downloadInvoiceExport(format: ExportFormat, range: { from: string; to: string }): Promise<string> {
  const query = new URLSearchParams({ from: range.from, to: range.to }).toString();
  const response = await apiFetch(`/api/exports/invoices.${format}?${query}`, { headers: { Accept: ACCEPT[format] } });
  const blob = await response.blob();
  const filename = attachmentName(response.headers.get('Content-Disposition')) ?? `invoices-${range.from}-${range.to}.${format}`;
  save(blob, filename);
  return filename;
}
