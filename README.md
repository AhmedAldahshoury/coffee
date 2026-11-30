# Coffee Optimiser

A brew journal and recipe optimiser for AeroPress Standard, inverted AeroPress, and V60. Use the web app to choose a coffee, get a recipe, follow timed instructions, and rate what you brewed. The FastAPI backend stores your journal and uses Optuna to suggest the next experiment for your coffee and equipment.

## Run locally

Use Python 3.10 or newer. These commands start the web app and API with SQLite.

```bash
python -m venv .venv
source .venv/bin/activate
pip install -e '.[dev]'
cp .env.example .env
alembic upgrade head
coffee api run --host 127.0.0.1 --port 8000
```

Open `http://127.0.0.1:8000/` for the web app or `/docs` for the API reference. Register a local account, then select a method and add or select a coffee. You can brew without a named coffee or equipment profile.

Open **Account** to edit your display name and photo. Under **Connections**, use the other
person’s registered email to invite them. They can accept from their own **Account** page.
An accepted connection appears for both accounts.

For PostgreSQL 16 with Docker Compose, copy `.env.example` to `.env` and remove the example SQLite `DATABASE_URL` line. Then run `docker compose up --build`. The API uses the same `POSTGRES_USER`, `POSTGRES_PASSWORD`, and `POSTGRES_DB` as the included database, applies migrations, and serves the UI on port 8000. Leave an existing custom `DATABASE_URL` in place if you already use one.

For a Synology NAS, use the [Container Manager setup](docs/synology.md). It includes persistent
PostgreSQL storage and a gateway for DSM's HTTPS reverse proxy.

## Administration

Create or use an existing account, then grant administrator access from the terminal.
For Docker Compose, use the first command. For a direct Python installation, use the
second command in the same environment and directory as your app.

```sh
docker compose exec api coffee user make-admin admin@example.com
coffee user make-admin admin@example.com
```

Reload the page to open **Admin**. Under **Users**, create an account with a temporary
password or share a one-time invitation link. Copy a temporary password when it appears.
The user has 24 hours to sign in and choose their own password before accessing brews.
Use **Reset password** on another user's account to end their sessions and issue a fresh
temporary password.

Signed-in users can open **Account → Change password** and enter their current password
to change it. This signs out their other sessions.

Admins can change roles and deactivate accounts. Deactivation ends the user's sessions
and keeps their historical scores. To have administrators manage new accounts, set
`ALLOW_PUBLIC_REGISTRATION=false` in `.env`. Then
recreate the API container with `docker compose up -d --force-recreate api` or restart
the direct Python process.

Under **Optuna settings**, select a method and edit each parameter's minimum, maximum,
or step. Preview how many successful, rated brews fit the proposed settings. Publishing
creates an active profile version. In-progress suggestions keep their original version,
and new studies can learn from compatible brews from prior versions.

Under **CSV import**, choose a brew owner, select the AeroPress journal, and map
rating columns directly to accounts. Preview the results before
importing. Unmapped scores remain named guest ratings in the owner's history.

Open **Admin → CSV export** to download `brews.csv` with one row per saved
brew across all accounts, including failed and unscored brews. Common recipe settings
have their own columns. Full recipe settings, individual member scores, and guest
ratings are preserved in JSON columns.

## Guided API workflow

All paths below are relative to `/api/v1`. Private endpoints accept `Authorization: Bearer <access_token>`.

### Brew with other members

Members can select accounts with an accepted connection in **Account**. Admins can select
any active account. Select the accounts tasting your coffee
under **Who’s tasting?**. The brewer can include their own account or brew for other people.
Get one recipe, brew one batch, then enter an individual score from 0 to 10 for each selected
person. The brewer sees everyone's scores. Each participant sees the same brew and their own
score under **Shared with you** after signing in.

