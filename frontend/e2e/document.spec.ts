// The document details view in a browser: axe in both themes on its main states, the
// approve-with-corrections and reject flows, the mobile tabs, and (E2E_SCREENSHOTS=1)
// review screenshots at 375 and 1280 px in both themes.
import { expect, test, type Page } from '@playwright/test';

import { expectNoAxeViolations, openWithTheme, signIn, type Theme } from './helpers';

/** Fixture documents (docs/api/fixtures/documents). */
const DOCS = {
  approvedXml: { id: '64e6edc2-5074-5ab3-91c8-9326a11db732', name: 'invoice-ksef-0001.xml' },
  ruleFailedPdf: { id: '0b8c4aff-1755-571b-afbf-a413d22621a7', name: 'invoice-pdf-0002.pdf' },
  failedScan: { id: '7b929e10-06ee-5210-a735-6bea687998e3', name: 'invoice-scan-0002.jpg' },
  correctionXml: { id: 'bfeb2176-de27-5eb3-bef3-dfc9f02c68aa' },
  unknown: { id: 'd8af4877-7fed-5590-bc22-8229935d8a32' },
} as const;

const outputDir = process.env.E2E_OUTPUT_DIR ?? 'test-results';
const themes = ['light', 'dark'] as const satisfies Theme[];

/** Signs in (data resets on every load of the mock panel) and opens a document. */
async function openDocument(page: Page, id: string, theme: Theme = 'light'): Promise<void> {
  await openWithTheme(page, '/', theme);
  await signIn(page);
  await page.goto(`/documents/${id}`);
  await expect(page.getByRole('heading', { level: 2, name: 'Historia przetwarzania' })).toBeVisible();
}

/** Waits until every page preview image has loaded (no skeleton left). */
async function waitForPreview(page: Page): Promise<void> {
  await page.waitForFunction(() =>
    [...document.querySelectorAll<HTMLImageElement>('main img')].every((image) => image.complete && image.naturalWidth > 0),
  );
}

test.describe('document details', () => {
  for (const theme of themes) {
    test(`axe: main states, ${theme}`, async ({ page }) => {
      await page.setViewportSize({ width: 1280, height: 900 });
      await openDocument(page, DOCS.ruleFailedPdf.id, theme);
      await waitForPreview(page);
      await expectNoAxeViolations(page, `needs review PDF (${theme})`);

      await page.goto(`/documents/${DOCS.approvedXml.id}`);
      await expect(page.getByRole('heading', { level: 3, name: /Faktura nr/ })).toBeVisible();
      await page.getByText('Plik XML').click();
      await expect(page.getByLabel('Plik XML', { exact: true })).toBeVisible();
      await expectNoAxeViolations(page, `approved XML (${theme})`);

      await page.goto(`/documents/${DOCS.failedScan.id}`);
      await expect(page.getByText(/Przetwarzanie zatrzymało się/)).toBeVisible();
      await expectNoAxeViolations(page, `failed scan (${theme})`);

      await page.goto(`/documents/${DOCS.correctionXml.id}`);
      await expect(page.getByText(/Danych z tego dokumentu nie odczytano/)).toBeVisible();
      await expectNoAxeViolations(page, `correction typed in by hand (${theme})`);
    });

    test(`axe: mobile tabs and dialogs, ${theme}`, async ({ page }) => {
      await page.setViewportSize({ width: 375, height: 812 });
      await openDocument(page, DOCS.ruleFailedPdf.id, theme);
      await waitForPreview(page);
      await expectNoAxeViolations(page, `mobile, document tab (${theme})`);
      await page.getByRole('tab', { name: /Dane/ }).click();
      await expect(page.getByRole('heading', { name: 'Wynik sprawdzenia' })).toBeVisible();
      await expectNoAxeViolations(page, `mobile, data tab (${theme})`);

      await page.getByRole('button', { name: 'Odrzuć' }).click();
      await expect(page.getByRole('dialog', { name: 'Odrzucić dokument?' })).toBeVisible();
      await expectNoAxeViolations(page, `reject dialog (${theme})`);
    });
  }

  test('corrects the gross total, sees what the rules still find, and approves', async ({ page }) => {
    await page.setViewportSize({ width: 1280, height: 900 });
    await openDocument(page, DOCS.ruleFailedPdf.id);
    await expect(page.getByRole('heading', { level: 1, name: DOCS.ruleFailedPdf.name })).toBeVisible();

    // The rule's sentence sits at the field; "Correct and approve" waits for a change.
    const gross = page.getByLabel('Razem brutto');
    await expect(gross).toHaveValue('3212.25');
    await expect(page.getByRole('button', { name: 'Popraw i zatwierdź' })).toBeDisabled();

    // A wrong correction: the check of the corrected data still finds the problem.
    await gross.fill('3300,00');
    await page.getByRole('button', { name: 'Popraw i zatwierdź' }).click();
    let dialog = page.getByRole('dialog', { name: 'Zatwierdzić z poprawkami?' });
    await expect(dialog.getByText('Razem brutto', { exact: true })).toBeVisible();
    // Only the totals rule fails: the supplier's first account is a note, not a finding.
    await expect(dialog.getByRole('heading', { name: 'Pozostała uwaga (1)' })).toBeVisible();
    await expect(dialog.getByText(/Suma brutto 3300,00.?zł nie równa się/)).toBeVisible();
    await expect(dialog.getByText(/To pierwszy rachunek tego kontrahenta/)).toBeVisible();
    await page.keyboard.press('Escape');

    // The right one passes every check; the person approves.
    await gross.fill('3221,25');
    await expect(page.getByText('Netto + VAT: 3221,25 zł')).toBeVisible();
    await page.getByRole('button', { name: 'Popraw i zatwierdź' }).click();
    dialog = page.getByRole('dialog', { name: 'Zatwierdzić z poprawkami?' });
    await expect(dialog.getByText(/Poprawione dane przechodzą wszystkie kontrole/)).toBeVisible();
    await dialog.getByRole('button', { name: 'Zatwierdź z poprawkami' }).click();

    // The notification (the journal names the action with the same words).
    await expect(page.getByText('Zatwierdzono dokument').first()).toBeVisible();
    await expect(page.getByRole('region', { name: 'Dziennik zmian' }).getByText('Zatwierdzono dokument')).toBeVisible();
    await expect(page.getByText(/Poprawiono 1 pole: Razem brutto/)).toBeVisible();
    await expect(page.getByRole('heading', { name: 'Wynik sprawdzenia zatwierdzonych danych' })).toBeVisible();
    await expect(page.getByRole('region', { name: 'Decyzja' })).toHaveCount(0);
    await expect(page.getByRole('heading', { level: 1 })).toBeFocused();
  });

  test('rejects an unrecognised document with a note', async ({ page }) => {
    await page.setViewportSize({ width: 1280, height: 900 });
    await openDocument(page, DOCS.unknown.id);
    await page.getByRole('button', { name: 'Odrzuć' }).click();
    const dialog = page.getByRole('dialog', { name: 'Odrzucić dokument?' });
    await dialog.getByLabel('Powód').selectOption('other');
    await dialog.getByRole('button', { name: 'Odrzuć dokument' }).click();
    await expect(dialog.getByText('Przy powodzie „Inny powód” wpisz uzasadnienie.')).toBeVisible();
    await dialog.getByLabel('Uzasadnienie').fill('Reklama, nie faktura.');
    await dialog.getByRole('button', { name: 'Odrzuć dokument' }).click();
    await expect(page.getByText('Odrzucony: Inny powód')).toBeVisible();
    await expect(page.getByText('Uzasadnienie: Reklama, nie faktura.')).toBeVisible();
  });
});

