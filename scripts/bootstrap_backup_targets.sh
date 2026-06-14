#!/usr/bin/env bash
# Idempotent provisioning of the Collector-2 "Crypto Widget" BACKUP TARGETS.
# Re-running is a no-op. Mutations are confined to THIS reviewed script
# (build-time SoD): the Claude Code PreToolUse hook blocks ad-hoc gcloud
# mutations but allowlists this script.
#
# Provisions the live resources Collector 2 (Backup & Restore Validation,
# CP-9 / A1.x) inspects, plus the known integrity invariant the restore harness
# re-performs against:
#   * a SMALLEST-tier Cloud SQL Postgres instance with automated backups + PITR
#     + retention (Google-managed encryption) — the CP-9(a) "equivalent-alternative"
#     backup posture and the CP-9(1)/(2) sampled-restore source
#   * the application database + a seeded table (the restore harness's row-count/
#     checksum integrity invariant — Coverage Matrix §2 "Restore actually works")
#   * a Compute persistent disk + a daily snapshot-schedule resource policy,
#     attached to the disk (CP-9(a) Compute scheduled-snapshot posture)
#
# sqladmin + compute APIs are assumed already enabled (see scripts/bootstrap_gcp.sh).
# NO service-account keys are downloaded. The Cloud SQL root password is generated
# at runtime, never printed, never committed.
#
# Usage: bash scripts/bootstrap_backup_targets.sh
set -euo pipefail

PROJECT="${AEGIS_PROJECT:-aegis-8472}"
REGION="${AEGIS_REGION:-europe-west1}"
ZONE="${AEGIS_ZONE:-europe-west1-b}"

# Shared constants — the restore harness + the collector depend on these EXACT
# names. Override via env if needed, but the defaults are the contract.
SQL_INSTANCE="${AEGIS_SQL_INSTANCE:-aegis-sql-demo}"
SQL_DB="${AEGIS_SQL_DB:-aegis}"
SEED_TABLE="${AEGIS_SEED_TABLE:-aegis_seed}"
DISK="${AEGIS_DISK:-aegis-disk-demo}"
SNAP_POLICY="${AEGIS_SNAP_POLICY:-aegis-snap-sched}"

echo "[1/4] Cloud SQL Postgres (smallest tier, automated backups + PITR + retention)..."
# Generate the root password at runtime. NEVER printed, NEVER committed.
# For a real system this would be a Secret Manager secret (resolved at runtime
# via attached SA / Workload Identity), not a locally generated string.
ROOTPW="$(openssl rand -base64 24)"
# validate: db-f1-micro is the smallest (shared-core) Cloud SQL tier. Flag
# spellings confirmed current: --backup (enable automated backups),
# --enable-point-in-time-recovery (PITR / WAL archiving for Postgres),
# --retained-backups-count / --retained-transaction-log-days (retention).
# Encryption is Google-managed by default (no --disk-encryption-key flag).
if ! gcloud sql instances describe "$SQL_INSTANCE" --project "$PROJECT" >/dev/null 2>&1; then
  gcloud sql instances create "$SQL_INSTANCE" \
    --project "$PROJECT" \
    --database-version=POSTGRES_15 \
    --tier=db-f1-micro \
    --region="$REGION" \
    --availability-type=zonal \
    --storage-size=10GB \
    --storage-type=SSD \
    --backup \
    --backup-start-time=03:00 \
    --enable-point-in-time-recovery \
    --retained-backups-count=7 \
    --retained-transaction-log-days=7 \
    --root-password="$ROOTPW"
else
  echo "      instance ${SQL_INSTANCE} already exists — skipping create (root password unchanged)."
fi

# CP-6 / CP-9(5) offsite recoverability: store backups in a region SEPARATE from the
# primary (europe-west1). A Cloud SQL backup location may be a region or multi-region;
# the EU multi-region ("eu") is offsite from europe-west1 → offsite_region verdict PASS.
# Idempotent: only patch when the current backup location differs.
BACKUP_LOCATION="${AEGIS_SQL_BACKUP_LOCATION:-eu}"
CUR_LOC="$(gcloud sql instances describe "$SQL_INSTANCE" --project "$PROJECT" \
  --format='value(settings.backupConfiguration.location)' 2>/dev/null || true)"
