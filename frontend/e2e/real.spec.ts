// The production panel through nginx, with the real API, broker and fake LLM.
import { randomUUID } from 'node:crypto';

import { expect, test } from '@playwright/test';

import type { DocumentAccepted, WsServerMessage } from '../src/api/types';

test('signs in, uploads a document, sees it processed and signs out', async ({ page }) => {
  const password = process.env.E2E_DEMO_PASSWORD;
  if (!password) throw new Error('Set E2E_DEMO_PASSWORD to the disposable stack demo password.');

  const events: WsServerMessage[] = [];
  page.on('websocket', (socket) => {
    if (new URL(socket.url()).pathname !== '/ws') return;
    socket.on('framereceived', ({ payload }) => {
      if (typeof payload === 'string') events.push(JSON.parse(payload) as WsServerMessage);
    });
  });

  await page.goto('/');
  await expect(page.getByRole('heading', { name: 'Zaloguj się' })).toBeVisible();
  await page.getByLabel('E-mail').fill('admin@wektra.example');
  await page.getByLabel('Hasło').fill(password);
  await page.getByRole('button', { name: 'Zaloguj się' }).click();
  await expect(page.getByRole('heading', { name: 'Skrzynka' })).toBeVisible();
  await expect.poll(() => events.some((event) => event.type === 'hello')).toBe(true);

  const nonce = randomUUID();
  const filename = `customer-${nonce}.eml`;
  await page.getByRole('button', { name: 'Prześlij dokumenty' }).click();
  const dialog = page.getByRole('dialog', { name: 'Prześlij dokumenty' });
  const response = page.waitForResponse(
    (reply) => new URL(reply.url()).pathname === '/api/documents' && reply.request().method() === 'POST',
  );
  await dialog.getByTestId('upload-input').setInputFiles({
    name: filename,
    mimeType: 'message/rfc822',
    buffer: Buffer.from([
      'From: customer@example.test', 'To: intake@example.test',
      `Subject: Project enquiry ${nonce}`, '', 'Could you send me the training schedule?',
    ].join('\r\n')),
  });
  const accepted = await response;
  expect(accepted.status()).toBe(202);
  const { id } = (await accepted.json()) as DocumentAccepted;
  await expect(dialog.getByText('Przesłano', { exact: true })).toBeVisible();
  await dialog.getByRole('link', { name: 'Otwórz dokument' }).click();
  await expect(page).toHaveURL((url) => url.pathname === `/documents/${id}`);
  await expect(page.getByRole('heading', { level: 1, name: filename })).toBeVisible();
  await expect.poll(
    () => events.some((event) => event.type === 'document.status_changed'
      && event.id === id && event.status === 'NEEDS_REVIEW'),
    { timeout: 20_000 },
  ).toBe(true);
  await expect(page.getByText('Do sprawdzenia', { exact: true })).toBeVisible();
  await expect(page.getByRole('heading', { level: 2, name: 'Historia przetwarzania' })).toBeVisible();

  await page.getByRole('button', { name: /^Konto:/ }).click();
  await page.getByRole('menuitem', { name: 'Wyloguj się' }).click();
  await expect(page.getByRole('heading', { name: 'Zaloguj się' })).toBeVisible();
  await page.goto(`/documents/${id}`);
  await expect(page).toHaveURL(/\/login\?next=/);
});
