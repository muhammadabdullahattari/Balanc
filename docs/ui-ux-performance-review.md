# UI/UX and performance review — 8 December 2026

Scope: the React web client (`frontend/src`), read against the README, the
frontend standards, `docs/frontend-review.md` and the WhatsApp agent in
`backend/src/ledgerpilot/workspace/whatsapp_*`.

## Why the app felt heavy

| Cause | Effect | Fix |
|---|---|---|
| `body` paper texture used `background-attachment: fixed` with an SVG `feTurbulence` noise tile | The whole window repainted on every scroll frame | Texture moved to a fixed `body::before` layer that is painted once |
| `backdrop-filter: blur(14px) saturate()` on the sticky header; blurs on the dialog overlay and chart tooltip | Continuous re-blurring of content scrolling underneath | Blurs removed; near-opaque surfaces keep the look |
| Page entrance motion: title "inked in" over 700 ms, sections staggered up to 380 ms + 360 ms | Content took ~0.75 s to appear after every click | 180–200 ms rise, stagger capped at 80 ms; sidebar no longer animates; charts draw in 350–450 ms |
| `Suspense` lived inside the per-page keyed error boundary | Every navigation unmounted the page and flashed the skeleton | `Suspense` now wraps the keyed boundary, so the current page stays until the next one is ready |
| Page code was fetched only on click | Visible wait on first visit to each page | Code is prefetched on hover, focus or touch of a nav link, and the five everyday pages are warmed in idle time (skipped on Save-Data) |
| `Landing`, `Auth` and `PublicPayLink` were bundled into the workspace chunk | Signed-in users downloaded screens they never see | All three are lazy-loaded |

## Bugs fixed

1. **Spinner on every button that shares a request.** `Button` rendered a
   spinner whenever `busy` was true, and many screens pass one mutation's
   `isPending` to several buttons (Send on WhatsApp / Slack / email,
   Download PDF / HTML, approve buttons in table rows, and about 25 other
   places). `Button` now remembers which button was pressed; only that one
   spins, the others are held disabled. The WhatsApp dispatch row and the
   visual export bar also pass the exact channel / format.
2. **Undefined CSS tokens.** `--border`, `--border-strong`, `--good`,
   `--surface-muted` and `--font-mono` were used in eight feature files but
   never defined, so those panels lost their borders and fills (for
   example the two WhatsApp forms). They are now aliases of the real tokens.
3. **Payment Fraud Shield.** Bullets hung outside the panel, "Review
   alerts" looked like a button but was a badge, and the copy read "2
   active risk flag(s) … (0 critical, 0 high)". Rebuilt as a status strip
   with "Needs review", natural plurals, zero counts hidden and a "+N more"
   line.
4. **WhatsApp binding form** was pre-filled with a sample number
   (`+923001234567`, "Finance Owner") that was easy to save by mistake. It
   now starts empty, validates E.164 format, and the simulator falls back
   to the first bound number.
5. **Sidebar icons.** Eight different pages shared the same checkbox icon.
   Each page now has its own icon.
6. **"(s)" plurals** in reminders, imports, key erasure, close and tax
   screens now read "1 item" / "3 items".

## Landing page

New sections: highlights strip, **Run your books from WhatsApp** (six things
people can do from chat, each with an example message, beside a sample
conversation), three-step onboarding, refreshed feature grid (AI assistant,
financial audit, quick review, offline receipt capture, autonomous office,
connectors and API, firm workspace), security points and an FAQ. Sections
below the fold use `content-visibility: auto`.

## Tests

- `tests/ui.test.tsx`: new case — pressing one of two buttons that share a
  `busy` flag spins only that button.
- `tests/tier2-wave.test.tsx`: updated to the new landing copy.

Run `npm run test:ui`, `npm run build` and `npm run test:browser` before
merging; the review environment could not install the project's
dependencies, so these were not run here.

## Still worth doing

- `p3-automation.tsx` (228 KB source, 117 KB chunk) serves 16 routes from one
  file; splitting it per tab would cut those pages' download most.
- `styles.css` (≈6,000 lines) redefines many selectors three times as the
  design evolved; consolidating would make the next change safer.
- Prettier already fails on 17 files on `main`; `format:check` will keep
  failing until they are formatted.
