// The UI kit catalogue (/dev/kit, development only) in both themes: every component in
// its states passes axe, so views built from them start accessible.
import { expect, test } from '@playwright/test';

import { expectNoAxeViolations, openWithTheme, signIn, type Theme } from './helpers';

for (const theme of ['light', 'dark'] satisfies Theme[]) {
  test(`UI kit has no axe violations (${theme})`, async ({ page }) => {
    await openWithTheme(page, '/', theme);
    await signIn(page);
    await page.goto('/dev/kit');
    await expect(page.getByRole('heading', { level: 1, name: /^Komponenty/ })).toBeVisible();

    await expectNoAxeViolations(page, `UI kit (${theme})`);

    await page.getByRole('button', { name: 'Otwórz okno dialogowe' }).click();
    await expect(page.getByRole('dialog', { name: 'Odrzucić dokument?' })).toBeVisible();
    await expectNoAxeViolations(page, `UI kit dialog (${theme})`);
  });
}
