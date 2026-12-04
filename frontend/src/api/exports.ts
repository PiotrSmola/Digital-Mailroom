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
  if (!match?.[1]) return null;
  try {
    return decodeURIComponent(match[1]);
  } catch {
    // Not percent-encoded after all (a literal "%" in the name): use it as it is.
    return match[1];
  }
}

/** How long the object URL of a download stays valid after the click. */
export const REVOKE_AFTER_MS = 1000;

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
  // A moment after the click: some browsers read the blob asynchronously.
  setTimeout(() => {
    URL.revokeObjectURL(url);
  }, REVOKE_AFTER_MS);
}

/**
 * Downloads the approved invoices received between `from` and `to` (inclusive, Europe/Warsaw
 * days). Resolves once the browser has the file, with its name and how many approved
 * invoices the server left out of it (`X-Export-Skipped`: data that is not a valid
 * invoice, or that the XML schema refuses); rejects with an ApiError (`forbidden`,
 * `invalid_date_range`, `not_authenticated`, `network_error`, ...).
 */
export async function downloadInvoiceExport(
  format: ExportFormat,
  range: { from: string; to: string },
): Promise<{ filename: string; skipped: number }> {
  const query = new URLSearchParams({ from: range.from, to: range.to }).toString();
  const response = await apiFetch(`/api/exports/invoices.${format}?${query}`, { headers: { Accept: ACCEPT[format] } });
  const blob = await response.blob();
  const filename = attachmentName(response.headers.get('Content-Disposition')) ?? `invoices-${range.from}-${range.to}.${format}`;
  save(blob, filename);
  return { filename, skipped: skippedCount(response.headers.get('X-Export-Skipped')) };
}

/** `X-Export-Skipped` as a count; 0 when absent or not a whole number. */
export function skippedCount(header: string | null): number {
  const value = Number(header?.trim() ?? '');
  return Number.isInteger(value) && value > 0 ? value : 0;
}
