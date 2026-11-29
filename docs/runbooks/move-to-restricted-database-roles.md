# Move the database onto restricted roles

Use this when a deployment connects as a database superuser. Afterwards the API
connects as a runtime role that row-level security applies to, and migrations run
as a separate owner role that is not a superuser.

The move builds a **new database** with the migrations and copies the data into it.
The current database is not changed, so going back means restoring the old
connection settings. Rehearsed by `backend/tests/test_restricted_role_move.py`.

## Before you start

- About 30 minutes, at a quiet time. Writes made between the copy and the switch
  are lost, so stop the API first (step 2).
- A machine with this repository, the backend virtual environment, and Docker.
- From the Railway Postgres service, its **public** connection URL
  (`DATABASE_PUBLIC_URL`). It connects as `postgres`.
- Two new passwords of at least 16 characters, from your password manager.
- Check the server version (`SELECT version();` in the Railway Data tab) and use
  the same major version for the client image below, for example `postgres:16`.

Set these in your shell only (never on the command line or in a file):

```powershell
$env:SOURCE_URL = "<DATABASE_PUBLIC_URL of the Postgres service>"
$env:APP_DB_PASSWORD = "<new runtime password>"
$env:MIGRATION_DB_PASSWORD = "<new owner password>"
```

## Steps

1. **Back up**, even if the provider keeps its own backups.
   ```powershell
   $env:BACKUP_DATABASE_URL = $env:SOURCE_URL
   backend/.venv/Scripts/python.exe scripts/db_backup.py backup --out backups --image postgres:16
   ```
   Keep the folder somewhere safe. (`db_backup.py` takes `--docker` for a local
   container; for a remote server use a client with matching `pg_dump`.)

2. **Stop writes.** In Railway, open the API service and remove the active
   deployment (or set replicas to 0).

3. **Check** (read-only):
   ```powershell
   backend/.venv/Scripts/python.exe scripts/move_to_restricted_roles.py check --target-db ledgerpilot --image postgres:16
   ```
   It must print `ready`. It refuses if the target database already exists or a
   role of that name is privileged.

4. **Prepare, migrate, copy, verify**, one at a time, stopping on any error:
   ```powershell
   foreach ($step in "prepare", "migrate", "copy", "verify") {
     backend/.venv/Scripts/python.exe scripts/move_to_restricted_roles.py $step --target-db ledgerpilot --image postgres:16
     if ($LASTEXITCODE) { break }
   }
   ```
   `verify` compares every table's row count and checks that the runtime role
   cannot bypass row-level security. If anything fails before the switch, drop the
   new database (`DROP DATABASE ledgerpilot WITH (FORCE)`) and start again from 3;
   nothing has changed for users.

5. **Switch the API service variables.** Use the Postgres service's private
   host and port (as in its `DATABASE_URL`), database `ledgerpilot`:

   | Variable | New value |
   |---|---|
   | `DATABASE_URL` | `postgresql+psycopg://ledgerpilot_app:<runtime password>@<private host>:<port>/ledgerpilot` |
   | `APP_DB_USER` / `APP_DB_PASSWORD` | `ledgerpilot_app` / runtime password |
   | `MIGRATION_DATABASE_URL` | `postgresql+psycopg://ledgerpilot_migrator:<owner password>@<private host>:<port>/ledgerpilot` |
   | `MIGRATION_DB_USER` / `MIGRATION_DB_PASSWORD` | `ledgerpilot_migrator` / owner password |
   | `AUTO_MIGRATE` | `0`: the runtime role cannot change the schema; run migrations as a release step with the owner URL |

   Keep a copy of the old values for rollback.

6. **Deploy and check.** Redeploy, then confirm `/health/ready` returns 200, sign
   in, and open a business's ledger and trial balance.

7. **Remove the superuser allowances in code** (a separate change, after step 6
   holds for a day): the `postgres` exceptions in `database.py`, `config.py` and
   `migrations/env.py`, the pattern-matched origins in `main.py` and
   `shared/middleware.py`, and the forced `SameSite=None`.

## Rollback

Restore the old `DATABASE_URL`, `APP_DB_USER`, `MIGRATION_*` and `AUTO_MIGRATE`
values and redeploy. The old database was never modified. Anything written to the
new database after the switch is not in the old one; copy it back by hand if needed.
Once the new setup has held for a week, the old database can be dropped after a
final backup.
