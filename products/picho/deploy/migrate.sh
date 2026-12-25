#!/bin/sh
set -eu

: "${POSTGRES_PASSWORD:?POSTGRES_PASSWORD is required}"
: "${PICHO_ORIGIN_DB_PASSWORD:?PICHO_ORIGIN_DB_PASSWORD is required}"
: "${PICHO_MAIL_AUTH_DB_PASSWORD:?PICHO_MAIL_AUTH_DB_PASSWORD is required}"

export PGHOST="${PGHOST:-127.0.0.1}"
export PGPORT="${PGPORT:-5432}"
export PGDATABASE="${PGDATABASE:-picho}"
export PGUSER="${PGUSER:-picho}"
export PGPASSWORD="$POSTGRES_PASSWORD"

migration_dir="${PICHO_MIGRATIONS_DIR:-/migrations}"
set -- "$migration_dir"/[0-9][0-9][0-9]_*.sql
if [ ! -f "$1" ]; then
    echo "No numbered Picho migrations found in $migration_dir" >&2
    exit 1
fi

for migration do
    version=$(basename "$migration")
    checksum=$(sha256sum "$migration" | cut -d ' ' -f 1)
    echo "Checking Picho migration $version"

    psql -X -v ON_ERROR_STOP=1 \
        -v origin_password="$PICHO_ORIGIN_DB_PASSWORD" \
        -v mail_auth_password="$PICHO_MAIL_AUTH_DB_PASSWORD" \
        -v migration_version="$version" \
        -v migration_checksum="$checksum" <<SQL
SELECT pg_advisory_lock(1347177288, 1);
CREATE TABLE IF NOT EXISTS picho_schema_migrations (
    version TEXT PRIMARY KEY,
    checksum CHAR(64) NOT NULL,
    applied_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
SELECT EXISTS (
    SELECT 1 FROM picho_schema_migrations WHERE version = :'migration_version'
) AS already_applied \\gset
SELECT COALESCE((
    SELECT checksum = :'migration_checksum'
      FROM picho_schema_migrations
     WHERE version = :'migration_version'
), TRUE) AS checksum_matches \\gset
\\if :already_applied
    \\if :checksum_matches
        \\echo "Skipping already-applied migration $version"
    \\else
        \\echo "ERROR: checksum changed for applied migration $version"
        \\quit 3
    \\endif
\\else
    BEGIN;
    \\i $migration
    INSERT INTO picho_schema_migrations (version, checksum)
    VALUES (:'migration_version', :'migration_checksum');
    COMMIT;
    \\echo "Applied migration $version"
\\endif
SELECT pg_advisory_unlock(1347177288, 1);
SQL
done

echo "Picho migrations are up to date."