Optuna uses a separate objective for each selected account. Choose a group again to see its
individual favorites and recipes worth comparing. A recipe appears in the group comparison
if no other eligible logged recipe scored at least as high for everyone and higher for
someone. A participant can ask for a recipe using the shared setup, and their own score
then helps inform personal suggestions for that method, coffee, and equipment.

Use **Log a past brew** to enter a recipe with its original timestamp, notes, and ratings.
It follows the same account-sharing rules. Compatible historical brews are considered
when Optuna next uses that setup.

To import the Inverted AeroPress spreadsheet with one rating column per person, run the
following from the environment that connects to your Coffee database:

```sh
coffee import aeropress-journal host@example.com ./aeropress.data.csv \
  --map 'Taster=taster@example.com' --score-fix '12:Guest=8'
```

This previews the journal with the specified score correction. Omit the correction if all
scores are valid, or specify the relevant CSV record and column. Repeat `--map`
for any connected accounts and for your own account if it has a column. Add `--apply`
to save. Reapplying the same file skips duplicate brews and can link previously unmapped
columns. Unmapped ratings stay in the owner's history.

The importer records 250 g of brewing water and preserves the anti-static water entry,
the original grinder setting, and separate steep and press times. It records failed
brews in history. Only scored, successful recipes within the current profile's ranges
and steps can inform Optuna. The journal has no stir counts, so these observations
contribute their recorded parameters.

For API use, include one or more account UUIDs in `member_ids` on the suggestion request,
then submit `member_scores` as a JSON object keyed by those IDs. Read shared history from
`GET /brews/shared`. Read favorites and group candidates from `GET /analytics/member-recipes`
using a repeated `member_ids` query parameter. Historical entries can go straight to
`POST /brews`, with their original `brewed_at`. Reuse the same `Idempotency-Key` UUID on
an exact retry. Existing guest tastings are still stored under the brewer's account.

### Standard brew workflow

1. Register with `POST /auth/register`, then get an `access_token` from `POST /auth/login`. Both accept JSON such as `{"email":"brewer@example.com","password":"local-example-password"}`.
2. Optionally create or choose a bean with `POST /beans` or `GET /beans`. A new bean needs a `name`. Equipment is optional and uses `/equipment`.
3. Call `POST /optimisation/suggest` with `{"method_id":"aeropress","variant_id":"aeropress_standard"}`. Include the chosen `bean_id` and `equipment_id` if you have them. Keep the returned `id`, `study_key`, `profile_version`, and `suggested_params`.
4. Call `GET /recipes/render` with `method_id`, `variant_id`, `profile_version`, and `params` set to the URL-encoded JSON recipe. The response provides the resolved parameters and steps with timer durations. Partial render inputs use the selected profile's defaults. The `/methods/{method_id}/{variant_id}` endpoint also accepts `profile_version` and exposes names, units, bounds, and step sizes.
5. After brewing, call `POST /optimisation/suggestions/{id}/submit` with the settings you actually used. For example, if the suggestion is AeroPress Standard profile 1 and you used its default recipe, the body is:

   ```json
   {
     "profile_version": 1,
     "parameters": {
       "dose_g": 15,
       "water_g": 230,
       "grind_step": 18,
       "temp_c": 85,
       "steep_s": 60,
       "plunge_s": 25,
       "stir_count": 5
     },
     "brewed_at": "2026-02-20T10:00:00Z",
     "score": 8.2,
     "failed": false,
     "comments": "Sweet with a clean finish."
   }
   ```

   Use the actual brew timestamp. The API returns the linked `brew_id`, `feedback_status`, and, when scored, `credited_trial_number`. An unchanged brew completes the suggestion's original trial. A changed recipe inside the pinned search space credits its actual settings and closes the original trial without a score. A valid brew outside that search space stays in the journal with `ineligible` feedback. An explicitly failed brew uses the configured failed-brew objective when its settings are eligible.
