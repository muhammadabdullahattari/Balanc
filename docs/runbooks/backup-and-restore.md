# Backup and restore

A full recovery needs three things. Losing any one of them loses data.

| What | Where it lives | How it is kept |
|---|---|---|
| PostgreSQL database | managed Postgres (hosted) or the `postgres` compose service | provider backups with point-in-time recovery, plus the logical backup below |
| Evidence files (uploaded receipts and documents) | `EVIDENCE_STORAGE_ROOT` | copied into the same logical backup with `--evidence` |
| Encryption keys: `SESSION_SIGNING_KEY`, `MFA_ENCRYPTION_KEY`, `EVIDENCE_ENCRYPTION_KEY` | the secrets manager | never stored with a backup; without them, MFA secrets, connector tokens and evidence files cannot be read |

## Targets to decide

Recovery point and time objectives are a business decision and are not set yet. A
starting proposal: lose at most 15 minutes of writes (provider point-in-time
recovery) and be back within 4 hours. Record the agreed values here.

## Backup role

Tenant tables force row-level security, so `pg_dump` must run as a role that
bypasses it. Create a dedicated read-only role once, as a superuser:

```sql
CREATE ROLE ledgerpilot_backup LOGIN PASSWORD '<from the secrets manager>' BYPASSRLS;
GRANT CONNECT ON DATABASE ledgerpilot TO ledgerpilot_backup;
GRANT USAGE ON SCHEMA app TO ledgerpilot_backup;
GRANT SELECT ON ALL TABLES IN SCHEMA app TO ledgerpilot_backup;
ALTER DEFAULT PRIVILEGES FOR ROLE <migration role> IN SCHEMA app
  GRANT SELECT ON TABLES TO ledgerpilot_backup;
```

Never use the runtime role (it sees one business at a time) or a superuser for
scheduled backups.

## Daily logical backup

Run from a host that can reach the database, with credentials in the environment:

```sh
BACKUP_DATABASE_URL=postgresql://ledgerpilot_backup:...@host:5432/ledgerpilot \
  python scripts/db_backup.py backup --out /backups --evidence "$EVIDENCE_STORAGE_ROOT"
```

Locally, add `--docker <postgres container>` to use the container's `pg_dump`.
Each run writes a folder with `database.dump`, `evidence.tar.gz` and
`manifest.json` (checksums, migration revision, row counts). Copy the folder to
storage outside the database provider, encrypted at rest, and keep 30 daily and
12 monthly copies unless the retention policy says otherwise.

## Monthly restore drill

Prove the latest backup restores. Use a scratch server, never production:

```sh
RESTORE_ADMIN_URL=postgresql://postgres:...@scratch-host:5432/postgres \
  python scripts/db_backup.py verify --backup /backups/ledgerpilot-<stamp>
```

The tool checks every file against its checksum, restores into a new database,
compares the migration revision and row counts, writes `restore-evidence.json`
and drops the scratch database. Before a release, pass both to the preflight:
`scripts/staging_preflight.py --backup-file <folder>/database.dump --restore-file <folder>/restore-evidence.json`.
A failed drill is an incident: fix the backup before the next release.

## Restoring after an incident

1. Stop writes: scale the API and workers to zero, or turn on maintenance mode.
2. Prefer the provider's point-in-time recovery to just before the incident,
   restored as a new database. Use the logical backup only if that is unavailable.
3. For a logical restore, create the database owned by the migration role, then
   `pg_restore --exit-on-error -d <new database> database.dump` as a superuser.
   Check that `app.alembic_version` matches `manifest.json`.
4. Unpack `evidence.tar.gz` into a new `EVIDENCE_STORAGE_ROOT`.
5. Point `DATABASE_URL`, `MIGRATION_DATABASE_URL` and `EVIDENCE_STORAGE_ROOT` at
   the restored copies, with the same encryption keys as before.
6. Start one API instance and check `/health/ready`, then sign in and open a
   business's trial balance before scaling back up.
7. Record what was lost between the restore point and the incident, and tell the
   affected businesses.
