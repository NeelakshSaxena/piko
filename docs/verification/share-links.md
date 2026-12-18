# Share links (ADR-029): verification

- Date: 2026-12-18. Branch `feat/share-link`, based on `deployment` at `e5399cb`.
- Reviewer: implementing agent only; not independently audited.
- Database: a local, throwaway Postgres 16 (`127.0.0.1:55432/piko_local`). The production Supabase database was not
  written to; migration `0008` was applied only to the local database by the test suite.

## Baseline (before any change, same machine)
- Backend `pytest -q backend`: 514 passed.
- Web `npx vitest run`: 149 passed (8 files); `npm run typecheck`: OK.

## After the change
| Command | Result |
|---|---|
| `pytest -q -p no:cacheprovider backend` | 537 passed (exit 0); 23 new in `backend/tests/test_api_shares.py` |
| `ruff check backend` | All checks passed |
| `ruff format --check backend` | 84 files already formatted |
| `mypy backend/app` | no issues in 44 source files |
| `npm run typecheck` (web) | OK |
| `npx vitest run` (web) | 158 passed (9 files); 9 new in `web/src/pages/share.test.tsx` |
| `npm run build` (web) | built |
| `git diff --stat origin/deployment -- android` | empty: no Android change |

## What the new tests cover
- Backend: create returns link, username and password once and stores only hashes; guardian, child and other family
  refused; label limits; 20-link cap; password accepted with or without dashes and in any case; every refusal gives the
  same answer; the 10th wrong password locks the link; sign-in rate limit per IP; a second sign-in ends the first viewer;
  the view holds location, route since creation and health, and no SOS, messages or ids; a viewer token is refused by
  other endpoints and a user token by the view; audit rows; stop, expiry, revoked issuer and revoked child all close the
  view; list; retention deletes old rows; migration upgrade to `0008` and downgrade to `0007`.
- Web: viewer sign-in and live view (with an accessibility check), uniform refusal, link ended, stale location with no
  route, missing link fragment, parent create, list and stop, guardian sees no controls, link built with a `#` fragment.

## Not verified
- No real phone or production data: the view was tested with fixture telemetry only.
- Not deployed, so no browser test against the real Vercel hosts.

## Dependency update
- `npm audit --omit=dev` in `web/` reported 2 high findings in `react-router` 7.0.0-7.18.4 (GHSA-2rq8-3rm6-2w8f,
  GHSA-qhgm-jj2j-75wj). They were already on `deployment` and failed CI's audit step. This branch moves
  `react-router-dom` from `7.18.4` to `7.18.8` (lockfile: `react-router` 7.18.8, `set-cookie-parser` 2.7.3).
- After the update: `npm audit --omit=dev` found 0 vulnerabilities; typecheck OK; vitest 158 passed; build OK.
