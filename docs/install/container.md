# Container

The image holds the server and the web interface. Build it from a checkout:

```bash
docker build -t horae .
```

## Try it

```bash
docker volume create horae-data
docker run --rm horae horae master-key generate
```

The second command prints the master key. Keep it: it encrypts the secrets of second factors in the database. Put it in
place of `<key>`:

```bash
docker run -d --name horae -p 127.0.0.1:8000:8000 -v horae-data:/app/data \
  -e HORAE_SECURITY__MASTER_KEY=<key> -e HORAE_SESSION__COOKIE_SECURE=false horae
docker exec horae horae create-admin --email admin@example.org --full-name Admin
```

The last command prints a one-time password for <http://127.0.0.1:8000/>. `cookie_secure=false` is only for this trial
without TLS.

## docker compose

`deploy/container/compose.yaml_sample` runs horae with PostgreSQL. The comments at its top say what to copy and fill in.

## Rootless podman

As a service user, for example `horae`, with lingering enabled (`loginctl enable-linger horae`), from the checkout:

```bash
podman build -t horae .
mkdir -p ~/horae/data ~/.config/containers/systemd ~/.config/systemd/user
install -m 600 deploy/container/horae.env_sample ~/horae/horae.env
podman run --rm localhost/horae horae master-key generate
cp deploy/container/*.container ~/.config/containers/systemd/
cp deploy/systemd/horae-prune.timer ~/.config/systemd/user/
```

Fill in `~/horae/horae.env`, then start it:

```bash
systemctl --user daemon-reload
systemctl --user start horae
systemctl --user enable --now horae-prune.timer
podman exec horae horae create-admin --email admin@example.org --full-name Admin
```

Both variants listen on `127.0.0.1:8000` only. Put a [reverse proxy](reverse-proxy.md) with TLS in front, and set
`HORAE_SERVER__TRUSTED_PROXIES` to the address its connections arrive from.
