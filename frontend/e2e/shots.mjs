// Screenshot every screen and report console errors. Usage: node e2e/shots.mjs [light|dark] [width] [outDir]
import fs from "node:fs";
import { chromium } from "@playwright/test";
const [theme = "light", width = "1440", out = "/tmp/eiaop-shots"] = process.argv.slice(2);
const base = process.env.BASE_URL ?? "http://localhost:5410";
const pw = fs.readFileSync(new URL("../../.env", import.meta.url), "utf8").match(/^SEED_ADMIN_PASSWORD=(.+)$/m)[1];
fs.mkdirSync(out, { recursive: true });
const b = await chromium.launch({ channel: "chrome" });
const ctx = await b.newContext({ viewport: { width: +width, height: 960 }, colorScheme: theme });
const p = await ctx.newPage();
const errs = [];
p.on("console", (m) => m.type() === "error" && errs.push(`${p.url()} ${m.text().slice(0, 200)}`));
p.on("pageerror", (e) => errs.push(`${p.url()} ${e.message.slice(0, 300)}`));
await p.goto(base + "/sign-in");
await p.waitForTimeout(600);
await p.screenshot({ path: `${out}/${theme}-${width}-signin.png` });
await p.getByLabel("Work email").fill("admin@halden.example.com");
await p.getByLabel("Password").fill(pw);
await p.getByRole("button", { name: "Sign in", exact: true }).click();
await p.getByRole("link", { name: "Dashboard" }).first().waitFor({ state: "attached" });
const pages = (process.env.PAGES ?? "/ /agents /agents/research-agent /workflows /playground /approvals /mcp /tools /knowledge /pipeline /memory /analytics /models /evaluation /observability /traces /users /settings").split(" ");
for (const path of pages) {
  await p.goto(base + path);
  await p.waitForLoadState("networkidle").catch(() => {});
  await p.waitForTimeout(900);
  const over = await p.evaluate(() => document.documentElement.scrollWidth - innerWidth);
  if (over > 1) errs.push(`${path} overflows by ${over}px at ${width}`);
  await p.screenshot({ path: `${out}/${theme}-${width}-${path.replace(/\W+/g, "_")}.png`, fullPage: !!process.env.FULL });
}
console.log(errs.length ? [...new Set(errs)].join("\n") : "no console errors, no overflow");
await b.close();
