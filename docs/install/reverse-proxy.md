# Reverse proxy

horae speaks plain HTTP on a Unix socket or a local port. A reverse proxy adds TLS. Samples: `deploy/nginx.conf`,
`deploy/Caddyfile` and `deploy/apache.conf`.

- **Own host name.** Serve horae at the root of a host name (`https://horae.example.org/`). Clients look for the server at
  `/.well-known/caldav` and `/.well-known/carddav` there; a sub-path is not supported.
- **All methods.** `PROPFIND`, `REPORT`, `MKCALENDAR` and the other WebDAV methods must pass. Do not load a DAV module of
  the proxy for this host.
- **TLS only.** Applications send the password with every request.
- **Client address.** The proxy must set `X-Forwarded-For` and `X-Forwarded-Proto`. horae believes them only from
  `server.trusted_proxies` and on the Unix socket. Sign-in throttling and the audit log use the address.

Set `server.public_url` and `server.allowed_origins` to the external address, and `webauthn.rp_id` and
`webauthn.origins` if security keys are wanted.

## Finding the server by e-mail address

With these DNS records clients find the server from the domain of an e-mail address alone (RFC 6764):

```
_caldavs._tcp.example.org.   SRV 0 1 443 horae.example.org.
_carddavs._tcp.example.org.  SRV 0 1 443 horae.example.org.
_caldavs._tcp.example.org.   TXT "path=/dav/"
_carddavs._tcp.example.org.  TXT "path=/dav/"
```
