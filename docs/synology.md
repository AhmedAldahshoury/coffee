# Host Coffee Optimiser on Synology

Use DSM with **Container Manager** and Docker Compose v2. The stack runs the Coffee Optimiser
web app, PostgreSQL 16, and an Nginx gateway. The image tags used by the stack are available for
`linux/amd64` and `linux/arm64`. Check that Container Manager is available for your NAS model.
The first build needs access to Docker Hub and PyPI.

## Install the project

1. Copy the full release to a folder such as `/volume1/docker/coffee`. The image
   build uses `pyproject.toml`, `README.md`, `alembic.ini`, and the complete `src/`
   and `docker/` directories. Keep `compose.synology.yml` and `deploy/` beside them
   in the same project folder.
2. Copy `.env.synology.example` to `.env` in the project folder. Generate two different values
   by running `openssl rand -hex 32` twice. Put one in `POSTGRES_PASSWORD` and the other in
   `JWT_SECRET`. Keep the file private and save these values for future updates and restores.
   Change `COFFEE_PORT` if port 8088 is already in use.
3. In **Container Manager → Project → Create**, name the project `coffee`, choose the folder
   above, and select or upload `compose.synology.yml`. Build and start the project. Configure
   the web entry through the DSM reverse proxy below. The API applies database migrations
   before serving requests.

If the GUI cannot find the build context or environment file, enable DSM SSH and run the same
project from the folder. Use the same project name whenever you update it.

```sh
cd /volume1/docker/coffee
sudo docker compose -p coffee -f compose.synology.yml config --quiet
sudo docker compose -p coffee -f compose.synology.yml up -d --build
sudo docker compose -p coffee -f compose.synology.yml ps
curl --fail http://127.0.0.1:8088/health/ready
```

Use the configured port in the health check if you changed it. The expected response is
`{"status":"ready","db":"ok"}`. If DSM provides `docker-compose` as a standalone Compose v2
command, use it in place of `docker compose`.

## Open the app over HTTPS

1. Point a dedicated hostname, such as `coffee.example.com`, at the NAS using your LAN or
   public DNS. Configure access for the people you intend to serve.
2. Open **Control Panel → Login Portal → Advanced → Reverse Proxy** and create a rule.
   For the source, use **HTTPS**, the chosen hostname, and port **443**. For the destination,
   use **HTTP**, hostname **127.0.0.1**, and port **8088** or your configured port.
3. Under **Control Panel → Security → Certificate**, assign a certificate for the hostname
   to the reverse-proxy rule. Open the HTTPS hostname and register your first account.

Use a hostname at the site root because the app routes assets and API traffic from `/`.
PostgreSQL and the API have no published host ports. The Nginx gateway binds to NAS loopback.
Keep its host port blocked from LAN and WAN access in DSM's firewall, and verify access through
HTTPS from another device. The gateway limits authentication and optimisation requests.
Through DSM, clients may share the proxy's rate limit.

For a private test from another computer before configuring a hostname, forward the port over
SSH and open `http://127.0.0.1:8088/` on that computer:

```sh
ssh -L 8088:127.0.0.1:8088 NAS_USER@NAS_HOST
```

## Back up and update

The `postgres_data` named volume persists accounts, brews, recipes, and Optuna history across
container restarts and rebuilds. Before updating the project files, save a PostgreSQL dump
and store a copy outside the NAS.

```sh
cd /volume1/docker/coffee
umask 077
sudo docker compose -p coffee -f compose.synology.yml exec -T postgres \
  pg_dump --format=custom --no-owner --no-acl -U coffee coffee > "coffee-$(date +%F).dump"
```

Update the checkout or copy the release's `src/`, `pyproject.toml`, `README.md`,
`alembic.ini`, and `docker/` into the existing project folder. Keep the Compose project
name, `.env`, and your local Compose and gateway settings. This preserves any LAN address
and DSM reverse-proxy destination you configured. The rebuild installs dependencies
from the new `pyproject.toml`.

```sh
sudo docker compose -p coffee -f compose.synology.yml config --quiet
sudo docker compose -p coffee -f compose.synology.yml up -d --build
sudo docker compose -p coffee -f compose.synology.yml ps
curl --fail http://127.0.0.1:8088/health/ready
```

Use your existing project name and configured port. Wait for readiness, then open the existing
HTTPS hostname and sign in to confirm your account and brew history. Keep the named volume when
stopping or recreating the project. In the GUI, leave any option to delete volumes unchecked.

To test a restore, use a separate project folder, a different name such as `coffee-restore`,
and a different `COFFEE_PORT`. Start only PostgreSQL so the target database is empty.

```sh
sudo docker compose -p coffee-restore -f compose.synology.yml up -d postgres
# Wait for postgres to report healthy in docker compose ps.
sudo docker compose -p coffee-restore -f compose.synology.yml exec -T postgres \
  pg_restore --exit-on-error --single-transaction --no-owner --no-acl -U coffee -d coffee < coffee.dump
sudo docker compose -p coffee-restore -f compose.synology.yml up -d --build
```

Sign in to the restored instance and verify your brew history and scores before switching
the reverse proxy to it. See the [operations runbook](operations.md) for additional checks.

For startup errors, inspect
`sudo docker compose -p coffee -f compose.synology.yml logs --tail 100 postgres api gateway`.
