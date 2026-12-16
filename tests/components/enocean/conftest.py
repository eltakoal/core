"""Fixtures for EnOcean integration tests."""

from collections.abc import Generator
from typing import Any, Final
from unittest.mock import Mock, PropertyMock, patch

from enocean_async import DeviceAddress, DeviceSpec, Gateway
from enocean_async.protocol.erp1.telegram import ERP1Telegram
import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.enocean.const import DOMAIN
from homeassistant.const import CONF_DEVICE
from homeassistant.core import HomeAssistant

from . import GATEWAY_VERSION_INFO, TelegramReceiver

ENTRY_CONFIG: Final[dict[str, str]] = {
    CONF_DEVICE: "/dev/ttyUSB0",
}


@pytest.fixture
def mock_config_entry() -> MockConfigEntry:
    """Return the default mocked config entry."""
    return MockConfigEntry(
        domain=DOMAIN,
        unique_id="device_chip_id",
        data=ENTRY_CONFIG,
    )


@pytest.fixture
def mock_gateway_class() -> Generator[Mock]:
    """Return the mocked EnOcean gateway class."""
    with patch(
        "homeassistant.components.enocean.Gateway", autospec=True
    ) as gateway_class:
        # as an ESP3 module reports itself after the gateway has started
        gateway_class.return_value.version_info = GATEWAY_VERSION_INFO
        yield gateway_class


@pytest.fixture
def mock_gateway(mock_gateway_class: Mock) -> Mock:
    """Return a mocked EnOcean gateway.

    It keeps the devices it is given as the library does, so that what it says
    about a device type comes from the library's device catalog. Each time the
    integration creates its gateway, it starts without devices.
    """
    gateway = mock_gateway_class.return_value
    devices = [Gateway("/dev/null")]  # never started

    def create_gateway(*args: Any, **kwargs: Any) -> Mock:
        devices[0] = Gateway("/dev/null")
        return gateway

    def add_device(*args: Any, **kwargs: Any) -> None:
        devices[0].add_device(*args, **kwargs)

    def remove_device(address: DeviceAddress) -> None:
        devices[0].remove_device(address)

    def device_spec(address: DeviceAddress) -> DeviceSpec | None:
        return devices[0].device_spec(address)

    mock_gateway_class.side_effect = create_gateway
    gateway.add_device.side_effect = add_device
    gateway.remove_device.side_effect = remove_device
    gateway.device_spec.side_effect = device_spec
    type(gateway).device_specs = PropertyMock(
        side_effect=lambda: devices[0].device_specs
    )
    gateway.is_connected = True
    return gateway


@pytest.fixture
def receive_telegram(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, mock_gateway: Mock
) -> TelegramReceiver:
    """Add the config entry and return a function simulating a received telegram.

    As on startup, the entry is set up together with the first EnOcean platform.
    """
    mock_config_entry.add_to_hass(hass)

    async def _receive(telegram: ERP1Telegram) -> None:
        mock_gateway.add_erp1_received_callback.call_args.args[0](telegram)
        await hass.async_block_till_done()

    return _receive
