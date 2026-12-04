// The inbox in a browser on the mock API: server-side filters kept in the URL, opening a
// document, uploads by button and by drag and drop (with the real XMLHttpRequest
// progress path through the service worker), live updates, axe in both themes and both
// layouts, and review screenshots (only with E2E_SCREENSHOTS=1).
import { expect, test, type Page } from '@playwright/test';

import { expectNoAxeViolations, mockCounts, openWithTheme, signIn, type Theme } from './helpers';

const outputDir = process.env.E2E_OUTPUT_DIR ?? 'test-results';

interface MockDbHandle {
  all(): { id: string; status: string; version: number; file: { filename: string } }[];
  currentUser(): unknown;
  upload(user: unknown, file: { name: string; type: string; size: number; sha256: string }): { id: string };
  reject(user: unknown, id: string, request: object): unknown;
}

/** Someone else uploads a document (the mock's in-page server announces it over the socket). */
async function uploadElsewhere(page: Page, name: string): Promise<void> {
  await page.evaluate((fileName) => {
    const db = (window as unknown as { __dmMock: MockDbHandle }).__dmMock;
    const sha256 = Array.from({ length: 64 }, () => Math.floor(Math.random() * 16).toString(16)).join('');
    db.upload(db.currentUser(), { name: fileName, type: 'application/pdf', size: 48_213, sha256 });
  }, name);
}

/** Someone else rejects the document with this file name. */
async function rejectElsewhere(page: Page, filename: string): Promise<void> {
  await page.evaluate((name) => {
    const db = (window as unknown as { __dmMock: MockDbHandle }).__dmMock;
    const document = db.all().find((candidate) => candidate.file.filename === name);
    if (!document) throw new Error(`no document ${name}`);
    db.reject(db.currentUser(), document.id, { version: document.version, reason: 'illegible' });
  }, filename);
}

function pdf(name: string, text = name): { name: string; mimeType: string; buffer: Buffer } {
  return { name, mimeType: 'application/pdf', buffer: Buffer.from(`%PDF-1.4\n% ${text}\n%%EOF\n`) };
}

/** Drags a file over the page (dragenter), optionally dropping it. */
async function dragFile(page: Page, name: string, { drop }: { drop: boolean }): Promise<void> {
  const dataTransfer = await page.evaluateHandle((fileName) => {
    const transfer = new DataTransfer();
    transfer.items.add(new File([`%PDF-1.4 ${fileName}`], fileName, { type: 'application/pdf' }));
    return transfer;
  }, name);
  await page.dispatchEvent('main', 'dragenter', { dataTransfer });
  await page.dispatchEvent('main', 'dragover', { dataTransfer });
  if (drop) await page.dispatchEvent('main', 'drop', { dataTransfer });
}

/**
 * Signs in on the login screen. The first page of a run waits for the dev server to
 * prepare its modules (this file runs first), hence the long wait for the form.
 */
async function signInFromStart(page: Page): Promise<void> {
  await expect(page.getByRole('heading', { level: 1, name: 'Zaloguj się' })).toBeVisible({ timeout: 90_000 });
  await signIn(page);
}

const statusTab = (page: Page, name: RegExp) => page.getByRole('group', { name: 'Status dokumentów' }).getByRole('button', { name });

