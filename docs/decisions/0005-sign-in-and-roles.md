# ADR 0005: Own sign-in with server-side sessions and three fixed roles

- Status: Accepted
- Date: 2026-11-30

## Context

The web app had no login, so anyone who could reach it (for example through a tunnel link) saw
signals, paper trades and the owner's capital, and could switch the kill switch on through the
API. The owner asked for authentication, authorization and a default super admin. It is a
personal tool with few users, the repo is public, and costs must stay near zero.

## Decision

- Our own accounts in PostgreSQL, no external identity provider (no cost, no third party).
- Argon2id passwords (`argon2-cffi`). Opaque random session tokens stored hashed in the
  database, not signed stateless tokens: sign-out, disabling and role changes take effect at once,
  and there is no signing key to leak.
- The API authenticates `Authorization: Bearer` only. The web app holds the token in an
  `HttpOnly` cookie and adds the header on the server.
- Three roles with a fixed permission table in code. Every route declares a permission; a test
  fails for a route that is not in the expected table.
- No default password: the first super admin gets a random temporary one, shown once.

## Consequences

- Easy to revoke and to reason about; every request costs one database lookup.
- We own the security of sign-in: no two-factor, no outside review. Revisit (identity provider
  or two-factor) before more people use it or before any real-money feature.
- Any new endpoint must be given a permission, and money fields must be hidden from viewers.
  Backtests send viewers only listed-safe fields. Signals hide the size and every risk text: a
  new money field on signals must be removed there too.
