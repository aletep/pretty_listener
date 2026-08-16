import assert from 'node:assert/strict';
import { mkdir } from 'node:fs/promises';
import path from 'node:path';
import { chromium } from 'playwright-core';

const baseUrl = process.env.BASE_URL;
const email = process.env.E2E_EMAIL;
const password = process.env.E2E_PASSWORD;
const output = process.env.FUNCTIONAL_OUTPUT ?? '/tmp/pretty-listener-production-auth';

assert.ok(baseUrl, 'BASE_URL is required');
assert.ok(email, 'E2E_EMAIL is required');
assert.ok(password, 'E2E_PASSWORD is required');
await mkdir(output, { recursive: true });

const browser = await chromium.launch({
  executablePath: process.env.CHROME_PATH ?? '/usr/bin/google-chrome',
  headless: true,
  args: ['--no-sandbox', '--disable-dev-shm-usage'],
});
const context = await browser.newContext({
  viewport: { width: 1440, height: 900 },
  colorScheme: 'light',
  locale: 'en-US',
});
const page = await context.newPage();
const errors = [];
page.on('pageerror', (error) => errors.push(error.message));
page.on('console', (message) => {
  if (message.type() === 'error') errors.push(message.text());
});

async function activateSemantics() {
  const placeholder = page.locator('flt-semantics-placeholder');
  if (await placeholder.count()) {
    await placeholder.evaluate((element) => {
      element.dispatchEvent(new MouseEvent('click', { bubbles: true }));
    });
  }
  await page.waitForTimeout(350);
}

try {
  await page.goto(`${baseUrl}/app/dialogs`, { waitUntil: 'domcontentloaded', timeout: 30_000 });
  await page.waitForSelector('flutter-view', { timeout: 30_000 });
  await page.waitForSelector('#app-loading', { state: 'detached', timeout: 30_000 });
  await page.waitForTimeout(3_000);
  await activateSemantics();
  await page.getByRole('button', { name: 'Continue with Pretty Listener' }).click();

  await page.waitForURL(/\/protocol\/openid-connect\/auth/, { timeout: 30_000 });
  await page.locator('#username').fill(email);
  await page.locator('#password').fill(password);
  await page.locator('#kc-login').click();

  await page.waitForURL(`${baseUrl}/app/dialogs`, { timeout: 30_000 });
  await page.waitForSelector('flutter-view', { timeout: 30_000 });
  await page.waitForSelector('#app-loading', { state: 'detached', timeout: 30_000 });
  await page.waitForTimeout(4_000);
  await activateSemantics();
  assert.ok(await page.getByText('Dialogs', { exact: true }).count(), 'Dialogs screen did not load');

  const title = `Production QA ${Date.now()}`;
  await page.getByRole('button', { name: 'New dialog' }).click();
  await page.getByLabel('Dialog title').fill(title);
  await page.getByRole('button', { name: 'Create' }).click();
  await page.waitForURL(/\/app\/dialogs\/[^/]+\/transcript$/, { timeout: 30_000 });

  await page.goto(`${baseUrl}/app/dialogs`, { waitUntil: 'domcontentloaded' });
  await page.waitForTimeout(2_500);
  await activateSemantics();
  await page.getByLabel('Search dialogs').fill(title);
  assert.equal(await page.locator(`[aria-label^="${title}"]`).count(), 1);
  await page.screenshot({ path: path.join(output, 'authenticated-dialogs-desktop.png') });

  await page.getByRole('button', { name: 'Menu' }).first().click();
  await page.getByRole('menuitem', { name: 'Delete' }).click();
  await page.getByRole('button', { name: 'Delete' }).click();
  await page.waitForTimeout(750);
  assert.equal(await page.locator(`[aria-label^="${title}"]`).count(), 0);

  const dimensions = await page.evaluate(() => ({
    client: document.documentElement.clientWidth,
    scroll: document.documentElement.scrollWidth,
  }));
  assert.ok(dimensions.scroll <= dimensions.client + 1, 'Horizontal overflow detected');
  assert.deepEqual(errors, [], `Browser errors: ${errors.join('; ')}`);
  console.log('Production OIDC and dialog CRUD smoke passed.');
} finally {
  await context.close();
  await browser.close();
}
