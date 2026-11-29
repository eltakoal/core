"""Tests for the EnOcean sensor platform."""

from typing import Any
from unittest.mock import Mock

from enocean_async import EURID, Observable, Observation
from enocean_async.protocol.erp1.rorg import RORG
from enocean_async.protocol.erp1.telegram import ERP1Telegram
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    mock_restore_cache_with_extra_data,
)

from homeassistant.components.enocean import DOMAIN
from homeassistant.components.enocean.const import (
    CONF_DEVICE_TYPE_ID,
    SUBENTRY_TYPE_DEVICE,
)
from homeassistant.components.sensor import DOMAIN as SENSOR_DOMAIN
from homeassistant.config_entries import ConfigSubentryData
from homeassistant.const import (
    ATTR_DEVICE_CLASS,
    ATTR_UNIT_OF_MEASUREMENT,
    CONF_DEVICE,
    CONF_ID,
    STATE_UNKNOWN,
)
from homeassistant.core import HomeAssistant, State
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.setup import async_setup_component

from . import TelegramReceiver

DEVICE_ADDRESS = "DE:AD:BE:EF"


def _stored_device(**data: Any) -> ConfigSubentryData:
    """Return a device as it is stored in the config entry."""
    return ConfigSubentryData(
        data={CONF_ID: DEVICE_ADDRESS, **data},
        subentry_type=SUBENTRY_TYPE_DEVICE,
        title="Living Room",
        unique_id=DEVICE_ADDRESS,
    )


def _config_entry(*devices: ConfigSubentryData) -> MockConfigEntry:
    """Return a config entry with stored devices."""
    return MockConfigEntry(
        domain=DOMAIN, data={CONF_DEVICE: "/dev/ttyUSB0"}, subentries_data=devices
    )


async def _setup_device(hass: HomeAssistant, device_type_id: str) -> MockConfigEntry:
    """Set up a gateway with a stored device of a type the library decodes."""
    config_entry = _config_entry(
        _stored_device(**{CONF_DEVICE_TYPE_ID: device_type_id})
    )
    config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    return config_entry


async def _observe(
    hass: HomeAssistant, mock_gateway: Mock, entity: str, values: dict[Observable, Any]
) -> None:
    """Let the library report what it observed for an entity of the device."""
    mock_gateway.add_observation_callback.call_args.args[0](
        Observation(device=EURID(DEVICE_ADDRESS), entity=entity, values=values)
    )
    await hass.async_block_till_done()


@pytest.mark.parametrize(
    ("data", "expected_state"),
    [
        pytest.param("0000640c", "100.0", id="current_value"),
        pytest.param("00006408", STATE_UNKNOWN, id="cumulative_value_ignored"),
    ],
)
async def test_power_sensor(
    hass: HomeAssistant,
    receive_telegram: TelegramReceiver,
    data: str,
    expected_state: str,
) -> None:
    """Test that a meter reading telegram updates the power sensor."""
    assert await async_setup_component(
        hass,
        SENSOR_DOMAIN,
        {
            SENSOR_DOMAIN: [
                {
                    "platform": DOMAIN,
                    "id": [0xDE, 0xAD, 0xBE, 0xEF],
                    "name": "meter",
                    "device_class": "powersensor",
                }
            ]
        },
    )
    await hass.async_block_till_done()

    await receive_telegram(
        ERP1Telegram(RORG.RORG_4BS, bytes.fromhex(data), EURID("DE:AD:BE:EF"))
    )

    assert hass.states.get("sensor.power_meter").state == expected_state


@pytest.mark.parametrize(
    ("device_type_id", "observable", "value", "entity_id", "state", "attributes"),
    [
        pytest.param(
            "EEP/A5-02-05",
            Observable.TEMPERATURE,
            21.5,
            "sensor.living_room_temperature",
            "21.5",
            {ATTR_DEVICE_CLASS: "temperature", ATTR_UNIT_OF_MEASUREMENT: "°C"},
            id="temperature",
        ),
        pytest.param(
            "EEP/A5-04-01",
            Observable.HUMIDITY,
            45.2,
            "sensor.living_room_humidity",
            "45.2",
            {ATTR_DEVICE_CLASS: "humidity", ATTR_UNIT_OF_MEASUREMENT: "%"},
            id="humidity",
        ),
        pytest.param(
            "EEP/A5-12-01",
            Observable.POWER,
            100.0,
            "sensor.living_room_power",
            "100.0",
            {ATTR_DEVICE_CLASS: "power", ATTR_UNIT_OF_MEASUREMENT: "W"},
            id="power",
        ),
        pytest.param(
            "EEP/A5-12-01",
            Observable.ENERGY,
            1234.0,
            "sensor.living_room_energy",
            "1234.0",
            {ATTR_DEVICE_CLASS: "energy", ATTR_UNIT_OF_MEASUREMENT: "Wh"},
            id="energy",
        ),
        pytest.param(
            "EEP/F6-10-00",
            Observable.WINDOW_STATE,
            "tilted",
            "sensor.living_room_window_state",
            "tilted",
            {ATTR_DEVICE_CLASS: "enum", "options": ["open", "tilted", "closed"]},
            id="window_handle",
        ),
    ],
)
async def test_sensor_reports_value(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_gateway: Mock,
    device_type_id: str,
    observable: Observable,
    value: float | str,
    entity_id: str,
    state: str,
    attributes: dict[str, Any],
) -> None:
    """Test that a stored device has a sensor that follows what the library observes."""
    await _setup_device(hass, device_type_id)

    assert hass.states.get(entity_id).state == STATE_UNKNOWN
    assert entity_registry.async_get(entity_id).unique_id == (
        f"{DEVICE_ADDRESS}.{observable.value}"
    )

    await _observe(hass, mock_gateway, observable.value, {observable: value})

    sensor = hass.states.get(entity_id)
    assert sensor.state == state
    assert attributes.items() <= sensor.attributes.items()


