# KT5 Auth, Accounts & CRM (Phase D)

Code: `backend/app/core/security.py`, `app/services/{auth,accounts,audit}.py`, `app/api/{auth,accounts,admin}.py`.
Errors are always `{"error": "<CODE>", "message": "…"}`. Money is serialized as decimal **strings**.

## Tokens

| | Access token | Refresh token |
|---|---|---|
| Format | JWT (HS256), `typ=access`, `iss=kt5`, `sub=user id`, `role` | Opaque, 256-bit random (`kt5r_…`) |
| Lifetime | 15 min (`KT5_JWT_ACCESS_TTL_SECONDS`) | 30 days (`KT5_JWT_REFRESH_TTL_SECONDS`) |
| Stored server-side | No | Only its SHA-256 (`refresh_tokens.token_hash`) |
| Sent as | `Authorization: Bearer …` | Request body to `/auth/refresh` and `/auth/logout` |

* **The user is loaded on every request.** Suspending a user or changing their role takes effect at once, not when the
  15-minute token expires.
* **Rotation:** every refresh returns a new pair and revokes the old refresh token, within one *family* started at
  login. Presenting a revoked token again means it leaked (or a client raced itself). The **whole family** is then
  revoked and the user must log in again. The revocation is committed even though that request fails.
  **The web terminal must never refresh concurrently**; it should serialize refreshes through one promise.
* Passwords use Argon2id and must be 10–128 characters. The upper bound limits the CPU cost of each attempt. An unknown
  email takes as long to reject as a wrong password, and both return the same `INVALID_CREDENTIALS` body.
* Argon2 runs in a bounded thread pool (`KT5_PASSWORD_HASH_WORKERS`, default 4), **never on the event loop**. Each
  check is ~50–100 ms of CPU; on the loop, a burst of logins would freeze price fan-out and WebSockets for the whole
  process. The pool also caps how much CPU a login flood can take.
* Refresh-token rows accumulate, about 100 per active session per day. The `maintenance` process
  (or `python -m app.cli purge-tokens`, in development)
  deletes rows past expiry. Revoked rows are kept until they expire, because they're how token reuse is detected.

## Throttling (Redis, shared by all API processes)

| What | Limit (per 5 min) | Response |
|---|---|---|
| Failed logins per email | 10 | `429 RATE_LIMITED` + `Retry-After`; even the right password is refused until the window resets |
| Failed logins per client IP | 50 | same |
| Registrations per client IP | 10 | same |

Each attempt is **reserved atomically (Redis INCR) before the password is checked**, so parallel requests can't slip
past the limit. A successful login gives its attempt back and clears the email's failures, so only failures count. If
the IP limit is the one that blocks, the attempt isn't charged to the email, so the victim's own budget isn't used up.
If Redis is down, the limiter **fails open** (logged). Behind nginx, run uvicorn with
`--proxy-headers --forwarded-allow-ips=<nginx IP>` so the client IP is the real one.

## Endpoints

| Method & path | Auth | Notes |
|---|---|---|
| `POST /api/v1/auth/register` | — | `{email, password, full_name, country?, phone?}` → user (201). New users are `CLIENT`, `ACTIVE`, KYC `NONE` |
| `POST /api/v1/auth/login` | — | `{email, password}` → `{access_token, token_type, expires_in, refresh_token, refresh_expires_in}` |
| `POST /api/v1/auth/refresh` | — | `{refresh_token}` → new pair |
| `POST /api/v1/auth/logout` | — | `{refresh_token}` → 204; revokes that login's whole family; idempotent |
| `GET /api/v1/auth/me` | user | profile |
| `POST /api/v1/accounts` | user | `{account_type: STANDARD\|CENT, leverage?}` → account (201) |
| `GET /api/v1/accounts` | user | your accounts |
| `GET /api/v1/accounts/{login}` | user | `404` both for a missing account and for someone else's |
| `GET /api/v1/admin/users?q&status&limit&offset` | staff | search by email/name (wildcards matched literally) |
| `GET /api/v1/admin/users/{id}` | staff | user + accounts |
| `PATCH /api/v1/admin/users/{id}` | admin | `{status?, role?, kyc_status?, full_name?, country?, phone?}` |
| `PATCH /api/v1/admin/accounts/{login}` | admin | `{status?, trade_allowed?, leverage?, comment?}` |

## Opening an account

* STANDARD joins `KT5_STANDARD_GROUP` (USD); CENT joins `KT5_CENT_GROUP` (USC, where 100 USC = 1 USD).
* **A cent lot is 0.01 of a standard lot** (1 lot of EURUSD = 1,000 EUR, not 100,000). See
  [ledger-finance.md](ledger-finance.md#lot-size).
* Leverage defaults to the group's `default_leverage` and must be within `1…max_leverage` (`422 INVALID_LEVERAGE`).
* At most `KT5_MAX_ACCOUNTS_PER_USER` (10). The user row is locked while counting, so concurrent requests can't
  exceed the cap.
* The account and its two ledger accounts (`CLIENT:{login}:CLIENT_BALANCE` / `CLIENT_CREDIT`, LIABILITY, in the
  account's currency) are created in **one transaction**. The balance starts at 0; deposits arrive through the ledger
  in Phase E.

## Roles (CRM)

| Role | Read users/accounts | Change users/accounts | Manage ADMIN/SUPERADMIN |
|---|---|---|---|
| CLIENT | — | — | — |
| DEALER, RISK_MANAGER | ✓ | — | — |
| ADMIN | ✓ | ✓ | — |
| SUPERADMIN | ✓ | ✓ | ✓ |

* Nobody can change their **own** role or status: no self-escalation and no self-lockout.
* Suspending or closing a user revokes all their refresh tokens in the same transaction.
* Every change writes an `audit_log` row with `before`/`after` values in the same transaction, so a change can't land
  without its audit row.
* The first SUPERADMIN is created from a terminal: `python -m app.cli create-admin you@example.com`. The password is
  prompted for, never passed as an argument.

## WebSocket pricing per account

`/ws/quotes` is still public, priced with the display group. Once logged in, the terminal sends
`{"op":"auth","token":"<access token>","login":<account>}`. The server checks that the token's user is active and owns
that account, then switches the session to the **account's group pricing** and re-prices current subscriptions at
once. Symbols that group can't trade are dropped and listed in `{"t":"authed",…,"dropped":[…]}`. After 5 failed `auth`
attempts the connection is closed.

## Browser access

* `KT5_ALLOWED_ORIGINS` lists the web terminal's origin(s). It drives CORS, and the WebSocket refuses other origins
  (close code 1008), which prevents cross-site WebSocket hijacking.
* Outside dev, the API refuses to start without it.
* CORS runs without credentials mode: tokens travel in headers, not cookies.

## Two-step sign-in

Optional for every user (Security button). Codes are TOTP (RFC 6238, 6 digits, 30 s, one step of drift), each usable
once. Ten single-use recovery codes are shown once and stored hashed. Five wrong codes lock the second step for
15 minutes (counted in the database). Switching it on ends the user's other sessions. The authenticator key is stored
encrypted with `KT5_MFA_KEY` (>= 32 random characters, outside the database): never change it. Without it, nobody can
set it up and users who have it can't sign in. Lost phone and codes: `python -m app.cli reset-mfa <email>`
(`Reset two-step sign-in.cmd` on the hosted setup), after verifying who is asking.

Not yet built: requiring it for staff, password reset and email verification (both need an email service).

