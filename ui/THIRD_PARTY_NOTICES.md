# Third-party notices: Kestrel UI (`ui/`)

License texts ship with the built bundle in `public/licenses/` (copied to `dist/licenses/`).

## Vendored source (copied into `src/vendor/feathers/`)

| What                                                                                                               | Origin                                                                                                                                                                                | License                                                                                                 | Status                                                                                                       |
| ------------------------------------------------------------------------------------------------------------------ | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------ |
| 26 components, `lib/utils.ts` (`cn`), `lib/styles/index.css` (theme tokens, light/dark variables, base typography) | **FutureHouse Feathers**, `github.com/Future-House/feathers`, commit `868fa30c6b705add56714770775791b9d234ab49` (2025-12-06). Per-file hashes in `src/vendor/feathers/VENDORED.json`. | **Not stated upstream** (no LICENSE file; `package.json` is `"private": true` with no `license` field). | **Must be confirmed with FutureHouse before any release.**                                                   |
| Component structure and much of the code in those Feathers components                                              | **shadcn/ui** (Feathers is "based on shadcn/ui", `components.json`)                                                                                                                   | MIT, © 2023 shadcn                                                                                      | `licenses/MIT_shadcn-ui.txt`                                                                                 |
| Icon geometry in `src/vendor/feathers/icons.ts` (22 icons, generated)                                              | **Carbon Design System** `@carbon/icons-react` 11.71.0, as re-exported by Feathers                                                                                                    | Apache-2.0, © IBM Corp.                                                                                 | `licenses/Apache-2.0_…txt`. Only SVG path data is used; the `Icon` wrapper (`icon.tsx`) is Kestrel-authored. |

Local modifications to vendored files: import paths rewritten from `@/…` to `@feathers/…`
(see `VENDORING.md`). Nothing else.

## Runtime dependencies (installed from npm, bundled into `dist/`)

| Package                                                                                                                                                          | License                                                                                                                              |
| ---------------------------------------------------------------------------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------ |
| `@radix-ui/react-*` (accordion, alert-dialog, collapsible, dialog, dropdown-menu, label, popover, progress, scroll-area, select, separator, slot, tabs, tooltip) | MIT, © 2022 WorkOS                                                                                                                   |
| `react`, `react-dom`                                                                                                                                             | MIT, © Meta Platforms, Inc. and affiliates                                                                                           |
| `class-variance-authority`                                                                                                                                       | Apache-2.0, © Joe Bell                                                                                                               |
| `clsx`                                                                                                                                                           | MIT, © Luke Edwards                                                                                                                  |
| `tailwind-merge`                                                                                                                                                 | MIT, © Dany Castillo                                                                                                                 |
| `tw-animate-css`                                                                                                                                                 | MIT, © Luca Bockmann                                                                                                                 |
| `react-resizable-panels`                                                                                                                                         | MIT, © Brian Vaughn                                                                                                                  |
| `sonner`                                                                                                                                                         | MIT, © Emil Kowalski                                                                                                                 |
| `zod`                                                                                                                                                            | MIT, © Colin McDonnell                                                                                                               |
| `@fontsource/ibm-plex-mono` → **IBM Plex Mono** font files                                                                                                       | SIL Open Font License 1.1, © IBM Corp. (`licenses/OFL-1.1_IBM-Plex-Mono.txt`). "Plex" is a Reserved Font Name; files are unmodified. |

Fonts are bundled locally; the UI makes no requests to Google Fonts or any CDN. Helvetica
Neue (Feathers' sans-serif) is referenced as a system font only and is not distributed.

Build/test tooling (Vite, Tailwind CSS, TypeScript, ESLint, Prettier, Vitest, Testing
Library, jsdom) is not shipped in `dist/`.
