# gateway

Kong Gateway 3.9 open source, DB-less (SAD 6.2, 12.1, ADR-06). Kong only controls entry:
routing, API key and JWT validation, a basic role check, rate limiting, `X-Correlation-Id` and
the `X-Tenant-Id` header (SAD 6.2, 8.2). It holds no business logic.

| File | Purpose |
| --- | --- |
| `kong.yml.tmpl` | Declarative config with `${VAR}` placeholders for the credentials |
| `docker-entrypoint.sh` | Container entrypoint: renders the template, then runs the image entrypoint |
| `render-config.lua` | The renderer (plain LuaJIT; the `kong:3.9.1` image has no `envsubst`) |

Kong OSS 3.9 cannot resolve vault references in `keyauth_credentials.key` or
`jwt_secrets.rsa_public_key`, so the credentials are rendered at container start from the
`GATEWAY_*` variables (`.env.example`) into `KONG_DECLARATIVE_CONFIG`, readable by the `kong`
user only. A missing or empty variable stops the container before Kong starts. Each value is
written as a quoted string; a literal `\n` becomes a newline, so the PEM key fits on one line.

## Behaviour

- **Routes**: the public paths of SAD 11.2 (regex, anchored), each to `http://<name>-svc:8000`.
  Everything else, including `/internal/*` and `/health/*` (SAD 11.3), hits the `not-routed`
  catch-all and answers `404 not-found`. A wrong method on a known path also answers 404.
- **Authentication**: `key-auth` (header `apikey`, hidden from the upstream) on
  `POST /v1/chat/messages`; `jwt` (RS256, `iss` selects the key, `exp` verified, header only) on
  staff, manager and platform-admin paths; either one on `GET /v1/orders/{order_id}`.
- **Global post-function**: removes any client `X-Tenant-Id`, sets it from the consumer
  `custom_id` (API key) or the `restaurant_id` claim (JWT, `AccessTokenClaims` in
  `contracts/openapi/identity.yaml`), and checks the `role` claim against the route tags
  (`role:<role>`, `caller:adapter`, `auth:none`). `manager` is accepted wherever `staff` is.
- **Errors**: gateway-generated 401, 403, 404 and 429 are rewritten to RFC 9457
  `application/problem+json` with `type`, `title`, `status` and `correlation_id` (ADR-16 G6).
  Responses from services pass through untouched.
- **Rate limiting**: 120 requests per minute per consumer, `local` policy; without a consumer
  the client IP is the key.
- **Correlation**: `X-Correlation-Id` is kept when sent, generated (UUID) when absent, passed to
  the service and echoed on the response. `KONG_HEADERS=off` hides `Server`, `Via`, `X-Kong-*`.

## Check the config

```bash
docker run --rm -e KONG_DATABASE=off --env-file .env.example -v "$PWD/gateway:/kong/gateway:ro" \
  --entrypoint sh kong:3.9.1 -c \
  'luajit /kong/gateway/render-config.lua /kong/gateway/kong.yml.tmpl /tmp/kong.yml && kong config parse /tmp/kong.yml'
```
