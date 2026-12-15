# Preview proxy

Internal reverse proxy for development previews at `https://<name>.preview.lucasgiancola.io`.

Public TLS stops at the primary Caddy instance (`/opt/stacks/caddy_root`). That instance forwards `*.preview.lucasgiancola.io` to `preview-caddy` on the Docker `web` network. `preview-caddy` listens on port 80 inside Docker only, with automatic HTTPS disabled, and loads one file per preview from `previews/`.

Nothing in this stack is published on the host. Adding or removing a file does not require an image rebuild: the directory is bind-mounted. `preview-caddy` reloads itself within about a second of a `previews/*.caddy` file appearing or disappearing.

From a project checkout, `preview up` / `preview down` (`~/dev/preview-cli`) starts a container that writes and removes its own route file. The manual steps below do the same thing without that command.

## Register a preview

1. Attach the dev server to the external Docker network `preview`.
2. Create `previews/<hostname>.caddy`. The filename must be the full hostname:

```caddyfile
http://app.preview.lucasgiancola.io {
	import preview_upstream app:3000
}
```

The `http://` scheme is required. It pins the route to port 80, which is where forwarded requests arrive. A bare hostname makes this Caddy bind port 443 inside the container, and the primary proxy never sends traffic there.

`import preview_upstream` keeps the original `Host`, tells the dev server the client scheme is `https`, and disables response buffering so WebSocket and hot-reload streams are flushed immediately. Caddy proxies WebSocket upgrades itself; do not set `Connection` or `Upgrade` with `header_up`.

3. Validate, then reload, if the built-in reloader is not running. A bad file is rejected and the running config stays in place:

```bash
docker exec preview-caddy caddy validate --config /srv/preview-manager/Caddyfile --adapter caddyfile
docker exec preview-caddy caddy reload --config /srv/preview-manager/Caddyfile --adapter caddyfile
```

The certificate check reads the file directly. The route is picked up by the reloader, or by the reload command above.

Example dev-server attachment:

```yaml
services:
  app:
    networks:
      - default
      - preview

networks:
  preview:
    external: true
    name: preview
```

The upstream address is the container name (or network alias) and the port the dev server listens on, for example `app:3000`.

## Unregister a preview

```bash
rm previews/app.preview.lucasgiancola.io.caddy
docker exec preview-caddy caddy validate --config /srv/preview-manager/Caddyfile --adapter caddyfile
docker exec preview-caddy caddy reload --config /srv/preview-manager/Caddyfile --adapter caddyfile
```

Leave `previews/_placeholder.caddy` in place. It is not a route. It only keeps the import glob non-empty, which Caddy requires.

After removal, that hostname is no longer routed. A certificate already issued can still complete TLS until it expires; the request then gets `404 No preview configured`. New issuance is refused while the file is gone. Once the certificate is gone, the handshake fails.

## Validate and reload

Validate the internal config:

```bash
docker exec preview-caddy caddy validate --config /srv/preview-manager/Caddyfile --adapter caddyfile
```

Validate the primary config after editing `/opt/stacks/caddy_root/Caddyfile`:

```bash
docker run --rm \
  -v /opt/stacks/caddy_root/Caddyfile:/etc/caddy/Caddyfile:ro \
  caddy:2 caddy validate --config /etc/caddy/Caddyfile --adapter caddyfile
```

Apply the primary config without dropping existing connections:

```bash
docker exec caddy_root caddy reload --config /etc/caddy/Caddyfile --adapter caddyfile
```

`caddy reload` is graceful: in-flight requests finish on the old config, and new requests use the new one. Restart the container only if the admin listener is unreachable.

The primary `Caddyfile` is mounted as a single file. Replacing that file (an atomic save) leaves the running container attached to the previous file. Confirm an edit is visible with `docker exec caddy_root grep preview /etc/caddy/Caddyfile` before reloading. If it is not, recreate `caddy_root` so Docker mounts the new file. Preview files do not have this problem: `previews/` is a directory mount, so add and remove are visible to the next reload without recreating `preview-caddy`.

Start or stop the proxy itself with:

```bash
docker compose -f /opt/stacks/preview-manager/docker-compose.yml up -d
docker compose -f /opt/stacks/preview-manager/docker-compose.yml stop
```

## DNS and TLS

`*.preview.lucasgiancola.io` already CNAMEs to `home.lucasgiancola.io` (`184.146.227.116`, this machine) and is not proxied through Cloudflare. Leave that record as DNS-only. HTTP-01 and TLS-ALPN must reach this host on ports 80 and 443. No Cloudflare API token or custom Caddy build is required.

The primary instance issues a normal single-name Let's Encrypt certificate on the first HTTPS request for a hostname, and only when `previews/<hostname>.caddy` exists. It does not obtain a wildcard certificate. Let's Encrypt allows 50 certificates per registered domain per week, so avoid creating many new preview names in one week.

Dev servers that check the `Host` header (Vite, webpack, Next.js) must allow `*.preview.lucasgiancola.io`. The proxy preserves that hostname and sends `X-Forwarded-Proto: https`.
