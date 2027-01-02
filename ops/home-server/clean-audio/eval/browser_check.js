// Drives the marking page the way a person would. Usage: node browser_check.js URL SCREENSHOT_FOLDER
"use strict";
const { chromium } = require("playwright");
const assert = require("assert");

(async () => {
  const [url, shots] = process.argv.slice(2);
  const browser = await chromium.launch();
  const context = await browser.newContext({ viewport: { width: 1280, height: 800 } });
  const page = await context.newPage();
  const trouble = [];
  page.on("pageerror", (e) => trouble.push(String(e)));
  page.on("console", (m) => { if (m.type() === "error") { trouble.push(m.text()); } });
  page.on("dialog", (d) => { trouble.push("a dialog opened: " + d.message()); d.dismiss(); });
  const settle = () => page.waitForTimeout(450);  // longer than the double-tap guard
  const heading = () => page.locator("h1").innerText();

  await page.goto(url);
  assert.strictEqual(new URL(page.url()).pathname, "/");
  await page.screenshot({ path: shots + "/home-desktop.png", fullPage: true });
  console.log("ok the link opens the page and the token leaves the address");

  await page.locator("a.link").first().click();
  await page.screenshot({ path: shots + "/title-desktop.png", fullPage: true });
  await page.keyboard.press("Enter");
  await page.waitForURL(/\/word/);
  const one = page.url();
  await page.screenshot({ path: shots + "/word-desktop.png", fullPage: true });
  await settle();
  await Promise.all([page.waitForURL((u) => String(u) !== one), page.keyboard.press("r")]);
  const two = page.url();
  console.log("ok R answers and moves on");

  await page.keyboard.press("k");  // straight after: a bounce, not an answer
  await page.waitForTimeout(200);
  assert.strictEqual(page.url(), two);
  console.log("ok an instant second press is ignored");

  await settle();
  await page.keyboard.press("c");
  assert.ok(await page.locator("input[name=ambiguous]").isChecked());
  await Promise.all([page.waitForURL((u) => String(u) !== two), page.keyboard.press("k")]);
  await settle();
  await Promise.all([page.waitForURL(two), page.keyboard.press("u")]);
  assert.ok(!(await page.locator("input[name=ambiguous]").isChecked()));
  console.log("ok undo goes back to the word and clears it");

  await page.keyboard.press("ArrowLeft");
  await page.waitForURL(one);
  assert.strictEqual(await page.locator("button.chosen").count(), 1);
  console.log("ok the arrow keys move and an earlier answer shows");

  for (const [name, width, height, scheme] of [["phone", 360, 740, "light"], ["phone-dark", 390, 844, "dark"]]) {
    const other = await browser.newContext({ viewport: { width, height }, hasTouch: true, isMobile: true,
      colorScheme: scheme, storageState: await context.storageState() });
    const small = await other.newPage();
    for (const [part, at] of [["word", two], ["title", two.replace("/word", "/title")], ["home", "/"]]) {
      await small.goto(new URL(at, url).href);
      const wide = await small.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
      assert.ok(wide <= 0, `${name} ${part} scrolls sideways by ${wide}`);
      await small.screenshot({ path: `${shots}/${part}-${name}.png`, fullPage: true });
      for (const box of await Promise.all((await small.locator("button").all()).map((b) => b.boundingBox()))) {
        assert.ok(box.height >= 44, `${name} ${part}: a button is only ${box.height} high`);
      }
    }
    await other.close();
  }
  console.log("ok fits a phone, with buttons big enough to tap");

  await page.goto(new URL("/", url).href);
  assert.strictEqual(await heading(), "Marking");
  assert.deepStrictEqual(trouble, []);
  console.log("ok no script errors, dialogs or blocked content");
  await browser.close();
})().catch((e) => { console.error(e); process.exit(1); });
