// Stand-ins for the original files and page previews: the mock has no stored bytes, so
// it draws a plain page (SVG) naming the file, and writes XML/e-mail text from the data
// it has. Good enough to build and look at the preview layout; not the real documents.
import { HttpResponse } from 'msw';

import type { Invoice } from '../api/generated/schema';
import type { DocumentRecord } from './fixtures';

function escapeXml(value: string): string {
  return value.replace(/[<>&'"]/g, (char) => `&#${String(char.charCodeAt(0))};`);
}

/** An A4-proportioned page with the file name and grey text lines. */
function pageSvg(document: DocumentRecord, page: number): string {
  const data = document.final ?? document.extracted;
  const lines = Array.from({ length: 14 }, (_, index) => {
    const y = 300 + index * 46;
    const width = index % 4 === 3 ? 520 : 900 - (index % 3) * 60;
    return `<rect x="150" y="${String(y)}" width="${String(width)}" height="14" rx="4" fill="#d9dde3"/>`;
  }).join('');
  // The heading of the stand-in page: what the document is, by its type.
  const title =
    data && 'number' in data
      ? `Faktura ${data.number}`
      : data && 'traineeNumber' in data
        ? `Wniosek kursanta ${data.traineeNumber}`
        : document.file.filename;
  return `<svg xmlns="http://www.w3.org/2000/svg" width="1240" height="1754" viewBox="0 0 1240 1754">
<rect width="1240" height="1754" fill="#ffffff"/>
<text x="150" y="190" font-family="Arial, sans-serif" font-size="44" fill="#1a1e25">${escapeXml(title)}</text>
<text x="150" y="240" font-family="Arial, sans-serif" font-size="26" fill="#4a5263">${escapeXml(document.file.filename)} · ${String(page)}</text>
${lines}
<text x="150" y="1660" font-family="Arial, sans-serif" font-size="24" fill="#767f8e">Podgląd zastępczy (atrapa API)</text>
</svg>`;
}

const svgHeaders = { 'Content-Type': 'image/svg+xml' };

/** Authenticated files are revalidated on every use (openapi.yaml, file endpoints). */
function cacheHeaders(etag: string): Record<string, string> {
  return { 'Cache-Control': 'private, no-cache', ETag: `"${etag}"` };
}

/** `GET /api/documents/{id}/pages/{n}.png` of the mock: always inline. */
export function pagePreview(document: DocumentRecord, page: number): Response {
  return new HttpResponse(pageSvg(document, page), {
    headers: {
      ...svgHeaders,
      ...cacheHeaders(`${document.file.sha256}-${String(page)}`),
      'Content-Disposition': 'inline',
      'X-Content-Type-Options': 'nosniff',
    },
  });
}

function invoiceXml(document: DocumentRecord): string {
  const data = document.extracted as Invoice | null;
  if (!data) {
    return `<?xml version="1.0" encoding="UTF-8"?>\n<Faktura xmlns="http://crd.gov.pl/wzor/2025/06/25/13775/">\n  <!-- ${escapeXml(document.file.filename)}: mock file, no data -->\n</Faktura>\n`;
  }
  const lines = data.lines
    .map(
      (line) =>
        `    <FaWiersz>\n      <NrWierszaFa>${String(line.position)}</NrWierszaFa>\n      <P_7>${escapeXml(line.name)}</P_7>\n      <P_11>${line.netValue}</P_11>\n      <P_12>${line.vatRate}</P_12>\n    </FaWiersz>`,
    )
    .join('\n');
  return `<?xml version="1.0" encoding="UTF-8"?>
<Faktura xmlns="http://crd.gov.pl/wzor/2025/06/25/13775/">
  <Podmiot1><DaneIdentyfikacyjne><NIP>${data.seller.nip}</NIP><Nazwa>${escapeXml(data.seller.name)}</Nazwa></DaneIdentyfikacyjne></Podmiot1>
  <Podmiot2><DaneIdentyfikacyjne><NIP>${data.buyer.nip}</NIP><Nazwa>${escapeXml(data.buyer.name)}</Nazwa></DaneIdentyfikacyjne></Podmiot2>
  <Fa>
    <P_1>${data.issueDate}</P_1>
    <P_2>${escapeXml(data.number)}</P_2>
    <P_15>${data.totalGross}</P_15>
${lines}
  </Fa>
</Faktura>
`;
}

/** Types a browser must never render in the panel's origin: always attachments. */
const ATTACHMENT_TYPES = new Set(['application/xml', 'message/rfc822']);

/** `GET /api/documents/{id}/file` of the mock, with the contract's headers. */
export function documentFile(document: DocumentRecord, download: boolean): Response {
  const attachment = download || ATTACHMENT_TYPES.has(document.file.contentType);
  const disposition = `${attachment ? 'attachment' : 'inline'}; filename*=UTF-8''${encodeURIComponent(document.file.filename)}`;
  const common = {
    'Content-Disposition': disposition,
    'X-Content-Type-Options': 'nosniff',
    ...cacheHeaders(document.file.sha256),
  };
  switch (document.file.contentType) {
    case 'application/xml':
      return new HttpResponse(invoiceXml(document), {
        headers: {
          ...common,
          'Content-Type': 'application/xml; charset=utf-8',
          'Content-Security-Policy': "sandbox; default-src 'none'",
        },
      });
    case 'message/rfc822':
      return new HttpResponse(
        `From: klient@example.com\r\nTo: biuro@wektra.example\r\nSubject: ${document.file.filename}\r\n\r\nMock e-mail body.\r\n`,
        { headers: { ...common, 'Content-Type': 'message/rfc822' } },
      );
    default:
      // PDFs and images: the first page as a picture.
      return new HttpResponse(pageSvg(document, 1), { headers: { ...common, ...svgHeaders } });
  }
}
