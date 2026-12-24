"""Coordinators: per-source (Fingrid/FMI) polling + a combined merge coordinator.

Implements the plan's never-go-empty contract:

- ``async_seed_from_store`` loads the persisted snapshot *before* the first
  refresh, so entities are populated even if the network is down at boot.
- On a fetch failure, cached points (if any) are served unchanged — the
  coordinator stays "successful" — and ``UpdateFailed`` is only raised when
  there is truly nothing to serve.
- A reply only counts as a success when it covers the next day. A source can
  answer with an empty list, or with the same old file for days; ``stale`` and
  the repair issue then work as for an outage. A shorter reply never replaces a
  forecast that reaches further.
- ``stale``/``last_successful_fetch`` are tracked independently of HA's
  ``last_update_success``, which is what drives the stale binary_sensor
  (added in a later phase) without flapping entity availability on every
  transient failure.

``CombinedCoordinator`` does no fetching of its own: it listens to its source
coordinator(s) and recomputes a merged view with ``models.merge_forecasts``.
"""

from __future__ import annotations

import logging
from abc import abstractmethod
from collections.abc import Callable
from datetime import datetime, timedelta

from homeassistant.config_entries import ConfigEntry, ConfigSubentry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from . import models
from .const import (
    CONF_API_KEY,
    CONF_HORIZON_HOURS,
    CONF_LOOKBACK_HOURS,
    CONF_STALE_AFTER_HOURS,
    CONF_UPDATE_INTERVAL,
    DEFAULT_HORIZON_HOURS,
    DEFAULT_LOOKBACK_HOURS,
    DEFAULT_STALE_AFTER_HOURS,
    DEFAULT_UPDATE_INTERVAL_MINUTES,
    DOMAIN,
    ISSUE_KEY_REJECTED,
    ISSUE_SOURCE_STALE,
    REJECTED_FETCHES,
    RETENTION_PAST_HOURS,
    STALE_REPAIR_FACTOR,
    USEFUL_HOURS_AHEAD,
)
from .fingrid import FingridApiError, FingridAuthError, async_fetch_fingrid
from .fmi import FmiApiError, async_fetch_fmi
from .models import ForecastPoint
from .persistence import ForecastStore

_LOGGER = logging.getLogger(__name__)


