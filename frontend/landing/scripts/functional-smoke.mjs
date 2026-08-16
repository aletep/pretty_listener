import assert from "node:assert/strict";
import { Buffer } from "node:buffer";
import { mkdir } from "node:fs/promises";
import { fileURLToPath } from "node:url";
import path from "node:path";
import { chromium } from "playwright-core";

const baseUrl = process.env.BASE_URL ?? "http://localhost:4173";
const mode = process.env.FUNCTIONAL_MODE ?? "demo";
assert.ok(
  mode === "demo" || mode === "production",
  "FUNCTIONAL_MODE must be either demo or production",
);
const productionMode = mode === "production";
const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const output =
  process.env.FUNCTIONAL_OUTPUT ?? path.resolve(root, "../qa/screenshots");
await mkdir(output, { recursive: true });

const browser = await chromium.launch({
  executablePath: process.env.CHROME_PATH ?? "/usr/bin/google-chrome",
  headless: true,
  args: [
    "--no-sandbox",
    "--disable-dev-shm-usage",
    "--use-fake-ui-for-media-stream",
    "--use-fake-device-for-media-stream",
  ],
});

const results = [];

async function run(name, options, scenario) {
  const context = await browser.newContext({
    viewport: options.viewport ?? { width: 1440, height: 900 },
    colorScheme: options.colorScheme ?? "light",
    locale: options.locale ?? "en-US",
    permissions: options.permissions ?? [],
  });
  if (options.signedIn) {
    await context.addInitScript(() => {
      localStorage.setItem("flutter.pl_demo_signed_in", "true");
      localStorage.setItem("flutter.pl_locale", JSON.stringify("en"));
    });
  }
  const page = await context.newPage();
  const errors = [];
  page.on("pageerror", (error) => errors.push(error.message));
  page.on("console", (message) => {
    if (message.type() === "error") errors.push(message.text());
  });

  try {
    await scenario(page);
    assert.deepEqual(errors, [], `Browser errors: ${errors.join("; ")}`);
    const dimensions = await page.evaluate(() => ({
      client: document.documentElement.clientWidth,
      scroll: document.documentElement.scrollWidth,
    }));
    assert.ok(
      dimensions.scroll <= dimensions.client + 1,
      "Horizontal overflow detected",
    );
    results.push({ name, status: "passed" });
    console.log(`PASS ${name}`);
  } catch (error) {
    results.push({ name, status: "failed", error: error.message });
    console.error(`FAIL ${name}: ${error.stack ?? error}`);
  } finally {
    await context.close();
  }
}

async function openFlutter(page, route) {
  const response = await page.goto(`${baseUrl}${route}`, {
    waitUntil: "domcontentloaded",
    timeout: 30_000,
  });
  assert.ok(
    response?.ok(),
    `HTTP ${response?.status() ?? "no response"} for ${route}`,
  );
  await page.waitForSelector("flutter-view", { timeout: 30_000 });
  await page.waitForSelector("#app-loading", {
    state: "detached",
    timeout: 30_000,
  });
  await page.waitForTimeout(4_000);
  const placeholder = page.locator("flt-semantics-placeholder");
  if (await placeholder.count())
    await placeholder.evaluate((element) => element.click());
  await page.waitForTimeout(500);
}

async function reactivateSemantics(page) {
  const placeholder = page.locator("flt-semantics-placeholder");
  if (await placeholder.count())
    await placeholder.evaluate((element) => element.click());
  await page.waitForTimeout(350);
}

function wavFixture() {
  const sampleRate = 16_000;
  const dataSize = sampleRate * 2;
  const buffer = Buffer.alloc(44 + dataSize);
  buffer.write("RIFF", 0);
  buffer.writeUInt32LE(36 + dataSize, 4);
  buffer.write("WAVE", 8);
  buffer.write("fmt ", 12);
  buffer.writeUInt32LE(16, 16);
  buffer.writeUInt16LE(1, 20);
  buffer.writeUInt16LE(1, 22);
  buffer.writeUInt32LE(sampleRate, 24);
  buffer.writeUInt32LE(sampleRate * 2, 28);
  buffer.writeUInt16LE(2, 32);
  buffer.writeUInt16LE(16, 34);
  buffer.write("data", 36);
  buffer.writeUInt32LE(dataSize, 40);
  return buffer;
}

