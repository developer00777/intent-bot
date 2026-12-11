import { defineConfig, globalIgnores } from "eslint/config";
import nextVitals from "eslint-config-next/core-web-vitals";
import nextTs from "eslint-config-next/typescript";

const eslintConfig = defineConfig([
  ...nextVitals,
  ...nextTs,
  // CommonJS build helpers (e.g. scripts/emfile-guard.cjs) must use require().
  {
    files: ["**/*.cjs"],
    rules: { "@typescript-eslint/no-require-imports": "off" },
  },
  {
    rules: {
      // Logos are small SVG files; next/image adds nothing for them and the
      // Cloudflare build has no image optimizer.
      "@next/next/no-img-element": "off",
      // Sign-in, sign-out and session expiry use a full page load on purpose,
      // so every piece of the previous user's state is dropped.
      "@next/next/no-location-assign-relative-destination": "off",
    },
  },
  // Override default ignores of eslint-config-next.
  globalIgnores([
    // Default ignores of eslint-config-next:
    ".next/**",
    "out/**",
    "build/**",
    "next-env.d.ts",
    // Archived pre-refactor copies; not part of the build.
    "legacy/**",
    // Cloudflare (OpenNext/wrangler) build output.
    ".open-next/**",
    ".wrangler/**",
  ]),
]);

export default eslintConfig;
