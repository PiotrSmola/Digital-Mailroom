import { fireEvent, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { http, HttpResponse } from 'msw';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import { ACCOUNTING_REVIEWER, ADMIN, renderApp } from '../../../test/render';
import { mockDb, server } from '../../../test/server';
import { FetchXhr } from './fetchXhr.test-helper';
import { MAX_UPLOAD_BYTES } from './uploadFile';

function pdf(name: string, content = name): File {
  return new File([`%PDF-1.4 ${content}`], name, { type: 'application/pdf' });
}

async function openDialog() {
  const rendered = renderApp('/');
  // `accept` would drop the refused files before the panel sees them; a user can still
  // pick "all files" in the system dialog.
  const user = userEvent.setup({ applyAccept: false });
  await screen.findByRole('link', { name: 'invoice-pdf-0002.pdf' });
  await user.click(screen.getByRole('button', { name: 'Prześlij dokumenty' }));
  const dialog = await screen.findByRole('dialog', { name: 'Prześlij dokumenty' });
  return { ...rendered, user, dialog, input: within(dialog).getByTestId('upload-input') };
}

function item(dialog: HTMLElement, name: string): HTMLElement {
  return within(within(dialog).getByRole('list', { name: 'Przesyłane pliki' }))
    .getByText(name)
    .closest('li') as HTMLElement;
}

describe('uploading from the inbox', () => {
  beforeEach(() => {
    vi.stubGlobal('XMLHttpRequest', FetchXhr);
  });

  it('uploads the chosen file, links the new document and refreshes the list', async () => {
    const { user, dialog, input } = await openDialog();
    expect(dialog).toHaveAccessibleDescription(/do 10 MB każdy/);

    await user.upload(input, pdf('faktura-FV-0412.pdf'));
    await waitFor(() => {
      expect(item(dialog, 'faktura-FV-0412.pdf')).toHaveTextContent('Przesłano');
    });
    const created = mockDb.all().find((document) => document.file.filename === 'faktura-FV-0412.pdf');
    expect(created?.uploadedBy?.email).toBe('admin@wektra.example');
    expect(within(item(dialog, 'faktura-FV-0412.pdf')).getByRole('link', { name: 'Otwórz dokument' })).toHaveAttribute(
      'href',
      `/documents/${created?.id ?? ''}`,
    );
    expect(within(dialog).getByRole('status')).toHaveTextContent('faktura-FV-0412.pdf: przesłano.');

    // The footer button (the other "Zamknij" is the cross in the corner).
    const [close] = within(dialog).getAllByRole('button', { name: 'Zamknij' }).slice(-1);
    if (!close) throw new Error('no close button');
    await user.click(close);
    await waitFor(() => {
      expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
    });
    expect(await screen.findByRole('link', { name: 'faktura-FV-0412.pdf' })).toBeInTheDocument();
    // Focus returns to the button that opened the dialog.
    expect(screen.getByRole('button', { name: 'Prześlij dokumenty' })).toHaveFocus();
  });

  it('links a duplicate to the document already in the system', async () => {
    const { user, dialog, input } = await openDialog();
    await user.upload(input, [pdf('pierwszy.pdf', 'same bytes'), pdf('drugi.pdf', 'same bytes')]);
    await waitFor(() => {
      expect(item(dialog, 'drugi.pdf')).toHaveTextContent('Ten plik jest już w systemie.');
    });
    const first = mockDb.all().find((document) => document.file.filename === 'pierwszy.pdf');
    expect(within(item(dialog, 'drugi.pdf')).getByRole('link', { name: 'Otwórz istniejący dokument' })).toHaveAttribute(
      'href',
      `/documents/${first?.id ?? ''}`,
    );
  });

  it('links a duplicate also when the document with the same bytes was rejected', async () => {
    const { user, dialog, input } = await openDialog();
    await user.upload(input, pdf('odrzucony.pdf', 'rejected bytes'));
    await waitFor(() => {
      expect(item(dialog, 'odrzucony.pdf')).toHaveTextContent('Przesłano');
    });
    const first = mockDb.all().find((document) => document.file.filename === 'odrzucony.pdf');
    if (!first) throw new Error('not uploaded');
    // The pipeline stops it for a person, who rejects it.
    mockDb.settle();
    const settled = mockDb.find(first.id);
    if (!settled) throw new Error('gone');
    mockDb.reject(ADMIN, first.id, { version: settled.version, reason: 'illegible' });
    expect(mockDb.find(first.id)?.status).toBe('REJECTED');

    await user.upload(input, pdf('jeszcze-raz.pdf', 'rejected bytes'));
    await waitFor(() => {
      expect(item(dialog, 'jeszcze-raz.pdf')).toHaveTextContent('Ten plik jest już w systemie.');
    });
    expect(within(item(dialog, 'jeszcze-raz.pdf')).getByRole('link', { name: 'Otwórz istniejący dokument' })).toHaveAttribute(
      'href',
      `/documents/${first.id}`,
    );
  });

  it('refuses empty, too large and unsupported files before sending them', async () => {
    const requests = vi.fn();
    server.events.on('request:start', ({ request }) => {
      if (request.url.endsWith('/api/documents')) requests();
    });
    const { user, dialog, input } = await openDialog();
    await user.upload(input, [
      new File([], 'pusty.pdf', { type: 'application/pdf' }),
      new File([new Uint8Array(MAX_UPLOAD_BYTES + 1)], 'ogromny.pdf', { type: 'application/pdf' }),
      new File(['x'], 'notatki.txt', { type: 'text/plain' }),
    ]);
    expect(item(dialog, 'pusty.pdf')).toHaveTextContent('Wybrany plik jest pusty.');
    expect(item(dialog, 'ogromny.pdf')).toHaveTextContent('Plik jest za duży. Największy dozwolony rozmiar to 10 MB.');
    expect(item(dialog, 'notatki.txt')).toHaveTextContent('Ten typ pliku nie jest obsługiwany.');
    expect(requests).not.toHaveBeenCalled();
    server.events.removeAllListeners();
  });

  it('translates a server error', async () => {
    server.use(http.post('*/api/documents', () => HttpResponse.json({ code: 'internal_error' }, { status: 500 }), { once: true }));
    const { user, dialog, input } = await openDialog();
    await user.upload(input, pdf('skan.pdf'));
    await waitFor(() => {
      expect(item(dialog, 'skan.pdf')).toHaveTextContent('Błąd po stronie serwera. Spróbuj ponownie za chwilę.');
    });
    expect(within(dialog).getByRole('status')).toHaveTextContent('skan.pdf: Błąd po stronie serwera.');
  });

  it('cancels a file waiting in the queue', async () => {
    mockDb.options.latency = 100;
    try {
      const { user, dialog, input } = await openDialog();
      await user.upload(input, [pdf('a.pdf'), pdf('b.pdf')]);
      await user.click(within(item(dialog, 'b.pdf')).getByRole('button', { name: 'Anuluj wysyłanie pliku b.pdf' }));
      expect(item(dialog, 'b.pdf')).toHaveTextContent('Anulowano');
      await waitFor(() => {
        expect(item(dialog, 'a.pdf')).toHaveTextContent('Przesłano');
      });
      expect(mockDb.all().some((document) => document.file.filename === 'b.pdf')).toBe(false);
    } finally {
      mockDb.options.latency = 0;
    }
  });

  it('uploads files dropped anywhere on the inbox', async () => {
    renderApp('/', { user: ACCOUNTING_REVIEWER });
    await screen.findByRole('link', { name: 'invoice-pdf-0002.pdf' });
    const file = pdf('upuszczony.pdf');
    const dataTransfer = { types: ['Files'], files: [file], dropEffect: 'none' };

    fireEvent.dragEnter(window, { dataTransfer });
    fireEvent.dragOver(window, { dataTransfer });
    expect(screen.getByText('Upuść pliki, aby je przesłać')).toBeInTheDocument();
    fireEvent.drop(window, { dataTransfer });
    expect(screen.queryByText('Upuść pliki, aby je przesłać')).not.toBeInTheDocument();

    const dialog = await screen.findByRole('dialog', { name: 'Prześlij dokumenty' });
    await waitFor(() => {
      expect(item(dialog, 'upuszczony.pdf')).toHaveTextContent('Przesłano');
    });
    // A reviewer's own upload stays visible to them until it is classified.
    expect(mockDb.all().find((document) => document.file.filename === 'upuszczony.pdf')?.uploadedBy?.id).toBe(ACCOUNTING_REVIEWER.id);

    // Nothing opened the dialog but the drop: focus goes to the header's upload button.
    fireEvent.keyDown(dialog, { key: 'Escape' });
    await waitFor(() => {
      expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
    });
    expect(screen.getByRole('button', { name: 'Prześlij dokumenty' })).toHaveFocus();
  });

  it('ignores drags that carry no files', async () => {
    renderApp('/');
    await screen.findByRole('link', { name: 'invoice-pdf-0002.pdf' });
    fireEvent.dragEnter(window, { dataTransfer: { types: ['text/plain'], files: [] } });
    expect(screen.queryByText('Upuść pliki, aby je przesłać')).not.toBeInTheDocument();
  });
});
