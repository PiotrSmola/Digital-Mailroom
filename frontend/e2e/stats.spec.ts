// The Statistics view in a browser on the mock API: the figures of the fixture period, the
// range picker (presets, a custom range with validation, the empty period), the chart's
// keyboard readout and the daily table, axe in both themes, and (with E2E_SCREENSHOTS=1)
// review screenshots at 375 and 1280 px.
import { expect, test, type Page } from '@playwright/test';

import { expectNoAxeViolations, openWithTheme, signIn, type Theme } from './helpers';

const outputDir = process.env.E2E_OUTPUT_DIR ?? 'test-results';
const screenshots = process.env.E2E_SCREENSHOTS === '1';

// The fixture period (docs/api/fixtures/stats.json) ends on 2026-11-23: pin "today" there,
// so the default "last 30 days" is exactly that period whatever the real date.
const TODAY = new Date('2026-11-23T12:00:00+01:00');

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

async function openStats(page: Page, theme: Theme): Promise<void> {
  await page.clock.setFixedTime(TODAY);
  await openWithTheme(page, '/', theme);
  await signIn(page);
  const width = page.viewportSize()?.width ?? 1280;
  if (width < 1024) await page.getByRole('button', { name: 'Otwórz menu' }).click();
  await page.getByRole('link', { name: 'Statystyki' }).click();
  await expect(page.getByRole('heading', { level: 1, name: 'Statystyki' })).toBeVisible();
}

/** The value of a stat tile (`<dt>` label, `<dd>` value and detail). */
function tile(page: Page, label: string) {
  return page.locator('dl > div').filter({ has: page.locator('dt', { hasText: label }) }).locator('dd');
}

for (const theme of ['light', 'dark'] satisfies Theme[]) {
  for (const width of [1280, 375]) {
    test(`statistics: figures, range picker, table, no axe violations (${theme}, ${String(width)} px)`, async ({ page }) => {
      await page.setViewportSize({ width, height: width < 800 ? 812 : 900 });
      await openStats(page, theme);

      await expect(page.getByText('25 paź 2026 – 23 lis 2026 · 30 dni')).toBeVisible();
      await expect(tile(page, 'Przyjęte dokumenty')).toContainText('348');
      await expect(tile(page, 'Zatwierdzone automatycznie')).toContainText('62,5%');
      await expect(tile(page, 'Zatwierdzone automatycznie')).toContainText('213 z 341 przetworzonych');
      await expect(tile(page, 'Weryfikacja ręczna')).toContainText('37,5%');
      await expect(tile(page, 'Odsetek błędów')).toContainText('0,9%');
      await expect(tile(page, 'Średni czas do decyzji')).toContainText(/2\sgodz\.\s41\smin/);
      await expect(page.getByRole('row', { name: /^Odczyt danych 9,4 \S+ 343$/ })).toBeVisible();
      await expectNoAxeViolations(page, `statistics (${theme}, ${String(width)} px)`);
      await shoot(page, 'stats', theme);

      // The chart's keyboard readout: Home picks the first day of the period.
      const chart = page.getByRole('slider', { name: /Wykres przepustowości dziennej/ });
      await chart.focus();
      await page.keyboard.press('Home');
      await expect(chart).toHaveAttribute('aria-valuetext', /25 paź 2026: przyjęte 3, zatwierdzone 1, odrzucone 0, z błędem 0\./);

      // The same numbers as a table.
      await page.getByRole('button', { name: 'Pokaż dane dzienne w tabeli' }).click();
      const table = page.getByRole('table', { name: /Przepustowość dzienna/ });
      await expect(table.getByRole('row')).toHaveCount(32);
      await expect(table.getByRole('row', { name: /Razem 348/ })).toBeVisible();
      await expectNoAxeViolations(page, `statistics with the table (${theme}, ${String(width)} px)`);
      await page.getByRole('button', { name: 'Ukryj tabelę' }).click();

      // A preset goes into the URL.
      await page.getByText('7 dni', { exact: true }).click();
      await expect(page).toHaveURL(/\/stats\?range=7$/);
      await expect(page.getByText('17 lis 2026 – 23 lis 2026 · 7 dni')).toBeVisible();
      await expect(tile(page, 'Przyjęte dokumenty')).toContainText('84');

      // A custom range: validated before asking the server.
      await page.getByText('Własny', { exact: true }).click();
      await page.getByLabel('Od', { exact: true }).fill('2026-11-20');
      await page.getByLabel('Do', { exact: true }).fill('2026-11-10');
      await page.getByRole('button', { name: 'Pokaż', exact: true }).click();
      await expect(page.getByText('Pierwszy dzień nie może być późniejszy niż ostatni.')).toBeVisible();
      await expectNoAxeViolations(page, `statistics custom range error (${theme}, ${String(width)} px)`);
      await shoot(page, 'stats-custom-error', theme);

      // A period without documents: the empty state offers the last 90 days.
      await page.getByLabel('Od', { exact: true }).fill('2025-01-01');
      await page.getByLabel('Do', { exact: true }).fill('2025-01-31');
      await page.getByRole('button', { name: 'Pokaż', exact: true }).click();
      await expect(page).toHaveURL(/\/stats\?from=2025-01-01&to=2025-01-31$/);
      await expect(page.getByRole('heading', { level: 2, name: 'W tym okresie nie przyjęto dokumentów' })).toBeVisible();
      await expectNoAxeViolations(page, `statistics empty (${theme}, ${String(width)} px)`);
      await shoot(page, 'stats-empty', theme);

      await page.getByRole('button', { name: 'Pokaż ostatnie 90 dni' }).click();
      await expect(page).toHaveURL(/\/stats\?range=90$/);
      await expect(tile(page, 'Przyjęte dokumenty')).toContainText('348');
    });
  }
}

test('statistics: an invalid period in the URL falls back to the last 30 days', async ({ page }) => {
  await openStats(page, 'light');
  await page.goto('/stats?from=2026-11-20&to=2026-11-01');
  await expect(page.getByRole('heading', { level: 1, name: 'Statystyki' })).toBeVisible();
  await expect(page.getByText('25 paź 2026 – 23 lis 2026 · 30 dni')).toBeVisible();
});
