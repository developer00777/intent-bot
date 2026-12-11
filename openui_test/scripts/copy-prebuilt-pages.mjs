// Run after `opennextjs-cloudflare build`. Copies the HTML that `next build`
// prerendered for each page into the Worker's static assets, under __pages/.
// custom-worker.js serves these files directly, so opening a page does not
// start the Next.js server: on the Workers free plan (10 ms CPU per request)
// rendering a page there failed with "Worker exceeded CPU time limit".
//
// The build fails here if a page was not prerendered, instead of the site
// silently falling back to the slow path.
import { copyFileSync, existsSync, mkdirSync } from "node:fs";
import { join } from "node:path";

// Keep in sync with PAGES in custom-worker.js.
const PAGES = ["home", "login", "signup", "invite", "reset-password", "forgot-password", "verify-email", "auth-error"];

const source = join(".next", "server", "app");
const target = join(".open-next", "assets", "__pages");

if (!existsSync(join(".open-next", "assets"))) {
  console.error("copy-prebuilt-pages: run `opennextjs-cloudflare build` first (.open-next/assets is missing).");
  process.exit(1);
}
mkdirSync(target, { recursive: true });

const missing = [];
for (const page of PAGES) {
  // The root page is prerendered as index.html; it is stored as home.html so the
  // assets server does not treat it as a folder index.
  const file = join(source, `${page === "home" ? "index" : page}.html`);
  if (!existsSync(file)) {
    missing.push(file);
    continue;
  }
  copyFileSync(file, join(target, `${page}.html`));
}
if (missing.length) {
  console.error(`copy-prebuilt-pages: these pages were not prerendered:\n  ${missing.join("\n  ")}`);
  process.exit(1);
}
console.log(`copy-prebuilt-pages: ${PAGES.length} pages copied to ${target}`);
