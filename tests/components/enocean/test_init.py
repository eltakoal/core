"""Test the EnOcean integration."""

from unittest.mock import Mock, call, patch

from enocean_async import (
    DEVICE_TYPES,
    EURID,
    BaseAddress,
    SenderAddress,
    SerialProtocol,
)
import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.enocean.const import (
    CONF_DEVICE_TYPE_ID,
    CONF_PROTOCOL,
    CONF_SENDER_SLOT,
    DEVICE_TYPE_ROCKER_SWITCH,
    DOMAIN,
    SUBENTRY_TYPE_DEVICE,
)
from homeassistant.config_entries import ConfigEntryState, ConfigSubentryData
from homeassistant.const import CONF_DEVICE, CONF_ID, Platform
from homeassistant.core import HomeAssistant

from .conftest import GATEWAY_EURID


async def test_device_not_connected(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> None:
    """Test that a config entry is not ready if the device is not connected."""
    mock_config_entry.add_to_hass(hass)

    with patch(
        "homeassistant.components.enocean.Gateway.start",
        side_effect=ConnectionError("Device not found"),
    ):
        await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY


async def test_unload_stops_gateway(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, mock_gateway: Mock
) -> None:
    """Test that unloading the config entry stops the gateway."""
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    assert mock_config_entry.state is ConfigEntryState.LOADED

    await hass.config_entries.async_unload(mock_config_entry.entry_id)

    assert mock_config_entry.state is ConfigEntryState.NOT_LOADED
    mock_gateway.stop.assert_awaited_once()


async def test_gateway_is_stopped_when_platform_setup_fails(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, mock_gateway: Mock
) -> None:
    """Test that the serial port is released if the setup fails after the start."""
    mock_config_entry.add_to_hass(hass)

    with patch(
        "homeassistant.config_entries.ConfigEntries.async_forward_entry_setups",
        side_effect=RuntimeError("platform setup failed"),
    ):
        await hass.config_entries.async_setup(mock_config_entry.entry_id)

    assert mock_config_entry.state is ConfigEntryState.SETUP_ERROR
    mock_gateway.start.assert_awaited_once()
    mock_gateway.stop.assert_awaited_once()


@pytest.mark.parametrize(
    ("entry_data", "expected_protocol"),
    [
        pytest.param(
            {CONF_DEVICE: "/dev/ttyUSB0"}, SerialProtocol.ESP3, id="no_protocol_stored"
        ),
        pytest.param(
            {CONF_DEVICE: "/dev/ttyUSB0", CONF_PROTOCOL: "esp3"},
            SerialProtocol.ESP3,
            id="esp3",
        ),
        pytest.param(
            {CONF_DEVICE: "/dev/ttyUSB0", CONF_PROTOCOL: "esp2"},
            SerialProtocol.ESP2,
            id="esp2",
        ),
    ],
)
async def test_gateway_uses_stored_protocol(
    hass: HomeAssistant,
    mock_gateway_class: Mock,
    entry_data: dict[str, str],
    expected_protocol: SerialProtocol,
) -> None:
    """Test that the gateway is created with the protocol stored in the entry."""
    entry = MockConfigEntry(domain=DOMAIN, data=entry_data)
    entry.add_to_hass(hass)

    await hass.config_entries.async_setup(entry.entry_id)

    assert entry.state is ConfigEntryState.LOADED
    mock_gateway_class.assert_called_once_with(
        port="/dev/ttyUSB0", protocol=expected_protocol
    )


async def test_devices_decoded_by_the_library_are_given_to_the_gateway(
    hass: HomeAssistant, mock_gateway: Mock
) -> None:
    """Test that the gateway learns the devices of the entry that have a device type.

    A device that only has sensors from YAML is read by those sensors themselves.
    """
    config_entry = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_DEVICE: "/dev/ttyUSB0"},
        subentries_data=[
            ConfigSubentryData(
                data={CONF_ID: address, **data},
                subentry_type=SUBENTRY_TYPE_DEVICE,
                title=address,
                unique_id=address,
            )
            for address, data in (
                ("DE:AD:BE:01", {CONF_DEVICE_TYPE_ID: DEVICE_TYPE_ROCKER_SWITCH}),
                ("DE:AD:BE:02", {CONF_DEVICE_TYPE_ID: "ELTAKO/FWS81"}),
                ("DE:AD:BE:03", {Platform.SENSOR: {"humidity": {"name": "Attic"}}}),
            )
        ],
    )
    config_entry.add_to_hass(hass)

    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    assert config_entry.state is ConfigEntryState.LOADED
    assert mock_gateway.add_device.call_args_list == [
        call(
            EURID("DE:AD:BE:01"),
            DEVICE_TYPES[DEVICE_TYPE_ROCKER_SWITCH],
            signal_entities=[],
        ),
        call(EURID("DE:AD:BE:02"), DEVICE_TYPES["ELTAKO/FWS81"], signal_entities=[]),
    ]


@pytest.mark.parametrize(
    ("device_type_id", "sender_slot", "sender"),
    [
        pytest.param(
            "ELTAKO/FSR61NP", "5", BaseAddress("FF:80:00:05"), id="slot_of_the_base_id"
        ),
        pytest.param("NODON/SIN-2-1-01", "eurid", GATEWAY_EURID, id="dongle_address"),
        pytest.param("ELTAKO/FUD61NPN", "7", BaseAddress("FF:80:00:07"), id="dimmer"),
    ],
)
async def test_actuators_are_given_to_the_gateway_with_their_sender(
    hass: HomeAssistant,
    mock_gateway: Mock,
    device_type_id: str,
    sender_slot: str,
    sender: SenderAddress,
) -> None:
    """Test that an actuator is sent to from the sender it was added with."""
    config_entry = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_DEVICE: "/dev/ttyUSB0"},
        subentries_data=[
            ConfigSubentryData(
                data={
                    CONF_ID: "DE:AD:BE:EF",
                    CONF_DEVICE_TYPE_ID: device_type_id,
                    CONF_SENDER_SLOT: sender_slot,
                },
                subentry_type=SUBENTRY_TYPE_DEVICE,
                title="Living Room",
                unique_id="DE:AD:BE:EF",
            )
        ],
    )
    config_entry.add_to_hass(hass)

    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    mock_gateway.add_device.assert_called_once_with(
        EURID("DE:AD:BE:EF"),
        DEVICE_TYPES[device_type_id],
        sender=sender,
        signal_entities=[],
    )


async def test_actuator_with_a_sender_the_dongle_does_not_have(
    hass: HomeAssistant, mock_gateway: Mock
) -> None:
    """Test that an actuator is still set up after the dongle was replaced.

    A dongle with the base ID FF:FF:FF:80 has one address less to send from.
    """
    del mock_gateway.sender_slots[BaseAddress("FF:80:00:7F")]
    config_entry = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_DEVICE: "/dev/ttyUSB0"},
        subentries_data=[
            ConfigSubentryData(
                data={
                    CONF_ID: "DE:AD:BE:EF",
                    CONF_DEVICE_TYPE_ID: "ELTAKO/FSR61NP",
                    CONF_SENDER_SLOT: "127",
                },
                subentry_type=SUBENTRY_TYPE_DEVICE,
                title="Living Room",
                unique_id="DE:AD:BE:EF",
            )
        ],
    )
    config_entry.add_to_hass(hass)

    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    assert config_entry.state is ConfigEntryState.LOADED
    mock_gateway.add_device.assert_called_once_with(
        EURID("DE:AD:BE:EF"), DEVICE_TYPES["ELTAKO/FSR61NP"], signal_entities=[]
    )
    assert hass.states.get("switch.living_room") is not None