// ------------------------------------------------------------------ screenshots

async function shoot(page: Page, name: string, width: number, theme: Theme, fullPage = true): Promise<void> {
  await page.evaluate(async (top) => {
    await document.fonts.ready;
    // Full-page pictures start at the top, so the sticky header and action bar sit at the edges.
    if (top) window.scrollTo(0, 0);
  }, fullPage);
  await page.screenshot({
    path: `${outputDir}/screenshots/document-${name}-${String(width)}-${theme}.png`,
    fullPage,
    caret: 'hide',
    animations: 'disabled',
  });
}

test.describe('document details screenshots', () => {
  test.skip(process.env.E2E_SCREENSHOTS !== '1', 'screenshots only on request (E2E_SCREENSHOTS=1)');

  for (const width of [375, 1280] as const) {
    for (const theme of themes) {
      test(`screenshots ${String(width)} px ${theme}`, async ({ page }) => {
        const mobile = width < 1024;
        await page.setViewportSize({ width, height: mobile ? 812 : 900 });

        // NEEDS_REVIEW PDF: uncertain fields and a failed rule.
        await openDocument(page, DOCS.ruleFailedPdf.id, theme);
        await waitForPreview(page);
        await shoot(page, 'needs-review', width, theme);
        if (mobile) {
          await page.getByRole('tab', { name: /Dane/ }).click();
          await shoot(page, 'needs-review-data', width, theme);
        }

        // The approve-with-corrections dialog: a changed field, and the gross total the rules still flag.
        await page.getByLabel('Termin płatności').fill('2026-10-07');
        await page.getByLabel('Razem netto').fill('2618,90');
        await page.getByRole('button', { name: 'Popraw i zatwierdź' }).click();
        await expect(page.getByRole('dialog', { name: 'Zatwierdzić z poprawkami?' })).toBeVisible();
        await shoot(page, 'approve-dialog', width, theme, false);
        await page.keyboard.press('Escape');

        // APPROVED KSeF XML: the readable data view with the raw XML open.
        await page.goto(`/documents/${DOCS.approvedXml.id}`);
        await expect(page.getByRole('heading', { level: 3, name: /Faktura nr/ })).toBeVisible();
        await page.getByText('Plik XML').click();
        await expect(page.getByLabel('Plik XML', { exact: true })).toBeVisible();
        await shoot(page, 'approved-xml', width, theme);
        if (mobile) {
          await page.getByRole('tab', { name: /Dane/ }).click();
          await shoot(page, 'approved-xml-data', width, theme);
        }

        // FAILED scan with its stage history.
        await page.goto(`/documents/${DOCS.failedScan.id}`);
        await expect(page.getByText(/Przetwarzanie zatrzymało się/)).toBeVisible();
        await waitForPreview(page);
        await shoot(page, 'failed', width, theme);

        // A KSeF correction: nothing read, typed in by hand.
        await page.goto(`/documents/${DOCS.correctionXml.id}`);
        await expect(page.getByText(/Danych z tego pliku KSeF/)).toBeVisible();
        if (!mobile) await expect(page.getByLabel('Plik XML', { exact: true })).toBeVisible();
        await shoot(page, 'correction', width, theme);
      });
    }
  }
});
