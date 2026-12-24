"""Fixtures for the Home-Assistant-backed tests."""

from __future__ import annotations

import pytest

from custom_components.wind_forecast_fi.const import DOMAIN


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations):
    """Load the custom integration in every HA test."""
    yield


@pytest.fixture(autouse=True)
def no_deprecated_core_use(caplog):
    """Core announces what it will remove only in the log. Here that fails the test."""
    yield
    announced = [
        message
        for phase in ("setup", "call")
        for record in caplog.get_records(phase)
        if DOMAIN in (message := record.getMessage())
        and ("will stop working" in message or "deprecated" in message)
    ]
    assert not announced, announced
