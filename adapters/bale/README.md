# Bale adapter

Channel adapter for the Bale bot (ADR-09). It translates between Bale and the
channel-independent chat contract and holds no business logic.

Iteration 1 scope: package skeleton (`src/bale_adapter/`) only. Long polling, rendering
`quick_replies` as inline buttons and the Compose service block come in Iteration 2
(SAD 9.6, F1-09).

```bash
uv run pytest adapters/bale
```