class SourceCoordinator(DataUpdateCoordinator[list[ForecastPoint]]):
    """Base for a single-source (Fingrid/FMI) polling coordinator."""

    source_kind: str
    # Exceptions a subclass's ``_async_fetch`` may raise on a source failure;
    # anything else is a programming error and propagates normally.
    _fetch_errors: tuple[type[Exception], ...] = (TimeoutError,)
    # The ones among them that mean the credentials were refused.
    _auth_errors: tuple[type[Exception], ...] = ()

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry, subentry: ConfigSubentry) -> None:
        data = subentry.data
        interval = data.get(CONF_UPDATE_INTERVAL, DEFAULT_UPDATE_INTERVAL_MINUTES)
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=f"{DOMAIN}_{subentry.subentry_id}",
            update_interval=timedelta(minutes=interval),
        )
        self.subentry = subentry
        self.stale_after_hours: float = data.get(CONF_STALE_AFTER_HOURS, DEFAULT_STALE_AFTER_HOURS)
        self._useful_hours: float = USEFUL_HOURS_AHEAD
        self._points: list[ForecastPoint] = []
        self.last_successful_fetch: datetime | None = None
        self._failures = 0
        self._rejected = 0
        self._store = ForecastStore(hass, subentry.subentry_id)

    @property
    def points(self) -> list[ForecastPoint]:
        """Current cached points — safe to read even before the first refresh."""
        return self._points

    @property
    def stale(self) -> bool:
        """True when there's no successful fetch yet, or it's past the threshold."""
        if self.last_successful_fetch is None:
            return True
        age = dt_util.utcnow() - self.last_successful_fetch
        return age > timedelta(hours=self.stale_after_hours)

    @property
    def failures(self) -> int:
        """Consecutive fetch failures since the last success (diagnostics)."""
        return self._failures

    async def async_seed_from_store(self) -> None:
        """Load the persisted snapshot before the first refresh (best-effort).

        Populates ``points``/``last_successful_fetch`` from the last successful
        run so entities have data even if the very first fetch fails. A missing
        or empty Store file is a normal cold start, not an error.
        """
        snapshot = await self._store.async_load()
        if not snapshot:
            return
        self._points = models.points_from_storage(snapshot.get("points", []))
        raw_fetch = snapshot.get("last_successful_fetch")
        self.last_successful_fetch = dt_util.parse_datetime(raw_fetch) if raw_fetch else None

    @abstractmethod
    async def _async_fetch(self) -> list[ForecastPoint]:
        """Fetch fresh points from the source. Raise one of ``_fetch_errors``."""

    @callback
    def _update_repair_issues(self) -> None:
        """Raise/clear this source's repair issues; at most one of them is open.

        ``source_stale`` comes once a source has gone ``stale_after_hours *
        STALE_REPAIR_FACTOR`` without a successful fetch. A refused key needs an
        action by the user and no waiting, so it has its own.
        """
        rejected = self._rejected >= REJECTED_FETCHES
        threshold = timedelta(hours=self.stale_after_hours * STALE_REPAIR_FACTOR)
        long_stale = self.last_successful_fetch is None or (
            dt_util.utcnow() - self.last_successful_fetch > threshold
        )
        for key, active in (
            (ISSUE_KEY_REJECTED, rejected),
            (ISSUE_SOURCE_STALE, long_stale and self._failures > 0 and not rejected),
        ):
            issue_id = f"{key}_{self.subentry.subentry_id}"
            if active:
                ir.async_create_issue(
                    self.hass,
                    DOMAIN,
                    issue_id,
                    is_fixable=False,
                    severity=ir.IssueSeverity.WARNING,
                    translation_key=key,
                    translation_placeholders={"source": self.subentry.title},
                )
            else:
                ir.async_delete_issue(self.hass, DOMAIN, issue_id)

    async def _async_update_data(self) -> list[ForecastPoint]:
        try:
            fetched = await self._async_fetch()
        except self._fetch_errors as err:
            if isinstance(err, self._auth_errors):
                self._rejected += 1
            self._note_failure(str(err))
            if not self._points:
                raise UpdateFailed(f"{self.source_kind} fetch failed and no cache: {err}") from err
            return self._points

        self._rejected = 0
        now = dt_util.utcnow()
        reach = models.hours_ahead(fetched, now)
        useful = reach >= self._useful_hours
        if useful:
            if self._failures:
                _LOGGER.info("%s delivers a forecast again", self.source_kind)
            self._failures = 0
            self.last_successful_fetch = now
            self._update_repair_issues()
        else:
            self._note_failure(f"the forecast it sent ends {reach:.0f} h from now")
        # An unchanged file is taken over again; a shorter one than we have isn't.
        if useful or (reach and reach >= models.hours_ahead(self._points, now)):
            self._points = models.trim_past(fetched, now, timedelta(hours=RETENTION_PAST_HOURS))
            fetched_at = self.last_successful_fetch
            self._store.async_schedule_save(
                {
                    "points": models.points_to_storage(self._points),
                    "last_successful_fetch": fetched_at.isoformat() if fetched_at else None,
                }
            )
        if not self._points:
            raise UpdateFailed(f"{self.source_kind} sent no forecast and there is no cache")
        return self._points

    @callback
    def _note_failure(self, reason: str) -> None:
        """Count a fetch without a usable forecast, and log only the first in a row."""
        self._failures += 1
        self._update_repair_issues()
        if self._points:
            _LOGGER.log(
                logging.WARNING if self._failures == 1 else logging.DEBUG,
                "No usable forecast from %s (%s); serving the last one, %d value(s)",
                self.source_kind,
                reason,
                len(self._points),
            )


