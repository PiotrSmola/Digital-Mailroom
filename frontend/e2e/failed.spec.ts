// The Errors view in a browser on the mock API: the list for an admin and a reviewer,
// retrying until the list is empty, axe in both themes, and (with E2E_SCREENSHOTS=1)
// review screenshots at 375 and 1280 px.
import { expect, test, type Page } from '@playwright/test';

import { expectNoAxeViolations, openWithTheme, REVIEWER_EMAIL, signIn, type Theme } from './helpers';

const outputDir = process.env.E2E_OUTPUT_DIR ?? 'test-results';
const screenshots = process.env.E2E_SCREENSHOTS === '1';

async function shoot(page: Page, name: string, theme: Theme): Promise<void> {
  if (!screenshots) return;
  const width = page.viewportSize()?.width ?? 0;
  await page.evaluate(() => document.fonts.ready);
  await page.screenshot({
    path: `${outputDir}/screenshots/${name}-${String(width)}-${theme}.png`,
    fullPage: true,
    caret: 'hide',
    animations: 'disabled',
  });
}

/** Signs in and opens the Errors view through the navigation (no reload: the mock keeps its data). */
async function openFailed(page: Page, theme: Theme, email?: string): Promise<void> {
  await openWithTheme(page, '/', theme);
  await signIn(page, email);
  const width = page.viewportSize()?.width ?? 1280;
  if (width < 1024) await page.getByRole('button', { name: 'Otwórz menu' }).click();
  await page.getByRole('link', { name: /^Błędy/ }).click();
  await expect(page.getByRole('heading', { level: 1, name: 'Błędy' })).toBeVisible();
}

const SCAN = 'invoice-image-0002-scan.jpg';
const PHOTO = 'invoice-image-0001-phone.jpg';

for (const theme of ['light', 'dark'] satisfies Theme[]) {
  for (const width of [1280, 375]) {
    test(`errors: list, retry until empty, no axe violations (${theme}, ${String(width)} px)`, async ({ page }) => {
      await page.setViewportSize({ width, height: width < 800 ? 812 : 900 });
      await openFailed(page, theme);

      await expect(page.getByRole('heading', { level: 2, name: '2 dokumenty z błędem' })).toBeVisible();
      await expect(page.getByRole('link', { name: SCAN })).toBeVisible();
      await expect(page.getByText('Usługa odczytu automatycznego nie odpowiada').filter({ visible: true }).first()).toBeVisible();
      // Admins see the technical message of the failing run.
      await expect(page.getByText(/model server .* did not answer/).filter({ visible: true }).first()).toBeVisible();
      await expect(page).toHaveTitle('Błędy · Digital Mailroom');
      await expectNoAxeViolations(page, `errors (${theme}, ${String(width)} px)`);
      await shoot(page, 'failed', theme);

      await page.getByRole('button', { name: `Ponów: ${SCAN}` }).click();
      await expect(page.getByText('Ponowiono przetwarzanie').first()).toBeVisible();
      await expect(page.getByRole('link', { name: SCAN })).toHaveCount(0);
      await expect(page.getByRole('heading', { level: 2, name: '1 dokument z błędem' })).toBeVisible();
      // Focus stays in the list after the row with the focused button went away.
      await expect(page.getByRole('heading', { level: 2, name: '1 dokument z błędem' })).toBeFocused();

      await page.getByRole('button', { name: `Ponów: ${PHOTO}` }).click();
      await expect(page.getByRole('heading', { level: 2, name: 'Nic nie czeka na ponowienie' })).toBeVisible();
      await expectNoAxeViolations(page, `errors empty (${theme}, ${String(width)} px)`);
      await shoot(page, 'failed-empty', theme);
    });
  }
}

test('errors: a reviewer sees their department only and no technical message', async ({ page }) => {
  await openFailed(page, 'light', REVIEWER_EMAIL);

  await expect(page.getByRole('heading', { level: 2, name: '1 dokument z błędem' })).toBeVisible();
  await expect(page.getByRole('link', { name: SCAN })).toBeVisible();
  await expect(page.getByRole('link', { name: PHOTO })).toHaveCount(0);
  await expect(page.getByText('Komunikat techniczny')).toHaveCount(0);
});

test('errors: the file name opens the document', async ({ page }) => {
  await openFailed(page, 'light');
  await page.getByRole('link', { name: SCAN }).click();
  await expect(page).toHaveURL(/\/documents\/[0-9a-f-]+$/);
});

test('errors: a document that fails elsewhere appears without a reload', async ({ page }) => {
  await openFailed(page, 'light');
  await expect(page.getByRole('heading', { level: 2, name: '2 dokumenty z błędem' })).toBeVisible();

  // Someone else retries one of them (the mock's in-page server): it leaves the list.
  await page.evaluate(() => {
    const db = (window as unknown as {
      __dmMock: {
        all(): { id: string; status: string; version: number }[];
        currentUser(): unknown;
        retry(user: unknown, id: string, request: object): unknown;
      };
    }).__dmMock;
    const failed = db.all().find((document) => document.status === 'FAILED');
    if (!failed) throw new Error('no failed document');
    db.retry(db.currentUser(), failed.id, { version: failed.version });
  });

  await expect(page.getByRole('heading', { level: 2, name: '1 dokument z błędem' })).toBeVisible();
  await expect(page.getByRole('status').filter({ hasText: 'Lista się zmieniła: 1 dokument z błędem.' })).toBeAttached();
});
