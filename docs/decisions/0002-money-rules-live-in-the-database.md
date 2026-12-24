# Decision 0002: Money rules live in the database, with Java as a first check

**Date:** Dec 2, 2026. **Status:** accepted.

## Decision

1. H1, H2, H3, H6 and H7 are enforced by Postgres triggers and `CHECK` constraints in `V2__ledger_guards.sql`. Java (`Money`, `JournalRecipe`) checks the same rules earlier, for clear errors.
2. H1 is a `DEFERRABLE INITIALLY DEFERRED` constraint trigger, so a journal is checked once all of its lines are in, at `COMMIT`.
3. Customer and merchant balances change **only** inside the entry-insert trigger. A direct `UPDATE` is refused using `pg_trigger_depth()`.
4. System accounts (1000, 1200, 1900, 2200) have no balance row and no lock (the hot-account rule).
5. Money is a `BIGINT` count of paise, and the ledger runs in UTC.

## Why

- Any code path reaches the database: a Java bug, a script or a person using `psql`. A rule only in Java can be skipped.
- An immediate check would fail after the first line of every journal, because a journal is never balanced halfway through.
- Letting the trigger own the balance and sequence means the stored balance cannot drift from its entries (H7). The `UPDATE` inside the trigger also locks the row, which stops lost updates.

## Options not chosen

- **Java-only checks:** simpler, but direct SQL could break the books.
- **No stored balance (always sum the entries):** always correct, but slow, and the overdraft check would need a lock anyway.
- **A setting flag to allow balance updates:** any session could set the flag too, so `pg_trigger_depth()` is harder to fake.

## Honest limit

A table owner or superuser can disable triggers. Phase 2 closes this with a separate, least-privilege app role.