test.describe('inbox', () => {
  test.beforeEach(async ({ page }) => {
    await page.emulateMedia({ reducedMotion: 'reduce' });
    await page.goto('/');
    await signInFromStart(page);
  });

  test('filters on the server, keeps the filters in the URL and opens a document', async ({ page }) => {
    await expect(page.getByRole('link', { name: 'invoice-pdf-0002.pdf' })).toBeVisible();
    const { total, needsReview } = await mockCounts(page);
    await expect(page.getByText(`1–${String(total)} z ${String(total)}`)).toBeVisible();

    await statusTab(page, /^Do sprawdzenia/).click();
    await expect(page).toHaveURL(/\?status=needs_review$/);
    await expect(statusTab(page, /^Do sprawdzenia/)).toHaveAttribute('aria-pressed', 'true');
    await expect(page.getByText(`1–${String(needsReview)} z ${String(needsReview)}`)).toBeVisible();

    await page.getByRole('searchbox', { name: 'Szukaj' }).fill('Kosiec');
    await expect(page).toHaveURL(/q=Kosiec/);
    await expect(page.getByText('1–1 z 1')).toBeVisible();

    // A reload keeps the filters (and the mock keeps the session).
    await page.reload();
    await expect(page.getByRole('searchbox', { name: 'Szukaj' })).toHaveValue('Kosiec');
    await expect(page.getByRole('link', { name: 'invoice-pdf-0002.pdf' })).toBeVisible();
    await expect(page.getByRole('link', { name: 'invoice-pdf-0001.pdf' })).toHaveCount(0);

    // Back to the unfiltered list through the history.
    await page.getByRole('button', { name: 'Wyczyść filtry' }).first().click();
    await expect(page).toHaveURL(/\/$/);
    await page.goBack();
    await expect(page).toHaveURL(/status=needs_review/);

    await page.getByRole('link', { name: 'invoice-pdf-0002.pdf' }).click();
    await expect(page).toHaveURL(/\/documents\/0b8c4aff-1755-571b-afbf-a413d22621a7$/);
  });

  test('sorts by the received column', async ({ page }) => {
    const firstLink = page.getByRole('table').getByRole('link').first();
    await expect(firstLink).toHaveText('zapytanie-o-termin-kursu.eml');
    await page.getByRole('button', { name: 'Przyjęto' }).click();
    await expect(page).toHaveURL(/sort=received_at_asc/);
    await expect(page.getByRole('columnheader', { name: 'Przyjęto' })).toHaveAttribute('aria-sort', 'ascending');
    await expect(firstLink).toHaveText('invoice-ksef_xml-0000.xml');
  });

  test('uploads by button: progress, success, duplicate and a refused type', async ({ page }) => {
    await page.getByRole('button', { name: 'Prześlij dokumenty' }).click();
    const dialog = page.getByRole('dialog', { name: 'Prześlij dokumenty' });
    await expect(dialog).toBeVisible();

    await dialog.getByTestId('upload-input').setInputFiles([
      pdf('faktura-FV-2026-11-0412.pdf'),
      pdf('faktura-FV-2026-11-0412 (kopia).pdf', 'faktura-FV-2026-11-0412.pdf'),
      { name: 'notatki.txt', mimeType: 'text/plain', buffer: Buffer.from('plain text') },
    ]);

    const items = dialog.getByRole('list', { name: 'Przesyłane pliki' }).getByRole('listitem');
    await expect(items.nth(0)).toContainText('Przesłano');
    await expect(items.nth(0).getByRole('link', { name: 'Otwórz dokument' })).toBeVisible();
    await expect(items.nth(1)).toContainText('Ten plik jest już w systemie.');
    await expect(items.nth(1).getByRole('link', { name: 'Otwórz istniejący dokument' })).toBeVisible();
    await expect(items.nth(2)).toContainText('Ten typ pliku nie jest obsługiwany.');

    await dialog.getByRole('button', { name: 'Zamknij' }).last().click();
    await expect(dialog).toBeHidden();
    // The new document is in the list, marked as new.
    const row = page.getByRole('row', { name: /faktura-FV-2026-11-0412\.pdf/ });
    await expect(row).toContainText('Nowy');
    const { total } = await mockCounts(page);
    await expect(page.getByText(`1–${String(total)} z ${String(total)}`)).toBeVisible();

    // The duplicate's link leads to the document uploaded first.
    await page.getByRole('button', { name: 'Prześlij dokumenty' }).click();
    await dialog.getByTestId('upload-input').setInputFiles([pdf('jeszcze-raz.pdf', 'faktura-FV-2026-11-0412.pdf')]);
    await dialog.getByRole('link', { name: 'Otwórz istniejący dokument' }).click();
    await expect(page.getByRole('heading', { level: 1 })).toBeVisible();
    await expect(page).toHaveURL(/\/documents\/[0-9a-f-]{36}$/);
  });

  test('uploads by dropping a file anywhere on the inbox', async ({ page }) => {
    await expect(page.getByRole('link', { name: 'invoice-pdf-0002.pdf' })).toBeVisible();
    await dragFile(page, 'skan-umowy-najmu.pdf', { drop: false });
    await expect(page.getByText('Upuść pliki, aby je przesłać')).toBeVisible();
    await dragFile(page, 'skan-umowy-najmu.pdf', { drop: true });
    const dialog = page.getByRole('dialog', { name: 'Prześlij dokumenty' });
    await expect(dialog.getByRole('listitem').filter({ hasText: 'skan-umowy-najmu.pdf' })).toContainText('Przesłano');
    await expect(page.getByText('Upuść pliki, aby je przesłać')).toBeHidden();
  });

  test('live updates: new and changed rows appear in place and are announced', async ({ page }) => {
    await expect(page.getByRole('link', { name: 'invoice-pdf-0002.pdf' })).toBeVisible();
    await page.mouse.move(0, 0);
    const live = page.getByTestId('inbox-live');

    await uploadElsewhere(page, 'wezwanie-do-zaplaty.pdf');
    await expect(page.getByRole('row', { name: /wezwanie-do-zaplaty\.pdf/ })).toContainText('Nowy');
    await expect(live).toHaveText(/1 nowy dokument/);

    await rejectElsewhere(page, 'invoice-pdf-0002.pdf');
    await expect(page.getByRole('row', { name: /invoice-pdf-0002\.pdf/ })).toContainText('Odrzucony');
    await expect(live).toContainText('invoice-pdf-0002.pdf: Odrzucony');
    // Focus stayed where it was (nothing moved it to the list).
    await expect(page.locator('body')).toBeFocused();
  });
});