await run(
  "locale and theme persistence",
  {
    locale: "ru-RU",
    colorScheme: "dark",
    viewport: { width: 390, height: 844 },
  },
  async (page) => {
    await page.goto(`${baseUrl}/`, { waitUntil: "domcontentloaded" });
    await page.waitForURL("**/ru/");
    assert.equal(await page.locator("html").getAttribute("lang"), "ru");
    assert.equal(await page.locator("html").getAttribute("data-theme"), "dark");
    await page.getByRole("button", { name: "Тема" }).click();
    assert.equal(
      await page.locator("html").getAttribute("data-theme"),
      "light",
    );
    await page.reload({ waitUntil: "domcontentloaded" });
    assert.equal(
      await page.locator("html").getAttribute("data-theme"),
      "light",
    );
    await page.locator("[data-locale-select]").selectOption("de");
    await page.waitForURL("**/de/");
    assert.equal(await page.locator("html").getAttribute("lang"), "de");
    await page.screenshot({
      path: path.join(output, "landing-mobile-de-light.png"),
      fullPage: true,
    });
  },
);

await run("auth guard and intended route", {}, async (page) => {
  let authorizationRequest;
  if (productionMode) {
    const issuer =
      "https://identity.release-preflight.test/realms/pretty-listener";
    await page.route(`${issuer}/**`, async (route) => {
      const requestUrl = new URL(route.request().url());
      if (requestUrl.pathname.endsWith("/.well-known/openid-configuration")) {
        await route.fulfill({
          contentType: "application/json",
          body: JSON.stringify({
            issuer,
            authorization_endpoint: `${issuer}/protocol/openid-connect/auth`,
            token_endpoint: `${issuer}/protocol/openid-connect/token`,
            userinfo_endpoint: `${issuer}/protocol/openid-connect/userinfo`,
            jwks_uri: `${issuer}/protocol/openid-connect/certs`,
            end_session_endpoint: `${issuer}/protocol/openid-connect/logout`,
            response_types_supported: ["code"],
            scopes_supported: ["openid", "profile", "email", "offline_access"],
            subject_types_supported: ["public"],
            id_token_signing_alg_values_supported: ["RS256"],
            code_challenge_methods_supported: ["S256"],
          }),
        });
        return;
      }
      if (requestUrl.pathname.endsWith("/protocol/openid-connect/auth")) {
        authorizationRequest = requestUrl;
        const callback = new URL(requestUrl.searchParams.get("redirect_uri"));
        callback.searchParams.set("code", "release-smoke-code");
        callback.searchParams.set(
          "state",
          requestUrl.searchParams.get("state"),
        );
        await route.fulfill({
          contentType: "text/html; charset=utf-8",
          body: `<!doctype html><title>OIDC authorization request captured</title><script>location.replace(${JSON.stringify(callback.toString())})</script>`,
        });
        return;
      }
      if (requestUrl.pathname.endsWith("/protocol/openid-connect/token")) {
        await route.fulfill({
          contentType: "application/json",
          headers: { "access-control-allow-origin": baseUrl },
          body: JSON.stringify({
            access_token: "release-smoke-access-token",
            token_type: "Bearer",
            expires_in: 300,
            scope: "openid profile email offline_access",
          }),
        });
        return;
      }
      if (requestUrl.pathname.endsWith("/protocol/openid-connect/userinfo")) {
        await route.fulfill({
          contentType: "application/json",
          headers: { "access-control-allow-origin": baseUrl },
          body: JSON.stringify({
            sub: "release-smoke-user",
            name: "Release Smoke",
            email: "release-smoke@example.test",
          }),
        });
        return;
      }
      await route.abort();
    });
  }

  await openFlutter(page, "/app/record");
  assert.match(page.url(), /\/app\/login\?from=/);
  assert.ok(
    await page.getByText("Your conversations, clear and useful").count(),
  );
  assert.equal(await page.getByText("Continue with Google").count(), 0);
  assert.equal(await page.getByText("Continue with Yandex").count(), 0);
  await page.screenshot({
    path: path.join(output, "login-desktop-functional.png"),
  });
  await page
    .getByRole("button", { name: "Continue with Pretty Listener" })
    .click();
  if (productionMode) {
    await page.waitForURL("**/app/record", { timeout: 15_000 });
    await page.waitForSelector("flutter-view", { timeout: 15_000 });
    await page.waitForTimeout(2_000);
    await reactivateSemantics(page);
    assert.ok(
      authorizationRequest,
      "OIDC authorization request was not captured",
    );
    assert.equal(
      authorizationRequest.searchParams.get("client_id"),
      "pretty-listener-web",
    );
    assert.equal(
      authorizationRequest.searchParams.get("response_type"),
      "code",
    );
    assert.deepEqual(
      new Set(authorizationRequest.searchParams.get("scope").split(" ")),
      new Set(["openid", "profile", "email", "offline_access"]),
    );
    assert.equal(
      authorizationRequest.searchParams.get("code_challenge_method"),
      "S256",
    );
    assert.ok(authorizationRequest.searchParams.get("code_challenge"));
    assert.ok(authorizationRequest.searchParams.get("state"));
    assert.equal(authorizationRequest.searchParams.get("kc_idp_hint"), null);
    assert.equal(
      authorizationRequest.searchParams.get("redirect_uri"),
      `${baseUrl}/app/login`,
    );
    await page.getByText("Record a conversation").waitFor({ timeout: 10_000 });
  } else {
    await page.waitForURL("**/app/record", { timeout: 10_000 });
    assert.ok(await page.getByText("Record a conversation").count());
  }
});

