"""Session setup of the driver (``driver.py``)."""

from __future__ import annotations

import os
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from driver_fixtures import driver_for


class SessionTests(unittest.TestCase):
    def test_accessibility_bus_follows_the_display_like_libatspi(self):
        driver, _ = driver_for({})
        driver.root = object()
        driver._property = lambda _window, name: (
            SimpleNamespace(value=b"unix:path=/run/user/0/at-spi/bus_1\0")
            if name == "AT_SPI_BUS"
            else None
        )
        with patch.dict(os.environ, {"AT_SPI_BUS_ADDRESS": "unix:path=/explicit"}):
            assert driver._atspi_addresses() == [
                "unix:path=/explicit",
                "unix:path=/run/user/0/at-spi/bus_1",
            ]
        with patch.dict(os.environ, {}, clear=True):
            assert driver._atspi_addresses() == ["unix:path=/run/user/0/at-spi/bus_1"]