async def test_room_panel_has_no_sensor_for_its_other_values(
    hass: HomeAssistant, mock_gateway: Mock
) -> None:
    """Test that a room panel shows its temperature and ignores its set point."""
    await _setup_device(hass, "EEP/A5-10-06")
    assert hass.states.async_entity_ids(SENSOR_DOMAIN) == [
        "sensor.living_room_temperature"
    ]

    await _observe(hass, mock_gateway, "set_point", {Observable.SET_POINT: 130.0})
    assert hass.states.get("sensor.living_room_temperature").state == STATE_UNKNOWN

    await _observe(hass, mock_gateway, "temperature", {Observable.TEMPERATURE: 21.8})
    assert hass.states.get("sensor.living_room_temperature").state == "21.8"


@pytest.mark.usefixtures("mock_gateway")
async def test_sensor_device(
    hass: HomeAssistant, device_registry: dr.DeviceRegistry
) -> None:
    """Test that a sensor is a device with what the library knows about its type."""
    config_entry = await _setup_device(hass, "EEP/A5-02-05")
    (subentry_id,) = config_entry.subentries

    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, DEVICE_ADDRESS), config_entry.entry_id
    )

    assert device is not None
    assert device.name == "Living Room"
    assert device.manufacturer is None
    assert device.model == "Temperature sensor, range 0.0°C to 40.0°C"
    assert device.serial_number == DEVICE_ADDRESS
    assert device.config_subentry_id == subentry_id


async def test_sensor_restores_its_value(
    hass: HomeAssistant, mock_gateway: Mock
) -> None:
    """Test that a sensor shows after a restart what it showed before."""
    mock_restore_cache_with_extra_data(
        hass,
        (
            (
                State("sensor.living_room_temperature", "21.5"),
                {"native_value": 21.5, "native_unit_of_measurement": "°C"},
            ),
        ),
    )

    await _setup_device(hass, "EEP/A5-02-05")

    assert hass.states.get("sensor.living_room_temperature").state == "21.5"

    await _observe(hass, mock_gateway, "temperature", {Observable.TEMPERATURE: 19.0})
    assert hass.states.get("sensor.living_room_temperature").state == "19.0"


async def test_sensor_keeps_its_value_when_the_entry_is_reloaded(
    hass: HomeAssistant, mock_gateway: Mock
) -> None:
    """Test that reloading the gateway does not make a sensor forget its value."""
    config_entry = await _setup_device(hass, "EEP/F6-10-00")
    await _observe(
        hass, mock_gateway, "window_state", {Observable.WINDOW_STATE: "open"}
    )

    await hass.config_entries.async_reload(config_entry.entry_id)
    await hass.async_block_till_done()

    assert hass.states.get("sensor.living_room_window_state").state == "open"


async def test_removing_a_device_removes_its_sensors(
    hass: HomeAssistant, entity_registry: er.EntityRegistry, mock_gateway: Mock
) -> None:
    """Test that a removed device goes, and the library stops decoding it."""
    config_entry = await _setup_device(hass, "EEP/A5-04-01")
    assert len(hass.states.async_entity_ids(SENSOR_DOMAIN)) == 2

    (subentry_id,) = config_entry.subentries
    hass.config_entries.async_remove_subentry(config_entry, subentry_id)
    await hass.async_block_till_done()

    assert not hass.states.async_entity_ids(SENSOR_DOMAIN)
    assert not er.async_entries_for_config_entry(entity_registry, config_entry.entry_id)
    mock_gateway.remove_device.assert_called_once_with(EURID(DEVICE_ADDRESS))
    assert mock_gateway.start.call_count == 1
    mock_gateway.stop.assert_not_called()