6. A `202` response means the brew was saved and feedback is pending. Retry the **same** submission to reconcile it, including the original timestamp and values. A matching replay returns the same result. A different submission for the same suggestion returns `409`. Use `GET /optimisation/suggestions/{id}` to check an owned suggestion's current state.
7. Retrieve your highest-rated saved recipe via `GET /analytics/best-recipe` with the same method, variant, and optional IDs. Omit IDs for the exact unassigned scope. The response contains `brew`, `repeat_count`, and `score_stddev`. Repeat counts include matching scored brews of the same recipe and profile version. The highest-rated result breaks ties by more recent brew time and then by ID.
8. Request another suggestion with the same context to reuse the study. To rebrew a saved recipe, send its ID as `repeat_brew_id` in the suggestion request. To fix particular settings on the next suggestion, pass a `locked_params` object with values from the selected profile. Use one of these two options per request.

### How suggestions learn from the journal

Studies are scoped to user, method, variant, bean, equipment, and profile version. Publishing a new profile version starts a separate study so different parameter distributions stay separate. Keep previous profile rows available for rendering and replay.

An AeroPress Standard study starts with the profile defaults once. TPE uses random startup suggestions until the study has five completed trials, then uses observed scores to guide sampling. A score of 0–10 reaches the study when you submit feedback or explicitly run warm start. Notes stay in the journal.

Call `POST /optimisation/warm_start` with a study context and optional `limit` to credit compatible, successful, scored historical brews. The response reports scanned, added, and skipped records with reasons. A brew already credited in the study is skipped. Legacy settings remain readable even when they cannot be mapped safely to a versioned recipe.

`GET /optimisation/insights?study_key=...` returns completed trial count and parameter importance when enough informative trials exist.

### Brew history and legacy clients

`GET /brews` retains its list response if pagination is omitted. Add `page` or `page_size` for a paginated result and `include_total=true` to include a count. Filter by `method`, `variant_id`, `bean_id`, `equipment_id`, `brewed_from`, or `brewed_to`. Use the literal `none` for an unassigned bean or equipment in history. Sort by `date` or `score`.

`POST /brews` can log standalone canonical brews. Include explicit method, variant, profile version, full parameters, and brew time. Legacy fields such as `grind_size`, `water_temp`, and `brew_time_sec` remain accepted on the legacy route and are stored with a null profile version. Historical CSV data is kept in its original schema where timing or grinder scales cannot be inferred.

## Local CLI and CSV

Use the CLI for trusted filesystem imports and exports. Find each command's arguments with `--help`.
Replace `USER_UUID` with the ID printed by the user creation command.

```bash
coffee db migrate
coffee user create --email brewer@example.com --password local-example-password
coffee brew list --user-id USER_UUID
coffee import csv USER_UUID ./aeropress.data.csv --method aeropress --variant-id aeropress_standard
coffee export csv USER_UUID ./exports
```

CSV imports assign a legacy variant and deduplicate previously seen rows. Path-based HTTP CSV routes are disabled by default and in production. The CLI remains available to trusted operators.

## Deployment and data

Set `DATABASE_URL`, `APP_ENV=production`, and a strong `JWT_SECRET` for deployment. Configure
allowed origins if using a separate browser origin, and deploy behind TLS and rate limiting.
See the [deployment runbook](docs/operations.md) and [.env.example](.env.example) for configuration.

Coffee uses `coffee_alembic_version` and Optuna uses `alembic_version`. Back up the entire database before migrating so brew data and trials stay together. `alembic upgrade head` adopts a recognised Coffee revision from the older shared table. If you previously created a development SQLite database directly from ORM models, keep that file for export and point Alembic at a fresh file. Downgrades can remove profile version, feedback, actual-parameter, or study metadata introduced in later revisions.

## Checks

```bash
make lint
make test
```

SQLite migration tests run by default. Set `COFFEE_TEST_POSTGRES_URL` to a dedicated PostgreSQL 16 test server and a role that can create temporary databases to run the corresponding PostgreSQL cases. CI supplies this server.