for (const theme of ['light', 'dark'] satisfies Theme[]) {
  for (const width of [1280, 375]) {
    test(`inbox has no axe violations (${theme}, ${String(width)} px)`, async ({ page }) => {
      await page.setViewportSize({ width, height: width < 800 ? 812 : 900 });
      await openWithTheme(page, '/', theme);
      await signInFromStart(page);
      await expect(page.getByRole('link', { name: 'invoice-pdf-0002.pdf' })).toBeVisible();
      await expectNoAxeViolations(page, `inbox (${theme}, ${String(width)} px)`);

      if (width < 800) {
        await page.getByRole('button', { name: 'Filtry', exact: true }).click();
        await expect(page.getByLabel('Typ dokumentu')).toBeVisible();
      }
      await page.goto('/?q=nie-ma-takiego-dokumentu&to=2026-01-01&from=2026-02-01');
      await expect(page.getByRole('heading', { level: 2, name: 'Brak dokumentów dla tych filtrów' })).toBeVisible();
      await expectNoAxeViolations(page, `inbox, no results (${theme}, ${String(width)} px)`);

      await page.goto('/');
      await page.getByRole('button', { name: 'Prześlij dokumenty' }).click();
      const dialog = page.getByRole('dialog', { name: 'Prześlij dokumenty' });
      await dialog.getByTestId('upload-input').setInputFiles([pdf('axe-check.pdf'), { name: 'x.txt', mimeType: 'text/plain', buffer: Buffer.from('x') }]);
      await expect(dialog.getByText('Przesłano', { exact: true })).toBeVisible();
      await expectNoAxeViolations(page, `inbox, upload dialog (${theme}, ${String(width)} px)`);
    });
  }
}

// ------------------------------------------------------------------------ screenshots

