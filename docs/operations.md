# Run and maintain Coffee Optimiser

## Local and shared startup

For local development, install the Python project, run `alembic upgrade head`, and start
`coffee api run --host 127.0.0.1 --port 8000`. The root URL serves the guided web app. Use
`GET /health/ready` to confirm that the application can query the database after migration.

For a shared deployment use PostgreSQL 16, a random JWT signing secret of at least 32 bytes,
and HTTPS. Set `APP_ENV=production`. Keep `CORS_ALLOWED_ORIGINS` empty for the bundled,
same-origin UI, or supply the exact HTTPS origins of a separate client. Set
`OPTUNA_SKIP_COMPATIBILITY_CHECK=false` to surface incompatible Optuna schemas before accepting
optimisation traffic. Use the existing PostgreSQL URL for application and Optuna storage and keep
PostgreSQL and Uvicorn on a private network.

The optional Compose overlay deploys an HTTPS gateway. Use Docker Compose 2.24.4 or newer. Set
`DATABASE_URL`, `POSTGRES_PASSWORD`, `JWT_SECRET`, and `COFFEE_TLS_DIR` from protected deployment
configuration. The URL uses the `postgresql+psycopg` driver and the `postgres` host for the included
database. Use the same database, user, and password in PostgreSQL and the URL, percent-encoding URI
characters where needed. The TLS directory must contain `fullchain.pem` and `privkey.pem` for the
public hostname. Mount the key read-only and renew it via your certificate provider. Keep
credential values outside the repository.

```sh
docker compose --env-file /secure/coffee.env \
  -f docker-compose.yml -f deploy/compose.production.yml up -d --build
curl --fail https://coffee.example/health/ready
```

The overlay publishes HTTPS on port 443 and removes the host ports for PostgreSQL and Uvicorn.
For a managed PostgreSQL deployment, run the API container against the managed service and put
it behind your existing HTTPS gateway with equivalent limits. Restrict inbound traffic to the
gateway. The bundled Nginx policy keys limits by peer IP, allows six login and registration
requests per minute with a burst of three, and allows thirty optimisation requests per minute
with a burst of ten. Requests over the limit return HTTP 429. If a trusted load balancer forwards
client addresses, configure Nginx to accept those addresses only from that balancer to avoid
grouping every client under one IP. Multiple independent gateways each apply their own limits.

## CSV journals

Use the trusted local CLI for file paths. Run it on a machine with access to the CSV and the
database, with the same application settings as the API. For example, for the bundled AeroPress
journal and a user ID you manage:

```sh
coffee import csv USER_UUID aeropress.data.csv --method aeropress --variant-id aeropress_standard
coffee export csv USER_UUID ./exports
```

Imports accept ISO dates and times. A date without a timezone is interpreted as UTC. If no
variant is specified, legacy AeroPress records use `aeropress_standard` and legacy pour-over
records use `pourover_default`. Supply an explicit variant for known inverted AeroPress
brews. A `variant_id` column can specify the variant per row. The bundled legacy file
uses older parameter names and has no canonical profile version. Imports retain the raw
grinder setting in its legacy field when it fits that field, and report an error for values
outside the legacy range. They preserve anti-static water, pressing time, and reviewer columns
as metadata. These fields are not used to infer brew-water quantity, other profile values,
or a single taste score. Fix reported rows using known source information and rerun the same
file to import the remaining rows. An unchanged file can be replayed without adding duplicates.
Files may be up to 16 MiB.

The legacy server-path HTTP endpoints are disabled by default and always disabled in
production. Trusted loopback-only development clients may enable `ENABLE_LOCAL_CSV_API=true`
to maintain local compatibility.

## Back up, upgrade, and restore

Coffee and Optuna store their tables in the same PostgreSQL database. Back up the entire
database, including `coffee_alembic_version` and Optuna's `alembic_version`. Keep backups encrypted
and maintain a retention policy appropriate to the deployment. Use authenticated PostgreSQL
service entries or equivalent secret management for the connection settings.

```sh
pg_dump --format=custom --no-owner --no-acl \
  --dbname='service=coffee-production' --file=coffee.dump
pg_restore --exit-on-error --single-transaction --no-owner --no-acl \
  --dbname='service=coffee-restore-empty' coffee.dump
```

Pause writers during the deployment cutover. Restore to an empty database with a separate
service entry. Run `alembic upgrade head` with its `DATABASE_URL`, then start the API privately.
Check readiness, sign in as a test account, and retrieve an existing suggestion and its recipe.
Compare that suggestion's study key, trial number, trial parameters, and score against the source.
Test scoring a fresh suggestion before routing traffic to the restore. Keep the source instance
and backup until verification is complete. If an installed Optuna upgrade requires its own
schema migration, back up first and follow the upgrade instructions for that Optuna release.
Coffee's Alembic command only applies Coffee revisions.

## Feedback recovery

The guided flow may save a brew before its score reaches Optuna. Keep the suggestion ID and
submission payload, including the brew timestamp. Replaying the same submission after database
recovery resumes that operation and returns the existing brew. Use the owned suggestion endpoint
to check the saved status. A different payload returns a conflict. Avoid manually editing trial
tables or creating a fresh suggestion for the same result.

A readiness failure returns HTTP 503 with `database_unavailable`. If Optuna storage cannot
initialise, optimisation requests return HTTP 503 with `optimisation_storage_unavailable`.
Use the `X-Request-ID` header to correlate the response with service logs. Check PostgreSQL
connectivity and both migration ledgers before retrying. Correlate the pending suggestion ID
with any recorded brew or Optuna trial when inspecting the recovered result.
