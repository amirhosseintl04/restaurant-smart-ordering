# End-to-end test (I1-15)

Starts the whole stack (Kong, seven services, PostgreSQL, RabbitMQ) under the throwaway Compose
project `e2e` with the placeholders of `.env.example`, sends one fake order through Kong and
checks Order, Notification (`would_notify` log), Analytics and the `correlation_id` in the logs
(SAD 10.1, 6.1, 13.2). The stack is removed afterwards (`down -v --rmi local`).

```bash
uv run pytest tests/e2e      # needs Docker; first run builds eight images (several minutes)
```

It is not part of the default `uv run pytest` (testpaths are `libs`, `services`, `adapters`).
A free host port is chosen for Kong automatically. Proxy variables are dropped for the Docker
calls and for the HTTP client.
