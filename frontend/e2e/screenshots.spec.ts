// Screenshots for the visual review (not assertions): sign-in, the empty shell and the UI
// kit at 375 and 1280 px in both themes. Runs only with E2E_SCREENSHOTS=1
// (`scripts/e2e --screenshots`); the files land in <E2E_OUTPUT_DIR>/screenshots.
import { expect, test, type Page } from '@playwright/test';

import { openWithTheme, signIn, type Theme } from './helpers';

const outputDir = process.env.E2E_OUTPUT_DIR ?? 'test-results';
const widths = [375, 1280] as const;
const themes = ['light', 'dark'] as const satisfies Theme[];

test.skip(process.env.E2E_SCREENSHOTS !== '1', 'screenshots only on request (E2E_SCREENSHOTS=1)');

async function shoot(page: Page, name: string, width: number, theme: Theme): Promise<void> {
  // Let fonts settle and the caret stop blinking into the picture.
  await page.evaluate(() => document.fonts.ready);
  await page.screenshot({ path: `${outputDir}/screenshots/${name}-${String(width)}-${theme}.png`, fullPage: true, caret: 'hide', animations: 'disabled' });
}

for (const width of widths) {
  for (const theme of themes) {
    test(`screenshots ${String(width)} px ${theme}`, async ({ page }) => {
      await page.setViewportSize({ width, height: width < 800 ? 812 : 900 });
      await openWithTheme(page, '/', theme);
      await expect(page.getByRole('heading', { level: 1, name: 'Zaloguj się' })).toBeVisible();
      await shoot(page, 'login', width, theme);

      // The form with validation errors.
      await page.getByRole('button', { name: 'Zaloguj się' }).click();
      await expect(page.getByText('Wpisz adres e-mail.')).toBeVisible();
      await shoot(page, 'login-errors', width, theme);

      await signIn(page);
      // Below 1024 px the navigation is in the closed menu: wait for its counts all the same.
      await expect(page.getByText(/\(\d+ do sprawdzenia\)/).first()).toBeAttached();
      await shoot(page, 'shell', width, theme);

      if (width < 1024) {
        await page.getByRole('button', { name: 'Otwórz menu' }).click();
        await expect(page.getByRole('dialog', { name: 'Menu' })).toBeVisible();
        await shoot(page, 'shell-menu', width, theme);
        await page.keyboard.press('Escape');
      } else {
        await page.getByRole('button', { name: /^Konto:/ }).click();
        await expect(page.getByRole('menu')).toBeVisible();
        await shoot(page, 'shell-user-menu', width, theme);
        await page.keyboard.press('Escape');
      }

      await page.goto('/dev/kit');
      await expect(page.getByRole('heading', { level: 1, name: /^Komponenty/ })).toBeVisible();
      await shoot(page, 'kit', width, theme);

      await page.getByRole('button', { name: 'Otwórz okno dialogowe' }).click();
      await expect(page.getByRole('dialog')).toBeVisible();
      await page.screenshot({ path: `${outputDir}/screenshots/kit-dialog-${String(width)}-${theme}.png`, caret: 'hide', animations: 'disabled' });
    });
  }
}
