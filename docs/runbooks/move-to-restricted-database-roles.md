# Move the database onto restricted roles

Use this when a deployment connects as a database superuser. Afterwards the API
connects as a runtime role that row-level security applies to, and migrations run
as a separate owner role that is not a superuser.

The move builds a **new database** with the migrations and copies the data into it.
The current database is not changed, so going back means restoring the old
connection settings. Rehearsed by `backend/tests/test_restricted_role_move.py`,
including against PostgreSQL 18.

## Before you start

- About 30 minutes, at a quiet time. Writes made between the copy and the switch
  are lost, so stop the API first (step 2).
- A machine with this repository, the backend virtual environment, and Docker.
- From the Railway Postgres service's **Variables** tab, the full
  `DATABASE_PUBLIC_URL` (host `*.proxy.rlwy.net` with a port). It connects as
  `postgres`. The private `DATABASE_URL` (`*.railway.internal`) does not resolve
  outside Railway, and the host and port from the Networking settings alone are
  not a connection URL.
- Two new passwords of at least 16 characters, from your password manager.
- The server's major version, for the client image: `SHOW server_version;` in the
  Railway Data tab. The commands below use `$image`; set it to match, for example
  `postgres:18` for a version 18 server. A client older than the server cannot dump it.

Type these yourself in the terminal you will run the steps in. Never paste them
into a chat, a ticket or a file. PowerShell records typed commands in its history
file (`(Get-PSReadLineOption).HistorySavePath`); delete those lines afterwards.

```powershell
$env:SOURCE_URL = "<DATABASE_PUBLIC_URL of the Postgres service>"
$env:APP_DB_PASSWORD = "<new runtime password>"
$env:MIGRATION_DB_PASSWORD = "<new owner password>"
$image = "postgres:18"
```

## Steps

1. **Back up**, even if the provider keeps its own backups.
   ```powershell
   $env:BACKUP_DATABASE_URL = $env:SOURCE_URL
   backend/.venv/Scripts/python.exe scripts/db_backup.py backup --out backups --image $image
   ```
   Then prove the backup restores, into a throwaway local server of the same
   version (`<backup folder>` is the folder the backup step printed):
   ```powershell
   docker run -d --name lp-restore-check -e POSTGRES_PASSWORD=restore-check-local -p 127.0.0.1:25440:5432 $image
   $env:RESTORE_ADMIN_URL = "postgresql://postgres:restore-check-local@127.0.0.1:25440/postgres"
   backend/.venv/Scripts/python.exe scripts/db_backup.py verify --backup <backup folder> --docker lp-restore-check
   docker rm -f lp-restore-check
   ```
   Keep the backup folder somewhere safe, away from the encryption keys.

2. **Stop writes.** In Railway, open the API service and remove the active
   deployment (or set replicas to 0).

3. **Check** (read-only):
   ```powershell
   backend/.venv/Scripts/python.exe scripts/move_to_restricted_roles.py check --target-db ledgerpilot --image $image
   ```
   It must print `ready`. It refuses if the target database already exists or a
   role of that name is privileged.

4. **Prepare, migrate, copy, verify**, one at a time, stopping on any error:
   ```powershell
   foreach ($step in "prepare", "migrate", "copy", "verify") {
     backend/.venv/Scripts/python.exe scripts/move_to_restricted_roles.py $step --target-db ledgerpilot --image $image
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
   | `MIGRATION_DB_USER` | `ledgerpilot_migrator` (a name only) |
   | `AUTO_MIGRATE` | `0`: the runtime role cannot change the schema |
   | `MIGRATION_DATABASE_URL`, `MIGRATION_DB_PASSWORD` | **remove** from the API service if present |

   The API never reads the owner credential, so it does not belong on the running
   service. Store it where releases run instead: in the GitHub `production`
   environment, secret `MIGRATION_DATABASE_URL` =
   `postgresql+psycopg://ledgerpilot_migrator:<owner password>@<public host>:<public port>/ledgerpilot`
   (GitHub runners cannot reach the private host), with variables `APP_DB_USER`
   and `MIGRATION_DB_USER` as above. See [environments.md](environments.md).

   Keep a copy of the old values for rollback.

6. **Deploy and check.** Redeploy, then confirm `/health/live` shows the expected
   `version`, `/health/ready` returns 200, sign in, and open a business's ledger
   and trial balance. The API refuses to connect if its role is privileged or owns
   anything, so a 200 also confirms the restricted role is in use.

   Then **change the `postgres` password**, since the old one passed through your
   terminal and history: in the Data tab run `ALTER ROLE postgres PASSWORD '<new>';`,
   then update the Postgres service's password variables (`POSTGRES_PASSWORD`,
   `PGPASSWORD`) so its connection URLs match, and confirm nothing else still uses
   the old URL. Nothing in the app uses `postgres` after the switch.

7. **Remove the superuser allowances in code** (a separate change, after step 6
   holds for a day): the `postgres` exceptions in `database.py`, `config.py` and
   `migrations/env.py`, the pattern-matched origins in `main.py` and
   `shared/middleware.py`, and the forced `SameSite=None`.

## Rollback

Restore the old `DATABASE_URL`, `APP_DB_USER`, `MIGRATION_*` and `AUTO_MIGRATE`
values (with the new `postgres` password if you changed it) and redeploy. The old database was never modified. Anything written to the
new database after the switch is not in the old one; copy it back by hand if needed.
Once the new setup has held for a week, the old database can be dropped after a
final backup.