if [[ "$CUR_LOC" != "$BACKUP_LOCATION" ]]; then
  echo "      setting cross-region backup location -> ${BACKUP_LOCATION} (was: ${CUR_LOC:-unset})..."
  gcloud sql instances patch "$SQL_INSTANCE" --project "$PROJECT" \
    --backup-location="$BACKUP_LOCATION" --quiet
else
  echo "      backup location already ${BACKUP_LOCATION} — skipping patch."
fi

# Known DB password in Secret Manager so the seed + the restore harness's row-count
# integrity check can authenticate as `postgres` on the EXISTING instance (the create-time
# ROOTPW is unknown once the instance exists, which is why seeding/row-count fell back to
# UNVERIFIED → CP-9(2) UNKNOWN). Idempotent: create the secret with a generated value if
# absent, then reset the postgres user's password to the secret value each run. No plaintext
# is printed or committed; the secret is the system of record (PRD §9).
PW_SECRET="${AEGIS_SQL_PW_SECRET:-aegis-sql-postgres-pw}"
gcloud services enable secretmanager.googleapis.com --project "$PROJECT" >/dev/null 2>&1 || true
if ! gcloud secrets describe "$PW_SECRET" --project "$PROJECT" >/dev/null 2>&1; then
  gcloud secrets create "$PW_SECRET" --project "$PROJECT" --replication-policy=automatic >/dev/null
  printf '%s' "$(openssl rand -base64 24)" \
    | gcloud secrets versions add "$PW_SECRET" --project "$PROJECT" --data-file=- >/dev/null
fi
SQL_PW="$(gcloud secrets versions access latest --secret="$PW_SECRET" --project "$PROJECT")"
echo "      resetting postgres password to Secret Manager secret ${PW_SECRET} (idempotent)..."
gcloud sql users set-password postgres --instance="$SQL_INSTANCE" --project "$PROJECT" \
  --password="$SQL_PW" --quiet

echo "[2/4] Application database + seeded integrity-invariant table..."
# Create the database (idempotent: skip if it already exists).
if ! gcloud sql databases describe "$SQL_DB" --instance="$SQL_INSTANCE" --project "$PROJECT" >/dev/null 2>&1; then
  gcloud sql databases create "$SQL_DB" --instance="$SQL_INSTANCE" --project "$PROJECT"
else
  echo "      database ${SQL_DB} already exists — skipping create."
fi

# Seed a few known rows so the restore harness has a deterministic ROW-COUNT
# integrity invariant on a seeded table (Coverage Matrix §2). Connectivity is via
# the Cloud SQL Auth Proxy (IAM-auth, encrypted, NO temporary IP allowlist) — the
# same reliable path the restore harness uses. BEST-EFFORT: a failure warns but
# MUST NOT abort. If the seed is absent, the harness reports the row count as
# UNVERIFIED and cp_9_2_restore returns UNKNOWN (never a synthesized PASS).
SEED_SQL=$(cat <<SQL
CREATE TABLE IF NOT EXISTS ${SEED_TABLE} (id int primary key, v text);
INSERT INTO ${SEED_TABLE} (id, v) VALUES
  (1, 'aegis-seed-alpha'),
  (2, 'aegis-seed-bravo'),
  (3, 'aegis-seed-charlie')
ON CONFLICT (id) DO NOTHING;
SQL
)
PROXY_VERSION="${AEGIS_SQL_PROXY_VERSION:-2.11.0}"
PROXY_BIN="${AEGIS_SQL_PROXY_BIN:-/tmp/cloud-sql-proxy-${PROXY_VERSION}}"
SEED_PORT=5432
PROXY_PID=""
seed_via_proxy() {
  command -v psql >/dev/null 2>&1 || return 3
  command -v curl >/dev/null 2>&1 || return 3
  if [[ ! -x "$PROXY_BIN" ]]; then
    local os arch
    os="$(uname -s | tr '[:upper:]' '[:lower:]')"; arch="$(uname -m)"
    [[ "$arch" == "x86_64" ]] && arch="amd64"; [[ "$arch" == "aarch64" ]] && arch="arm64"
    curl -fsSL -o "$PROXY_BIN" \
      "https://storage.googleapis.com/cloud-sql-connectors/cloud-sql-proxy/v${PROXY_VERSION}/cloud-sql-proxy.${os}.${arch}" \
      && chmod +x "$PROXY_BIN" || return 3
  fi
  local conn
  conn="$(gcloud sql instances describe "$SQL_INSTANCE" --project "$PROJECT" \
            --format='value(connectionName)' 2>/dev/null)"
  [[ -n "$conn" ]] || return 3
  "$PROXY_BIN" --address 127.0.0.1 --port "$SEED_PORT" "$conn" >>/tmp/aegis_sql_proxy.log 2>&1 &
  PROXY_PID="$!"
  for _ in $(seq 1 30); do
    (exec 3<>"/dev/tcp/127.0.0.1/${SEED_PORT}") 2>/dev/null && { exec 3>&- 3<&-; break; }
    sleep 0.5
  done
  PGPASSWORD="$SQL_PW" psql \
    "host=127.0.0.1 port=${SEED_PORT} dbname=${SQL_DB} user=postgres sslmode=disable" \
    -v ON_ERROR_STOP=1 -c "$SEED_SQL" >/dev/null 2>&1
}
if seed_via_proxy; then
  echo "      seeded ${SEED_TABLE} (3 rows, idempotent ON CONFLICT DO NOTHING)."