async function shoot(page: Page, name: string, width: number, theme: Theme, fullPage = true): Promise<void> {
  await page.evaluate(() => document.fonts.ready);
  await page.screenshot({
    path: `${outputDir}/screenshots/inbox-${name}-${String(width)}-${theme}.png`,
    fullPage,
    caret: 'hide',
    animations: 'disabled',
  });
}

for (const width of [375, 1280]) {
  for (const theme of ['light', 'dark'] satisfies Theme[]) {
    test(`inbox screenshots ${String(width)} px ${theme}`, async ({ page }) => {
      test.skip(process.env.E2E_SCREENSHOTS !== '1', 'screenshots only on request (E2E_SCREENSHOTS=1)');
      await page.setViewportSize({ width, height: width < 800 ? 812 : 900 });
      await openWithTheme(page, '/', theme);
      await signInFromStart(page);
      await expect(page.getByRole('link', { name: 'invoice-pdf-0002.pdf' })).toBeVisible();
      await page.mouse.move(0, 0);
      await shoot(page, 'list', width, theme);

      // A live update: a new row (marked) and a changed status (highlighted).
      await uploadElsewhere(page, 'wezwanie-do-zaplaty-WZ-2026-118.pdf');
      await rejectElsewhere(page, 'invoice-pdf-0002.pdf');
      await expect(page.getByText('Nowy', { exact: true })).toBeVisible();
      await expect(page.getByTestId('inbox-live')).toContainText('invoice-pdf-0002.pdf');
      await shoot(page, 'live', width, theme, false);

      if (width < 800) {
        await page.getByRole('button', { name: 'Filtry', exact: true }).click();
        await expect(page.getByLabel('Typ dokumentu')).toBeVisible();
        await shoot(page, 'filters-open', width, theme, false);
      }

      await page.goto('/?status=needs_review&q=nie-ma-takiego&from=2026-11-20&to=2026-11-01');
      await expect(page.getByRole('heading', { level: 2, name: 'Brak dokumentów dla tych filtrów' })).toBeVisible();
      await shoot(page, 'empty-filtered', width, theme);

      await page.goto('/');
      await expect(page.getByRole('link', { name: 'invoice-pdf-0002.pdf' })).toBeVisible();
      await dragFile(page, 'skan-umowy-najmu.pdf', { drop: false });
      await expect(page.getByText('Upuść pliki, aby je przesłać')).toBeVisible();
      await shoot(page, 'drop-overlay', width, theme, false);
      await page.reload();
      await expect(page.getByRole('link', { name: 'invoice-pdf-0002.pdf' })).toBeVisible();

      await page.getByRole('button', { name: 'Prześlij dokumenty' }).click();
      const dialog = page.getByRole('dialog', { name: 'Prześlij dokumenty' });
      await shoot(page, 'upload-dialog-empty', width, theme, false);
      // Slow the mock server down so the uploads are caught on their way.
      await page.evaluate(() => {
        (window as unknown as { __dmMock: { options: { latency: number } } }).__dmMock.options.latency = 3000;
      });
      await dialog.getByTestId('upload-input').setInputFiles([
        pdf('faktura-FV-2026-11-0412.pdf'),
        pdf('faktura-FV-2026-11-0412-kopia.pdf', 'faktura-FV-2026-11-0412.pdf'),
        { name: 'notatki ze spotkania.txt', mimeType: 'text/plain', buffer: Buffer.from('plain text') },
        pdf('protokol-odbioru-2026-11.pdf'),
      ]);
      await expect(dialog.getByRole('progressbar')).toBeVisible();
      await shoot(page, 'upload-dialog-progress', width, theme, false);
      await expect(dialog.getByRole('listitem').filter({ hasText: 'protokol-odbioru-2026-11.pdf' })).toContainText('Przesłano', { timeout: 20_000 });
      await shoot(page, 'upload-dialog-done', width, theme, false);
    });
  }
}