class FingridCoordinator(SourceCoordinator):
    """Polls Fingrid dataset 245 over ``[now - lookback, now + horizon]``."""

    source_kind = "fingrid"
    _fetch_errors = (FingridApiError, TimeoutError)
    _auth_errors = (FingridAuthError,)

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry, subentry: ConfigSubentry) -> None:
        super().__init__(hass, entry, subentry)
        self._api_key: str = subentry.data[CONF_API_KEY]
        self._lookback_hours: float = subentry.data.get(CONF_LOOKBACK_HOURS, DEFAULT_LOOKBACK_HOURS)
        self._horizon_hours: float = subentry.data.get(CONF_HORIZON_HOURS, DEFAULT_HORIZON_HOURS)
        # Somebody who asks for one day only never gets a full day ahead.
        self._useful_hours = min(USEFUL_HOURS_AHEAD, self._horizon_hours / 2)

    async def _async_fetch(self) -> list[ForecastPoint]:
        session = async_get_clientsession(self.hass)
        now = dt_util.utcnow()
        start = now - timedelta(hours=self._lookback_hours)
        end = now + timedelta(hours=self._horizon_hours)
        return await async_fetch_fingrid(session, self._api_key, start=start, end=end)


class FmiCoordinator(SourceCoordinator):
    """Polls the public FMI wind-forecast CDN endpoint."""

    source_kind = "fmi"
    _fetch_errors = (FmiApiError, TimeoutError)

    async def _async_fetch(self) -> list[ForecastPoint]:
        session = async_get_clientsession(self.hass)
        return await async_fetch_fmi(session)


class CombinedCoordinator(DataUpdateCoordinator[list[ForecastPoint]]):
    """Recomputes a merged forecast whenever a source coordinator updates.

    Does no fetching itself (``update_interval=None``); ``start()`` wires up
    listeners on the configured source(s) and does an initial recompute.
    """

    source_kind = "combined"

    def __init__(
        self,
        hass: HomeAssistant,
        entry: ConfigEntry,
        subentry: ConfigSubentry,
        primary: SourceCoordinator,
        secondary: SourceCoordinator | None,
        gap_fill: bool,
    ) -> None:
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=f"{DOMAIN}_{subentry.subentry_id}",
            update_interval=None,
        )
        self.subentry = subentry
        self.primary = primary
        self.secondary = secondary
        self.gap_fill = gap_fill
        self._unsubs: list[Callable[[], None]] = []

    @property
    def points(self) -> list[ForecastPoint]:
        """Current merged points — safe to read even before the first recompute."""
        return self.data or []

    @property
    def last_successful_fetch(self) -> datetime | None:
        """Most recent successful fetch across contributing sources, if any."""
        candidates = [self.primary.last_successful_fetch]
        if self.secondary is not None:
            candidates.append(self.secondary.last_successful_fetch)
        known = [c for c in candidates if c is not None]
        return max(known) if known else None

    @property
    def stale(self) -> bool:
        """Stale only once every contributing source is stale."""
        if self.secondary is None:
            return self.primary.stale
        return self.primary.stale and self.secondary.stale

    @property
    def failures(self) -> int:
        """Sum of contributing sources' failure counts (diagnostics only)."""
        total = self.primary.failures
        if self.secondary is not None:
            total += self.secondary.failures
        return total

    @callback
    def async_recompute(self) -> None:
        """Rebuild the merged view from the current source points."""
        merged = models.merge_forecasts(
            self.primary.points,
            self.secondary.points if self.secondary is not None else [],
            self.gap_fill,
        )
        self.async_set_updated_data(merged)

    @callback
    def start(self) -> list[Callable[[], None]]:
        """Subscribe to source updates and do an initial recompute.

        Returns the unsubscribe callbacks (also stored on ``self`` so
        ``async_shutdown`` cleans them up); the caller (phase-4 ``__init__.py``)
        may additionally wire them into ``entry.async_on_unload``.
        """
        self._unsubs = [self.primary.async_add_listener(self.async_recompute)]
        if self.secondary is not None:
            self._unsubs.append(self.secondary.async_add_listener(self.async_recompute))
        self.async_recompute()
        return list(self._unsubs)

    async def async_shutdown(self) -> None:
        """Unsubscribe from sources, then defer to the base shutdown."""
        for unsub in self._unsubs:
            unsub()
        self._unsubs = []
        await super().async_shutdown()
