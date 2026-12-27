# Wind Forecast Finland

`custom_components/wind_forecast_fi` publishes Finland wind-power forecasts
from Fingrid dataset 245 and FMI, plus an optional combined view. Read the
[forecast schema and coordinator contracts](docs/architecture.md) for changes
that affect a source, its stored snapshot or downstream consumers.

## Forecast and availability contracts

- Keep `models.to_attributes` as the one schema builder. Points are ascending
  aware ISO `[start, end)` intervals with values in MW. Convert FMI's GW at
  the parser boundary. Keep forecast lists out of recorder attributes, while
  retaining history for the current MW state. Coordinate schema changes with
  [Load Need Predictor](https://github.com/machadolucas/ha-load-need-predictor),
  whose consumer converts the canonical series to GW.
- Seed sources from Store before refreshing them concurrently. An outage at
  one source must leave the hub and healthy siblings usable. A reply is
  successful only when it reaches the required horizon. A short reply can
  supply data without advancing `last_successful_fetch`. Evaluate forecast
  availability from cached future points and staleness from the last real
  success. The combined view recomputes from sources and has no separate fetch.
- Keep the model and both parsers free of HA imports. Parser tests use aiohttp
  without starting HA. Use [the coordinator tests](tests/ha/test_coordinator.py)
  for cache, freshness and repair behavior. Freeze the clock to match dated
  payloads in any test measuring reach or retention.
- Redact the Fingrid API key in diagnostics, logs and fixtures. Keep
  `strings.json` and `translations/en.json` byte-identical and put clickable
  links in the README.

## Checks

Use the locked development environment (`uv sync --locked`). Find the minimum
supported Core in `hacs.json` and the development Core and test-plugin overrides
in `pyproject.toml`. Run the checks that match the change:

```sh
uv run ruff check .
uv run ruff format --check .
uv run mypy
uv run pytest tests/test_models.py tests/test_fingrid.py tests/test_fmi.py
uv run pytest --cov=custom_components/wind_forecast_fi --cov-fail-under=90
tools/test_core.sh "$(jq -r .homeassistant hacs.json)"
```

[Tests](.github/workflows/test.yaml) runs the locked checks and minimum Core on
pushes and pull requests. The newest Core check runs on Mondays and on manual
dispatch. [Validate](.github/workflows/validate.yaml) runs hassfest and HACS.

## Releases

For a release, update the integration manifest version, `pyproject.toml` and
the local project entry in `uv.lock` together. Update [CHANGELOG.md](CHANGELOG.md),
push the release commit to `origin/main` and check CI for that commit. Check
current releases with `gh release list` and publish `vX.Y.Z` with
`gh release create`. The GitHub release creates the tag HACS sees. See the
[README branding notes](README.md#integration-icon) for bundled artwork.
