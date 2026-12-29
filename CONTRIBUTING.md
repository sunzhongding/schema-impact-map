# Contributing

Thanks for helping. Schema Impact Map is intentionally small and evidence-first.

## Development setup

```bash
python -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"
pytest
schema-impact-map demo --out site
schema-impact-map check --data examples/shop
```

## Good first issues

- a connector that reads MySQL or PostgreSQL `information_schema` directly, without Atlas
- add a MyBatis XML extractor
- improve the map layout for wide tables
- a value-overlap probe: sample values to find undeclared relationships

## Rules

- Keep the demo data synthetic. Never commit real customer or company data.
- Every new relation must carry `confidence`, `method` and evidence.
- Add a test when changing graph orientation or impact semantics.
- `schema-impact-map check` must pass before opening a PR.
- The Atlas reader is pinned to documents Atlas really printed: add to
  `tests/fixtures/atlas` only what `tests/atlas_live.py` captured, never a hand-written
  document.

## Pull requests

1. Fork and create a branch.
2. Add tests and run `pytest`.
3. Update README or docs if behaviour changes.
4. Keep commits focused; describe the evidence model change.

## Releasing

The version lives in `src/schema_impact_map/__init__.py`; `pyproject.toml` reads it from
there and `tests/test_plugin.py` fails if the plugin manifests drift.

```bash
scripts/release.sh --check     # clean main, in sync, version + CHANGELOG notes present
scripts/release.sh --tag       # run tests, create and push v<version>
scripts/release.sh --release   # also open the GitHub release (gh CLI or GITHUB_TOKEN)
```

Pushing the tag publishes: `publish.yml` runs on `v*` tags and uploads through trusted
publishing (OIDC), so no token is stored in the repository. `--release` only adds the GitHub
release notes on top.
