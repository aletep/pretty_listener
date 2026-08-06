import { mkdir } from 'node:fs/promises';
import { chromium } from 'playwright-core';

const baseUrl = process.env.BASE_URL ?? 'http://localhost:4173';
const output = process.env.VISUAL_OUTPUT ?? '/tmp/pretty-listener-visual';
await mkdir(output, { recursive: true });

const browser = await chromium.launch({
  executablePath: process.env.CHROME_PATH ?? '/usr/bin/google-chrome',
  headless: true,
  args: ['--no-sandbox', '--disable-dev-shm-usage'],
});

const allCases = [
  { name: 'landing-desktop', path: '/en/', viewport: { width: 1440, height: 900 } },
  { name: 'landing-mobile', path: '/ru/', viewport: { width: 390, height: 844 } },
  { name: 'login-desktop', path: '/app/login', viewport: { width: 1440, height: 900 }, flutter: true },
  { name: 'login-mobile', path: '/app/login', viewport: { width: 390, height: 844 }, flutter: true },
  { name: 'app-desktop', path: '/app/dialogs', viewport: { width: 1440, height: 900 }, flutter: true, signedIn: true },
  { name: 'app-mobile', path: '/app/dialogs', viewport: { width: 390, height: 844 }, flutter: true, signedIn: true },
  { name: 'detail-desktop', path: '/app/dialogs', viewport: { width: 1440, height: 900 }, flutter: true, signedIn: true, click: { x: 620, y: 220 } },
  { name: 'record-mobile', path: '/app/record', viewport: { width: 390, height: 844 }, flutter: true, signedIn: true },
  { name: 'settings-mobile', path: '/app/settings', viewport: { width: 390, height: 844 }, flutter: true, signedIn: true },
];
const cases = process.env.VISUAL_CASE
  ? allCases.filter((item) => item.name === process.env.VISUAL_CASE)
  : allCases;

const failures = [];
for (const item of cases) {
  const context = await browser.newContext({
    viewport: item.viewport,
    colorScheme: item.name.includes('mobile') ? 'dark' : 'light',
    deviceScaleFactor: 1,
  });
  if (item.signedIn) {
    await context.addInitScript(() => {
      localStorage.setItem('flutter.pl_demo_signed_in', 'true');
      localStorage.setItem('flutter.pl_locale', JSON.stringify('en'));
    });
  }
  const page = await context.newPage();
  page.on('pageerror', (error) => failures.push(`${item.name}: ${error.message}`));
  page.on('console', (message) => {
    if (message.type() === 'error') failures.push(`${item.name}: ${message.text()}`);
  });
  const response = await page.goto(`${baseUrl}${item.path}`, {
    waitUntil: 'domcontentloaded',
    timeout: 30_000,
  });
  if (!response?.ok()) failures.push(`${item.name}: HTTP ${response?.status() ?? 'no response'}`);
  if (item.flutter) {
    await page.waitForSelector('flutter-view', { timeout: 30_000 });
    await page.waitForTimeout(4_000);
  } else {
    await page.waitForTimeout(500);
    await page.screenshot({ path: `${output}/${item.name}-viewport.png` });
    await page.evaluate(async () => {
      for (let top = 0; top < document.documentElement.scrollHeight; top += innerHeight * 0.72) {
        scrollTo({ top, behavior: 'instant' });
        await new Promise((resolve) => setTimeout(resolve, 80));
      }
      scrollTo({ top: 0, behavior: 'instant' });
      await new Promise((resolve) => setTimeout(resolve, 150));
    });
  }
  if (item.click) {
    await page.mouse.click(item.click.x, item.click.y);
    await page.waitForTimeout(1_200);
  }
  const layout = await page.evaluate(() => ({
    width: document.documentElement.clientWidth,
    scrollWidth: document.documentElement.scrollWidth,
    height: document.documentElement.clientHeight,
    scrollHeight: document.documentElement.scrollHeight,
  }));
  if (layout.scrollWidth > layout.width + 1) {
    failures.push(`${item.name}: horizontal overflow ${layout.scrollWidth - layout.width}px`);
  }
  await page.screenshot({ path: `${output}/${item.name}.png`, fullPage: !item.flutter });
  console.log(`${item.name}: ${layout.width}x${layout.height}, scroll ${layout.scrollWidth}x${layout.scrollHeight}`);
  await context.close();
}

await browser.close();
if (failures.length > 0) {
  console.error(failures.join('\n'));
  process.exitCode = 1;
} else {
  console.log(`Visual smoke passed. Screenshots: ${output}`);
}
