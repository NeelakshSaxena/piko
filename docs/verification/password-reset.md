# Password reset by emailed code (ADR-030): verification

- Date: 2026-12-18. Branch `feat/password-reset`, rebased on `deployment` at `9d6b40c` (after PR #3, share links).
- Reviewer: implementing agent only; not independently audited.
- Database: a local, throwaway Postgres (`127.0.0.1:5432/piko_local`). Migration `0009` was applied only there, by the
  test suite. No real SMTP server was used: tests use a fake mailer and a fake `smtplib` client.

## Results
| Command | Result |
|---|---|
| `pytest -q -p no:cacheprovider backend` | 559 passed; 22 new in `backend/tests/test_api_password_reset.py` |
| `ruff format --check backend` / `ruff check backend` | 88 files already formatted / All checks passed |
| `mypy backend/app` | no issues in 46 source files |
| `npx tsc --noEmit` (web) | OK |
| `npx vitest run` (web) | 164 passed; 7 new in `web/src/pages/pages.test.tsx` ("forgot password") |
| `npm run build` / `npm audit --omit=dev` (web) | built / 0 vulnerabilities |

## What the new tests cover
- Backend: off (503) without SMTP; the whole flow mails only the account's own address, the code works in any case and
  without dashes, the old password and old refresh token stop working, a "password changed" notice is sent; unknown
  addresses and child accounts get the same answer and no email; 5 wrong codes lock; expiry; a new request replaces the
  old code; a code works only for its own account; the reset token is single-use and expires; 3 per hour per account;
  per-IP rate limit; password length checks keep the token usable; only digests are stored; a failed send still answers
  202 and revokes the row; a completed reset lifts the login lockout; minimum response time; audit actions; SMTP
  STARTTLS and SSL modes, login, error text hides server details, header injection refused; migration up to `0009` and
  down to `0008` and `0007`.
- Web: sign-in page links to the reset page; the three steps with axe checks at each; wrong code shows the server's
  message and "Send a new code" asks again; short and mismatched passwords are caught before any request; "not set up"
  message; an expired reset starts over.
