# Contributing

## Development workflow

1. Branch from `main`.
2. Keep domain logic in `app/core/src/atlas.py` and `when.py`, free of platform imports. Platform code belongs in `entry.py` and the gateway.
3. Add or update unit tests. Every bug in date handling or tool behaviour gets a regression test.
4. Run the full suite locally:
   ```bash
   cd app/core && python -m unittest discover -s tests
   cd atlas-lab && npm test
   ```
5. Open a pull request. CI must pass.

## Conventions

- Python 3.13, type hints, Pydantic models for every tool.
- TypeScript in strict mode.
- Commit messages: imperative mood, one line under 72 characters, with details in the body.
- Test data is synthetic. Never commit real messages, names, tokens or IDs.

## Recording decisions

Significant design changes get a short ADR in `docs/adr/` (context, decision, evidence, consequences).
