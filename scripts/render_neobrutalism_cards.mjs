import { mkdir } from "node:fs/promises";
import { createRequire } from "node:module";
import path from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";

const require = createRequire(import.meta.url);
const { chromium } = require("playwright");

const scriptDir = path.dirname(fileURLToPath(import.meta.url));
const root = path.resolve(scriptDir, "..");
const cardDir = path.join(root, "output", "cardnews", "neobrutalism-polar-test");
const htmlUrl = pathToFileURL(path.join(cardDir, "index.html")).href;
const outputDir = path.join(cardDir, "rendered");

await mkdir(outputDir, { recursive: true });

const browser = await chromium.launch({
  headless: true,
  executablePath: "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
});
const page = await browser.newPage({
  viewport: { width: 1080, height: 1350 },
  deviceScaleFactor: 1,
});

for (const slide of ["1", "2", "3"]) {
  await page.goto(`${htmlUrl}?slide=${slide}`, { waitUntil: "networkidle" });
  await page.screenshot({
    path: path.join(outputDir, `0${slide}-neobrutalism-news-card.png`),
    type: "png",
  });
}

await browser.close();
