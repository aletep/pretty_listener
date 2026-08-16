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
  { name: 'landing-tall-dark', path: '/ru/', viewport: { width: 1440, height: 1600 }, colorScheme: 'dark' },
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
    colorScheme: item.colorScheme ?? (item.name.includes('mobile') ? 'dark' : 'light'),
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
    await page.waitForSelector('#app-loading', { state: 'detached', timeout: 30_000 });
    await page.waitForTimeout(4_000);
  } else {
    await page.waitForSelector('.hero-copy[data-visible]', { timeout: 5_000 });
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
  if (!item.flutter) {
    const landing = await page.evaluate(() => {
      const parseColor = (value) => {
        const channels = value.match(/[\d.]+/g)?.map(Number) ?? [];
        return {
          red: channels[0] ?? 0,
          green: channels[1] ?? 0,
          blue: channels[2] ?? 0,
          alpha: channels[3] ?? 1,
        };
      };
      const composite = (foreground, background) => {
        const alpha = foreground.alpha + background.alpha * (1 - foreground.alpha);
        if (alpha === 0) return { red: 0, green: 0, blue: 0, alpha: 0 };
        return {
          red: (foreground.red * foreground.alpha + background.red * background.alpha * (1 - foreground.alpha)) / alpha,
          green: (foreground.green * foreground.alpha + background.green * background.alpha * (1 - foreground.alpha)) / alpha,
          blue: (foreground.blue * foreground.alpha + background.blue * background.alpha * (1 - foreground.alpha)) / alpha,
          alpha,
        };
      };
      const backgroundFor = (element) => {
        const layers = [];
        for (let node = element; node; node = node.parentElement) {
          layers.push(parseColor(getComputedStyle(node).backgroundColor));
        }
        return layers.reverse().reduce(
          (background, foreground) => composite(foreground, background),
          { red: 255, green: 255, blue: 255, alpha: 1 },
        );
      };
      const luminance = (color) => {
        const linear = [color.red, color.green, color.blue].map((channel) => {
          const value = channel / 255;
          return value <= 0.04045 ? value / 12.92 : ((value + 0.055) / 1.055) ** 2.4;
        });
        return linear[0] * 0.2126 + linear[1] * 0.7152 + linear[2] * 0.0722;
      };
      const contrast = (foreground, background) => {
        const lighter = Math.max(luminance(foreground), luminance(background));
        const darker = Math.min(luminance(foreground), luminance(background));
        return (lighter + 0.05) / (darker + 0.05);
      };

      const select = document.querySelector('[data-locale-select]');
      const option = select?.querySelector('option');
      const hero = document.querySelector('.hero');
      const product = document.querySelector('.hero-product');
      const heroBox = hero?.getBoundingClientRect();
      const productBox = product?.getBoundingClientRect();
      return {
        selectContrast: select
          ? contrast(parseColor(getComputedStyle(select).color), backgroundFor(select))
          : 0,
        optionContrast: option
          ? contrast(
              parseColor(getComputedStyle(option).color),
              parseColor(getComputedStyle(option).backgroundColor),
            )
          : 0,
        heroBottomGap: heroBox && productBox ? heroBox.bottom - productBox.bottom : Number.POSITIVE_INFINITY,
      };
    });
    if (landing.selectContrast < 4.5) {
      failures.push(`${item.name}: language label contrast ${landing.selectContrast.toFixed(2)}:1`);
    }
    if (landing.optionContrast < 4.5) {
      failures.push(`${item.name}: language option contrast ${landing.optionContrast.toFixed(2)}:1`);
    }
    if (landing.heroBottomGap > 80) {
      failures.push(`${item.name}: hero bottom gap ${Math.round(landing.heroBottomGap)}px`);
    }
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
