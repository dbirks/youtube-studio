# Studio frontend

The admin interface for the personal learning studio (design handoff:
[`design/handoff/README.md`](../design/handoff/README.md), ADR 0005). This
package is the foundation: app shell, design tokens, UI primitives, routing
and the dev/test setup. Screens are lazy-loaded stubs ("Not built yet") until
their feature slices are built.

## Stack

- Vite 8, React 19, TypeScript (strict), react-router, @tanstack/react-query
- Plain CSS with custom properties (`src/styles/tokens.css` holds every
  colour; no raw hex anywhere else)
- IBM Plex Sans/Mono self-hosted from @fontsource (no CDN)
- Biome for lint and format, Vitest + Testing Library for unit tests,
  Playwright for e2e

## Commands

| Script           | What it does                                                                                                                |
| ---------------- | --------------------------------------------------------------------------------------------------------------------------- |
| `pnpm dev`       | Vite dev server; `/api` and `/healthz` proxy to `VITE_BACKEND_URL` (default `http://127.0.0.1:8000`)                        |
| `pnpm build`     | Production build into `dist/`                                                                                               |
| `pnpm typecheck` | `tsc --noEmit`                                                                                                              |
| `pnpm lint`      | `biome check .`                                                                                                             |
| `pnpm format`    | `biome check --write .`                                                                                                     |
| `pnpm test`      | Vitest unit/component tests                                                                                                 |
| `pnpm e2e`       | Builds, then Playwright against `vite preview` (routes at 1440×900 and 390×844, layout assertions, screenshots into `out/`) |

## Testing

- Unit/component tests: `pnpm test` (Vitest, `src/**/*.test.{ts,tsx}`).
- E2E: `pnpm e2e` builds the app, starts `vite preview`, and runs the
  Playwright suite in `e2e/`. Most specs run against a mocked API; the
  real-server specs (`real`, `capture-*`, `review-voice`, `narrate-*`,
  `publish-real`) start their own throwaway `studio serve` backend and Vite
  dev server. They need the development Postgres on `127.0.0.1:55440`
  (`studio`/`studio`), the backend dependencies (`uv sync` in `backend/`),
  `ffmpeg`, and Playwright's Chromium (`pnpm exec playwright install chromium`).
- **Parallel runs are safe.** Every run picks its own preview port (set
  `E2E_PORT` to pin one; otherwise a free port is chosen once per run) and
  creates its own databases — `studio_e2e_real_<run>`,
  `studio_e2e_capture_<run>`, and friends, suffixed with the run's id — in
  the Playwright global setup, migrates them once, and drops them in the
  global teardown (`e2e/real-db.ts`, `e2e/global-setup.ts`). Two runs on one
  machine, or two checkouts of this repo, never share a port or a schema, so
  `alembic upgrade head` never races. The backend pytest suite isolates the
  same way (`backend/tests/conftest.py`: one private database per session).

## Layout

- `src/styles/tokens.css` — every design token from the handoff table
- `src/ui/` — Button, IconButton, Card, Chip, Tag, SectionLabel, ProgressBar,
  Banner, MicButton, Sheet, Icon
- `src/shell/` — header (56px), side menu (240px, hidden below 700px),
  right panel slot (380px, drops under content below 1000px), keyboard
  shortcut registry with the `?` overlay, shell data hook (empty state; no
  mock projects)
- `src/screens/<name>/index.tsx` — one lazy file per route
- `src/api/client.ts` — typed fetch wrapper; parses
  `{"error":{code,message}}` into `ApiError`
- `e2e/` — route and layout specs

## Notes

- Shell data (`useShellData`) returns an empty state on purpose; the backend
  is authoritative and no mock projects are invented.
- Screenshots and build output stay in `out/` and `dist/` (gitignored).
