# Changelog

## 1.0.2 — 2026-12-24

- **An empty reply no longer wipes the forecast.** A fetch now counts as
  successful only when its forecast covers the next day. The *stale* sensor and
  the repair notice therefore also catch a source that still answers but has
  stopped renewing its data.
- A refused Fingrid API key gets its own repair notice after two attempts.
- An outage is logged once, plus one line when the source is back. It used to be
  a warning at every poll.
- The 24-hour average weighs every value by its length, so quarter-hours and
  hours mix correctly in a combined view.
- Both sources are fetched at the same time at startup, so an outage holds up the
  start for half as long.
- Requires Home Assistant 2026.11.

## 1.0.1 — 2026-11-11

- Add a redesigned integration icon with bundled 256 px and 512 px PNGs for
  Home Assistant 2026.3 and newer, plus the high-resolution source artwork.
- Retain legacy artwork and document the local branding locations.
- Enable the HACS brands check now that the integration bundles its icon.
- Keep the existing Home Assistant minimum and runtime behavior unchanged.