else
  echo "  ! WARN: could not seed ${SEED_TABLE} via the Cloud SQL Auth Proxy (needs psql +" >&2
  echo "          curl, and the root password on an existing instance). Continuing —" >&2
  echo "          restore harness will report row count UNVERIFIED → CP-9(2) UNKNOWN." >&2
fi
[[ -n "$PROXY_PID" ]] && kill "$PROXY_PID" >/dev/null 2>&1 || true

echo "[3/4] Compute disk + daily snapshot-schedule resource policy (attached)..."
# Persistent disk Collector 2 inspects for CP-9(a) Compute backup posture.
if ! gcloud compute disks describe "$DISK" --zone="$ZONE" --project "$PROJECT" >/dev/null 2>&1; then
  gcloud compute disks create "$DISK" \
    --project "$PROJECT" \
    --zone="$ZONE" \
    --size=10GB \
    --type=pd-standard
else
  echo "      disk ${DISK} already exists — skipping create."
fi

# validate: snapshot-schedule resource policies are REGIONAL (--region), while the
# disk is ZONAL (--zone); the disk's zone must live within the policy's region.
# --on-source-disk-delete=keep-auto-snapshots retains snapshots if the disk is deleted.
if ! gcloud compute resource-policies describe "$SNAP_POLICY" --region="$REGION" --project "$PROJECT" >/dev/null 2>&1; then
  gcloud compute resource-policies create snapshot-schedule "$SNAP_POLICY" \
    --project "$PROJECT" \
    --region="$REGION" \
    --max-retention-days=7 \
    --daily-schedule \
    --start-time=04:00 \
    --on-source-disk-delete=keep-auto-snapshots
else
  echo "      resource policy ${SNAP_POLICY} already exists — skipping create."
fi

# Attach the policy to the disk. add-resource-policies is NOT idempotent (it errors
# if the policy is already attached), so guard on the disk's current resourcePolicies.
if ! gcloud compute disks describe "$DISK" --zone="$ZONE" --project "$PROJECT" \
       --format='value(resourcePolicies)' 2>/dev/null | grep -q "$SNAP_POLICY"; then
  gcloud compute disks add-resource-policies "$DISK" \
    --project "$PROJECT" \
    --zone="$ZONE" \
    --resource-policies="$SNAP_POLICY"
else
  echo "      policy ${SNAP_POLICY} already attached to ${DISK} — skipping attach."
fi

cat <<EOF

== Backup-targets bootstrap complete ==
  Cloud SQL instance : ${SQL_INSTANCE} (POSTGRES_15, db-f1-micro, ${REGION}, zonal)
                       automated backups ON (03:00), PITR ON,
                       retained-backups=7, retained-tx-logs=7d, Google-managed encryption
  Database           : ${SQL_DB}
  Seed table         : ${SEED_TABLE} (restore-harness integrity invariant; best-effort)
  Compute disk       : ${DISK} (10GB pd-standard, ${ZONE})
  Snapshot schedule  : ${SNAP_POLICY} (daily 04:00, max-retention 7d) -> attached to ${DISK}

# COST: this instance bills while RUNNABLE. Stop between rehearsals:
#   gcloud sql instances patch ${SQL_INSTANCE} --activation-policy NEVER
# resume with:
#   gcloud sql instances patch ${SQL_INSTANCE} --activation-policy ALWAYS
EOF
