# Vendoring plan: FutureHouse Feathers subset

Kestrel's UI does **not** depend on `@future-house/feathers` as a package (it is a private,
unpublished FutureHouse repo; outside users could not install it). Instead a minimal subset is
copied into `src/vendor/feathers/` by a reproducible script and recorded in
`src/vendor/feathers/VENDORED.json` (upstream commit + per-file SHA-256).

```bash
FEATHERS_DIR=../../feathers node scripts/vendor-feathers.mjs   # re-vendor (needs Feathers' node_modules for icons)
```

## Upstream

- Repo: `github.com/Future-House/feathers`, commit recorded in `VENDORED.json`
  (initial vendoring: `868fa30c6b705add56714770775791b9d234ab49`, 2025-12-06).
- Feathers has **no LICENSE file** at that commit (`package.json` says `"private": true`, no
  license field). Its components are shadcn/ui (MIT) adaptations. See `THIRD_PARTY_NOTICES.md`
  and the open licensing questions there.

## What is copied (and only this)

Components (runtime `.tsx`/`index.ts` only; no stories, tests, or MDX):
button, input, textarea, select, label, table, tabs, badge, card, dialog, alert-dialog, sheet,
resizable, scroll-area, separator, tooltip, sonner, progress, skeleton, accordion, collapsible,
timeline (incl. `timeline-accordion`), typography, theme-provider, popover, dropdown-menu.

Dependency closure (verified by grepping runtime imports at the recorded commit):

| Needed by                                                                                                                                                           | Package (license)                                                                                                                                      |
| ------------------------------------------------------------------------------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------ |
| all                                                                                                                                                                 | `react`, `react-dom` 19 (MIT); `clsx` (MIT) + `tailwind-merge` (MIT) via `lib/utils.ts` `cn`                                                           |
| button, badge, tabs                                                                                                                                                 | `class-variance-authority` (Apache-2.0)                                                                                                                |
| button, badge, typography                                                                                                                                           | `@radix-ui/react-slot`                                                                                                                                 |
| select / label / tabs / dialog + sheet / alert-dialog / scroll-area / separator / tooltip / progress / accordion + timeline / collapsible / popover / dropdown-menu | `@radix-ui/react-{select,label,tabs,dialog,alert-dialog,scroll-area,separator,tooltip,progress,accordion,collapsible,popover,dropdown-menu}` (all MIT) |
| resizable                                                                                                                                                           | `react-resizable-panels` **v3** (MIT; v4 changed the API)                                                                                              |
| sonner                                                                                                                                                              | `sonner` (MIT)                                                                                                                                         |
| theme (CSS)                                                                                                                                                         | `tailwindcss` 4 (MIT), `tw-animate-css` (MIT)                                                                                                          |
| cross-component                                                                                                                                                     | alert-dialog → button; nothing else crosses component boundaries                                                                                       |

Not needed (Feathers deps we do **not** take): lexical, cmdk, date-fns, embla, vaul, input-otp,
react-day-picker, next-themes, uuid, the remaining Radix packages.

Theme: `src/lib/styles/index.css` copied verbatim (tokens, light/dark variables, `dark`
custom variant, base typography). It relies on `.dark` on `<html>`, which the vendored
`ThemeProvider` sets. `lib/utils.ts` (`cn`) copied verbatim.

Import rewrite (the only source change): `from '@/…'` → `from '@feathers/…'` so the vendored
tree is self-contained and does not collide with the app's own aliases.

## Icons

Feathers re-exports all of `@carbon/icons-react` (Apache-2.0). We do not take that package: it
has an `ibmtelemetry` postinstall hook that reports usage to IBM, which conflicts with the
"no analytics" rule. The script instead renders only the icons we use (with React SSR, inside
Feathers' own `node_modules`) and writes their SVG geometry to `src/vendor/feathers/icons.ts`
with a small typed `Icon` wrapper matching Carbon's props (`size`, `className`, `aria-*`).
Icon list lives in the script (`ICONS`).

## Fonts

Feathers uses Helvetica Neue (system font, not shipped) and loads IBM Plex Mono from the Google
Fonts CDN. We bundle IBM Plex Mono locally via `@fontsource/ibm-plex-mono` (SIL OFL 1.1), so the
UI makes no network requests. The unused fonts in Feathers' `src/assets/fonts` (Noto Sans,
Space Grotesk, Space Mono, Courier Prime) are not referenced by its CSS and are not copied.

## Local modifications

None beyond the import rewrite. Vendored files are excluded from Prettier (to keep diffs against
upstream minimal) but are type-checked and linted with the app.
