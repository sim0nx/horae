# Host with systemd

Needs Python 3.13 or newer and [uv](https://docs.astral.sh/uv/). As root:

```bash
useradd --system --home-dir /opt/horae --shell /usr/sbin/nologin horae
git clone <repository> /opt/horae
cd /opt/horae
uv sync --frozen --no-dev --extra postgresql
install -d -o horae -g horae -m 0750 data
install -o horae -g horae -m 0600 config.yaml_sample config.yaml
.venv/bin/horae master-key generate
```

`--extra postgresql` installs the PostgreSQL driver (no system library is needed). Leave it out if you stay with SQLite.

Put the printed key into `config.yaml` as `security.master_key`, adapt the host names there, then:

```bash
cp deploy/systemd/horae.service deploy/systemd/horae-prune.* /etc/systemd/system/
systemctl daemon-reload
systemctl enable --now horae horae-prune.timer
runuser -u horae -- .venv/bin/horae create-admin --email admin@example.org --full-name Admin
```

The service listens on the socket `/run/horae/socket`. The user of the [reverse proxy](reverse-proxy.md) must be in the
group `horae` to reach it.

## Update

```bash
cd /opt/horae
git pull
uv sync --frozen --no-dev --extra postgresql
systemctl restart horae
```

The database is migrated when the service starts; a failed migration stops the start. Make a
[backup](../operations.md#backup) before.
