"""Fixtures for EnOcean integration tests."""

from collections.abc import Generator, Iterable
from typing import Final
from unittest.mock import Mock, PropertyMock, patch

from enocean_async import (
    EURID,
    BaseAddress,
    DeviceAddress,
    DeviceType,
    Gateway,
    SenderAddress,
)
from enocean_async.gateway import SendResult
from enocean_async.protocol.erp1.telegram import ERP1Telegram
from enocean_async.protocol.esp3.response import ResponseTelegram
import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.enocean.const import DOMAIN
from homeassistant.const import CONF_DEVICE
from homeassistant.core import HomeAssistant

from . import GATEWAY_VERSION_INFO, TelegramReceiver

ENTRY_CONFIG: Final[dict[str, str]] = {
    CONF_DEVICE: "/dev/ttyUSB0",
}

# The addresses of the mocked dongle
GATEWAY_EURID: Final = EURID("05:00:00:01")
GATEWAY_BASE_ID: Final = BaseAddress("FF:80:00:00")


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
    about a device type comes from the library's device catalog.
    """
    gateway = mock_gateway_class.return_value
    devices = Gateway(ENTRY_CONFIG[CONF_DEVICE])  # never started
    # The dongle sends from its own address and from the 128 addresses of its base ID
    senders: dict[SenderAddress, list[DeviceAddress]] = {
        GATEWAY_EURID: [],
        **{BaseAddress(int(GATEWAY_BASE_ID) + offset): [] for offset in range(128)},
    }

    def add_device(
        address: DeviceAddress,
        device_type: DeviceType,
        sender: SenderAddress | None = None,
        signal_entities: Iterable[str] | None = None,
    ) -> None:
        devices.add_device(
            address, device_type, sender, signal_entities=signal_entities
        )
        if sender in senders:
            senders[sender].append(address)

    def remove_device(address: DeviceAddress) -> None:
        devices.remove_device(address)
        for addresses in senders.values():
            if address in addresses:
                addresses.remove(address)

    gateway.add_device.side_effect = add_device
    gateway.remove_device.side_effect = remove_device
    gateway.device_spec.side_effect = devices.device_spec
    type(gateway).device_specs = PropertyMock(side_effect=lambda: devices.device_specs)
    gateway.is_connected = True
    gateway.eurid = GATEWAY_EURID
    gateway.base_id = GATEWAY_BASE_ID
    gateway.sender_slots = senders
    gateway.send_command.return_value = SendResult(ResponseTelegram(), 1.0)

    async def stop() -> None:
        # The next setup starts a new gateway, which has none of these devices
        for address in list(devices.device_specs):
            remove_device(address)

    gateway.stop.side_effect = stop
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
