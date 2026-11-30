# Sign-in and access

Everything except health, version and signing in needs an account. There is **no sign-up**: a
super admin creates accounts.

## Roles

| May | Super admin | Admin | Viewer |
| --- | --- | --- | --- |
| Market data, charts, live prices, signals, backtests, news, data quality | Yes | Yes | Yes |
| Capital, risk limits, position sizes, money amounts, paper trading | Yes | Yes | No |
| Kill switch (switching off also needs the admin token) | Yes | Yes | No |
| Manage users | Yes | No | No |

For a viewer the API itself removes position sizes and amounts from signals, **including the
text reasons and veto messages** (every risk text is replaced). For backtests it sends only
fields listed as safe (prices, percentages, ratios, counts and times; equity curves start at 100),
so a new field stays hidden until someone lists it. The configuration hash is hidden too (it covers
the capital and could be guessed back), and percentages are rounded to two decimals. Trade sizes
are rounded to the exchange's lot size, so results still depend very slightly on the capital:
**do not use your real capital for a backtest that others will see** (the default is 1000).
The table lives in `app/auth/permissions.py`.

## The first super admin

`pnpm db:migrate` creates `superadmin` **if no super admin exists**, and prints a random temporary
password once. You must change it when you first sign in. Nothing is created or changed if any
super admin exists, even a disabled one. There is no default password anywhere in the code.

On a production server, run it yourself after the first deploy, so the password goes to your
terminal and not into the container logs:

```bash
docker compose --env-file infra/prod.env -f infra/docker-compose.prod.yml run --rm api python -m app.auth bootstrap
```

## Managing accounts

In the web app a super admin uses **Users** (the icon in the header). On the server, from `apps/api`:

```bash
uv run python -m app.auth list
uv run python -m app.auth create <username> --role viewer      # viewer | admin | super_admin
uv run python -m app.auth reset-password <username>            # forgot a password
uv run python -m app.auth set-role <username> <role>
uv run python -m app.auth disable <username>                   # or enable
uv run python -m app.auth unlock <username>                    # after too many failed sign-ins
```

**Forgot the super admin password?** Run `reset-password superadmin`. The command line needs access
to the server and its database; that is the recovery path.

- Accounts are disabled, never deleted. The last active super admin cannot be disabled or demoted.
- On the Users page you cannot change your own account.
- Changing a role, disabling or resetting signs the user out everywhere. Changing your own
  password signs out your other sessions.

## Passwords and sessions

- Passwords: 12 to 128 characters, without the username, not one of a few very common ones.
  There are no symbol or number rules. Stored only as Argon2id hashes. Temporary passwords are
  random (about 115 bits).
- Sessions: a random token; the database keeps only its SHA-256. A session ends 7 days after
  sign-in (`AUTH_SESSION_HOURS`), or after 12 hours unused (`AUTH_IDLE_MINUTES`). Pages that
  refresh themselves count as use, so **an open tab stays signed in until the 7-day limit**. Sign
  out when you leave a shared device. The live price stream does not count as use, and closes
  within about a minute of the session ending.
- Cookie: the web app keeps the token in `aitp_session` (`HttpOnly`, `SameSite=Lax`, `Secure`
  when the visitor uses HTTPS). Scripts cannot read it. The API itself accepts only an
  `Authorization: Bearer` header, so another website cannot use your cookie against it. The web
  forms are Next.js server actions, which reject requests from another origin.
- Guessing: per 15 minutes, 5 attempts for a username from one address, 20 for a username from
  anywhere, and 30 from one address. Refused attempts are not counted, so one address cannot use
  up a username's 20. Password changes are counted separately, with the same limits. Somebody guessing from **several** addresses (four or more) can still keep a
  username locked for a while, and `superadmin` is a known name; `unlock` clears it. If Redis
  cannot be reached, sign-in is refused. The address is only trustworthy behind the production
  proxy or the tunnel: someone reaching the development web server directly (it listens on your
  local network) can invent it, and then only the per-username limit holds them.
- Audit: sign-ins, failures, sign-outs and account changes go to the append-only `auth_events`
  table (who and when; never passwords or tokens, and a failed sign-in names an account only if it
  exists). There is no page for it yet.

## Using the API directly

```bash
curl -s http://127.0.0.1:8000/auth/login -H 'content-type: application/json' \
  -d '{"username": "...", "password": "..."}'      # returns "token"
curl -s http://127.0.0.1:8000/signals -H "Authorization: Bearer <token>"
```

In Swagger (`/docs`, development only) use **Authorize** and paste the token. A command typed like
the above stays in your shell history.

## What this does not do

- **No two-factor sign-in**, email, or self-service password reset.
- **HTTPS is required** for any access beyond your own computer. With `SITE_ADDRESS=:80` (plain
  HTTP, for testing) passwords and cookies travel unencrypted. Use a domain name so Caddy sets up
  HTTPS. `pnpm tunnel` uses HTTPS.
- The API trusts the web app to report the visitor's address (used only for the guessing limit).
  Keep the API off the public internet, as the production setup does.
- Telegram alerts and the command line are not covered by roles: whoever can read the chat or run
  commands on the server sees what those show.
- Signed-in does not mean safe to make public: this is a personal research tool, not reviewed by
  an outside security tester.
