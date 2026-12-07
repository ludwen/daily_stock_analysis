/**
 * Smoke test for the strategy center page.
 *
 * Verifies the page shell, the four strategy cards, and that selecting a
 * strategy reaches either a result list or the documented empty state. The
 * first strategy run may cold-start board history, so every assertion here
 * uses a 90s timeout.
 *
 * Run with: npx playwright test strategy-center.smoke --project=chromium
 */
import { expect, test } from '@playwright/test';

const BASE = process.env.DSA_WEB_URL || 'http://127.0.0.1:8000';
const SLOW = 90_000;

test('strategy center renders strategies and a strategy result', async ({ page }) => {
  const pageErrors: string[] = [];
  page.on('pageerror', (error) => {
    pageErrors.push(error.message);
  });

  await page.goto(`${BASE}/strategy`, { waitUntil: 'domcontentloaded' });

  // Page header identifies the view.
  await expect(page.getByRole('heading', { name: '策略中心' })).toBeVisible({ timeout: SLOW });

  // The catalog must expose all four playbooks.
  await expect(page.getByTestId('strategy-card-hot_board_momentum')).toBeVisible({ timeout: SLOW });
  await expect(page.getByTestId('strategy-card-ignition_dip')).toBeVisible();
  await expect(page.getByTestId('strategy-card-ebb_rebound')).toBeVisible();
  await expect(page.getByTestId('strategy-card-capital_rotation')).toBeVisible();

  // Selecting a strategy triggers a run; it must end in either picks or the
  // friendly empty state, never in a stuck skeleton.
  await page.getByTestId('strategy-card-ignition_dip').click();
  const resultLocator = page
    .locator('[data-testid^="pick-card-"], [data-testid="strategy-empty"]')
    .first();
  await expect(resultLocator).toBeVisible({ timeout: SLOW });

  // No unhandled runtime errors while rendering the page.
  expect(pageErrors).toEqual([]);
});

test('strategy nav entry is present', async ({ page }) => {
  await page.goto(BASE, { waitUntil: 'domcontentloaded' });
  await expect(page.getByRole('link', { name: '策略中心' })).toBeVisible({ timeout: SLOW });
});
