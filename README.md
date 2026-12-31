# conveyor

An org GitHub App plus an always-on **Django** service that owns the `merge → release → production` pipeline for `the-hcma`.

- **The App** — one org-owned GitHub App (`Conveyor`), installed on selected repos, minting per-run repo-scoped tokens for release-PR creation and CD.
- **The service** — receives GitHub webhooks, keeps a configurable recent window queryable in Postgres, streams every delivery to **Redpanda** for durable long-retention replay, lets other systems **subscribe** by repo + event type (Kafka topics or a cursor **pull API**), and runs **pre-configured actions** on matching events (e.g. `release` published → publish the release + advance production to the new version, behind the existing protected-environment reviewer gate).

## Status

Bootstrapping. See **[the-hcma/conveyor#1](https://github.com/the-hcma/conveyor/issues/1)** for the full design, phases, and milestones. Predecessors: [repository-helpers#607](https://github.com/the-hcma/repository-helpers/issues/607) (the App) and [repository-helpers#374](https://github.com/the-hcma/repository-helpers/issues/374) (webhook wake layer) — both closed and folded in here.

## Architecture (target)

```
GitHub (Conveyor App webhook)
        │  POST /webhooks/github   (X-Hub-Signature-256, X-GitHub-Delivery)
        ▼
  Conveyor (Django)
    ingest → verify HMAC → dedupe delivery id
      ├─► Postgres  "hot" tier   (configurable window)
      └─► Redpanda  gh.<event>   (durable log)
    action engine (Redpanda consumer)  → pre-configured handlers
    pull API   GET /api/events?since=<cursor>
    Django UI  deliveries / subscriptions / action runs
```

## Development

Django + `uv`. Python is pinned in `.python-version`.

```bash
uv sync --group dev                       # venv + deps
cp .env.example .env                      # local config (never commit .env)
CONVEYOR_DEBUG=1 uv run python manage.py migrate
CONVEYOR_DEBUG=1 uv run python manage.py runserver
uv run pytest -m 'not live' -q            # hermetic tests
```

Local CI gate (from a repository-helpers clone):

```bash
"${REPOSITORY_HELPERS_DIR:-$HOME/work/ai/repository-helpers}/scripts/dev/pre-pr-checks"
```

Ground rules for contributors (human or agent) live in **[AGENTS.md](./AGENTS.md)** and **[.cursor/rules/](./.cursor/rules/)** — read both at the start of every session.

## Deploying on a host (systemd)

`scripts/setup-service` installs `conveyor.service` (gunicorn on `127.0.0.1:8010`, behind the host's reverse proxy: nginx on tron, Caddy on the original target host) for this checkout:

```bash
scripts/setup-service --dry-run   # show what it would do; changes nothing
scripts/setup-service             # needs sudo for /etc/systemd/system
```

- It creates `~/conf/conveyor/conveyor.env` (mode 600) once, with the host name and a sqlite path under `~/scratch/conveyor`. It holds no secret.
- The two secrets are **systemd credentials**, encrypted to the host key (`systemd-creds encrypt`) in `/etc/conveyor/<name>.cred` (override with `CRED_DIR`) and decrypted by systemd into `$CREDENTIALS_DIRECTORY` for the service alone, the way clu keeps its App key: they are never in the env file, the environment or a process listing. `secret-key` (Django's `SECRET_KEY`) is generated and stored on the first run. `webhook-secret` is the GitHub App's webhook secret: store it with `scripts/setup-service --set-credential webhook-secret` (the value is asked for without echo, or read from one line of stdin, and goes to `systemd-creds` on a pipe, never in an argument), then run `scripts/setup-service` again. The unit loads only the credentials that exist. A `CONVEYOR_SECRET_KEY=` or `CONVEYOR_WEBHOOK_SECRET=` line in an older env file still works, a credential wins, and the script says when a value is still in the file so that you can move it and delete the line.
- The unit runs `manage.py check` as `ExecStartPre`, with the real credentials, so conveyor.E001 and conveyor.E002 still refuse to start it with no webhook secret or on the insecure development key. A missing `secret-key` credential of an installed unit that loads it is an error, never a silently new key (a new key signs out every session). `CRED_DIR` is made mode 755 and the files mode 600; a directory that someone made private is looked into with `sudo`, and a failing `sudo` stops the script rather than reading as a missing file.
- After `on-deploy` and before the running service is touched, setup runs `scripts/manage check` with the real credentials, so an undecryptable or insecure credential fails there and the old service keeps serving. A lost `webhook-secret` credential of an installed unit is an error, like a lost `secret-key`. `CRED_DIR` is created mode 755 only when absent: an existing directory keeps its mode. Replacing a credential keeps the old file as `<name>.cred.prev-<time>` (root-only, one per replacement), and `--set-credential secret-key` refuses Django's insecure development key, so a bad value never costs the only copy of a good one.
- `scripts/manage ARGS...` runs `manage.py` with the service's env file and credentials in a transient unit (`sudo systemd-run`), for the checked commands that need the secrets, for example `scripts/manage prune_webhooks`.
- While there is no webhook secret (no credential, no env value) the unit is installed but neither enabled nor started: gunicorn, which runs no checks, would otherwise come up after a reboot on an unmigrated database and answer every webhook with 503. `scripts/on-deploy` hands the system checks a throwaway value in place of the two secrets, because only the unit can read the credentials and the deploy commands never use them.
- `scripts/on-deploy` runs `uv sync --frozen --no-dev`, `migrate` and `collectstatic`, handing the env file to `uv --env-file` (it is never sourced).
- The unit runs as the user who runs the script. `CONVEYOR_PORT` (1024 to 65535) and `CONF_DIR` change by running the script again with the variable set; `CONVEYOR_FQDN` (default `conveyor.hcma.info`) and `SCRATCH_DIR` (a directory dedicated to conveyor, made mode 700 on every run because it holds the sqlite database) only choose the first env file's contents, because an existing env file is never rewritten (the script says so when its `CONVEYOR_ALLOWED_HOSTS` misses the host), so edit it by hand.
- `scripts/on-deploy` migrates before the restart swaps the code, so for a short window the old code runs against the new schema. Keep migrations backward compatible with the code that is still serving (add, do not drop or rename, in one release): stopping the unit for every deploy would be webhook downtime, and GitHub redelivers a failed delivery.
- Nothing serves `STATIC_ROOT` yet (gunicorn does not, and whitenoise is not installed), so the admin renders without its CSS until the proxy or whitenoise serves `staticfiles/`.

## License

[MIT](./LICENSE) — Copyright (c) 2026 the-hcma.