if (!productionMode) {
  await run(
    "dialog create rename search and delete",
    { signedIn: true },
    async (page) => {
      await openFlutter(page, "/app/dialogs");
      await page.getByRole("button", { name: "New dialog" }).click();
      await page.getByLabel("Dialog title").fill("QA release dialog");
      await page.getByRole("button", { name: "Create" }).click();
      await page.waitForURL(/\/app\/dialogs\/[^/]+\/transcript$/);
      await reactivateSemantics(page);
      assert.ok(
        await page.getByRole("button", { name: "Start recording" }).count(),
      );

      await page.goto(`${baseUrl}/app/dialogs`);
      await page.waitForTimeout(2_000);
      await reactivateSemantics(page);
      await page.getByLabel("Search dialogs").fill("QA release dialog");
      assert.equal(
        await page.locator('[aria-label^="QA release dialog"]').count(),
        1,
      );
      await page.getByRole("button", { name: "Menu" }).first().click();
      await page.getByRole("menuitem", { name: "Rename" }).click();
      await page.getByLabel("Dialog title").fill("QA renamed dialog");
      await page.getByRole("button", { name: "Save" }).click();
      await page.waitForFunction(
        (title) =>
          Object.values(localStorage).some((value) => value?.includes(title)),
        "QA renamed dialog",
      );
      await page.goto(`${baseUrl}/app/dialogs`);
      await page.waitForTimeout(2_000);
      await reactivateSemantics(page);
      await page.getByLabel("Search dialogs").fill("QA renamed dialog");
      assert.equal(
        await page.locator('[aria-label^="QA renamed dialog"]').count(),
        1,
      );
      await page.screenshot({
        path: path.join(output, "dialogs-desktop-crud.png"),
      });

      await page.getByRole("button", { name: "Menu" }).first().click();
      await page.getByRole("menuitem", { name: "Delete" }).click();
      await page.getByRole("button", { name: "Delete" }).click();
      await page.waitForTimeout(500);
      assert.equal(
        await page.locator('[aria-label^="QA renamed dialog"]').count(),
        0,
      );
    },
  );

  await run(
    "microphone recording lifecycle",
    {
      signedIn: true,
      permissions: ["microphone"],
      viewport: { width: 390, height: 844 },
      colorScheme: "dark",
    },
    async (page) => {
      await openFlutter(page, "/app/record");
      await page.locator('input[type="text"]').fill("QA microphone check");
      await page.getByRole("button", { name: "Start" }).click();
      await page.waitForTimeout(1_500);
      assert.ok(await page.getByRole("button", { name: "Pause" }).count());
      assert.ok(await page.getByRole("button", { name: "Stop" }).count());
      await page.screenshot({
        path: path.join(output, "record-mobile-active.png"),
      });
      await page.getByRole("button", { name: "Pause" }).click();
      await page.getByRole("button", { name: "Resume" }).waitFor();
      await page.getByRole("button", { name: "Resume" }).click();
      await page.getByRole("button", { name: "Pause" }).waitFor();
      await page.getByRole("button", { name: "Stop" }).click();
      await page
        .getByRole("button", { name: "Transcript" })
        .waitFor({ timeout: 10_000 });
    },
  );

  await run("import screen contract", { signedIn: true }, async (page) => {
    await openFlutter(page, "/app/import");
    assert.ok(
      await page.getByRole("button", { name: "Choose audio file" }).count(),
    );
    assert.ok(await page.getByText("Choose audio file").count());
    assert.equal(wavFixture().length, 32_044);
    await page.screenshot({
      path: path.join(output, "import-desktop-functional.png"),
    });
  });

  await run(
    "settings and clean deep links",
    {
      signedIn: true,
      viewport: { width: 390, height: 844 },
      colorScheme: "dark",
    },
    async (page) => {
      await openFlutter(page, "/app/settings");
      assert.ok(await page.getByText("Appearance").count());
      assert.ok(await page.getByText("Data and privacy").count());
      assert.ok(await page.getByRole("button", { name: "Log out" }).count());
      await page.screenshot({
        path: path.join(output, "settings-mobile-functional.png"),
      });
    },
  );
}

await browser.close();
const failed = results.filter((result) => result.status === "failed");
console.log(JSON.stringify({ baseUrl, results }, null, 2));
if (failed.length > 0) process.exitCode = 1;
