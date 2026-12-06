import js from "@eslint/js";
import tseslint from "typescript-eslint";
import reactHooks from "eslint-plugin-react-hooks";
import reactRefresh from "eslint-plugin-react-refresh";
import prettier from "eslint-config-prettier";

// Flat config for a React 19 + TypeScript (Vite) app.
// Type-checked linting (recommendedTypeChecked) is the high-value layer: it
// catches floating/misused promises and unsafe `any` flow that plain ESLint
// can't see. react-hooks rules catch stale closures / missing deps.
export default tseslint.config(
  {
    ignores: [
      "dist",
      "node_modules",
      "coverage",
      "playwright-report",
      "test-results",
      "*.config.js",
      "*.config.ts",
    ],
  },
  js.configs.recommended,
  ...tseslint.configs.recommendedTypeChecked,
  {
    files: ["**/*.{ts,tsx}"],
    languageOptions: {
      parserOptions: {
        // Two projects: tsconfig.json (app/prod, noUncheckedIndexedAccess on)
        // and tsconfig.test.json (tests + e2e, that flag relaxed). Every
        // linted file must belong to one of them. projectService isn't used
        // here because it only auto-discovers files named `tsconfig.json`,
        // and the test files are intentionally excluded from that one.
        project: ["./tsconfig.json", "./tsconfig.test.json"],
        tsconfigRootDir: import.meta.dirname,
      },
    },
    plugins: {
      "react-hooks": reactHooks,
      "react-refresh": reactRefresh,
    },
    rules: {
      "react-hooks/rules-of-hooks": "error",
      "react-hooks/exhaustive-deps": "warn",
      "react-refresh/only-export-components": ["warn", { allowConstantExport: true }],

      // The article's three bans: no untyped escape hatches, no silenced
      // type errors, no stray debug logging in production code.
      "@typescript-eslint/no-explicit-any": "error",
      "@typescript-eslint/ban-ts-comment": "error",
      "no-console": ["error", { allow: ["warn", "error"] }],

      // Keep no-misused-promises for conditions / void-callbacks, but allow
      // async JSX event handlers (onClick={async …}). React ignores a
      // handler's return value, and these handlers already try/catch
      // internally — the attribute check is noise for a React app.
      "@typescript-eslint/no-misused-promises": ["error", { checksVoidReturn: { attributes: false } }],

      // XSS source guards. A React SPA's only realistic XSS sinks are raw-HTML
      // injection, so we ban them at the source instead of pulling in the
      // Node-oriented `eslint-plugin-security` (whose fs/child_process rules
      // don't apply here and whose `detect-object-injection` is pure noise).
      // Zero new dependency, zero false positives — flags exactly the two
      // ways raw HTML can reach the DOM.
      "no-restricted-syntax": [
        "error",
        {
          selector: "JSXAttribute[name.name='dangerouslySetInnerHTML']",
          message:
            "dangerouslySetInnerHTML is an XSS sink. Render via react-markdown / plain text instead.",
        },
        {
          selector:
            "CallExpression[callee.object.name='document'][callee.property.name='execCommand']",
          message:
            "document.execCommand is deprecated. Use navigator.clipboard.writeText and manual-copy fallback UI instead.",
        },
      ],
      "no-restricted-imports": [
        "error",
        {
          paths: [
            {
              name: "rehype-raw",
              message:
                "rehype-raw lets raw HTML through react-markdown (XSS). Keep markdown sanitized.",
            },
          ],
        },
      ],
    },
  },
  {
    // logger.ts is the sanctioned console sink — every other module routes
    // through it, so console IS the implementation here, not a stray debug log.
    files: ["src/services/logger.ts"],
    rules: { "no-console": "off" },
  },
  {
    // Tests + e2e: relax the type-checked rules that false-positive on test
    // idioms. node:test's `test()` returns a promise the runner tracks (not a
    // floating bug), and mocks legitimately pass loosely-typed fixtures.
    files: ["**/*.test.{ts,tsx}", "src/vitest/**", "e2e/**"],
    rules: {
      "@typescript-eslint/no-floating-promises": "off",
      "@typescript-eslint/no-misused-promises": "off",
      "@typescript-eslint/unbound-method": "off",
      "@typescript-eslint/no-unsafe-assignment": "off",
      "@typescript-eslint/no-unsafe-member-access": "off",
      "@typescript-eslint/no-unsafe-argument": "off",
      "@typescript-eslint/no-unsafe-call": "off",
      "@typescript-eslint/no-unsafe-return": "off",
      "@typescript-eslint/no-base-to-string": "off",
      "@typescript-eslint/require-await": "off",
    },
  },
  prettier,
);
