"""Tests for the EnOcean sensor platform."""

from typing import Any
from unittest.mock import Mock

from enocean_async import DEVICE_TYPES, EURID, Observable, Observation
from enocean_async.protocol.erp1.rorg import RORG
from enocean_async.protocol.erp1.telegram import ERP1Telegram
from enocean_async.semantics.signal import SIGNAL_ENTITIES
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    mock_restore_cache_with_extra_data,
)

from homeassistant.components.binary_sensor import DOMAIN as BINARY_SENSOR_DOMAIN
from homeassistant.components.enocean import DOMAIN
from homeassistant.components.enocean.const import (
    CONF_DEVICE_TYPE_ID,
    CONF_FROM_YAML,
    CONF_SIGNAL_ENTITIES,
    DEVICE_TYPE_ROCKER_SWITCH,
    SUBENTRY_TYPE_DEVICE,
)
from homeassistant.components.sensor import (
    DOMAIN as SENSOR_DOMAIN,
    SensorEntityCapabilityAttribute,
)
from homeassistant.config_entries import ConfigSubentryData
from homeassistant.const import (
    ATTR_DEVICE_CLASS,
    ATTR_UNIT_OF_MEASUREMENT,
    CONF_DEVICE,
    CONF_ID,
    STATE_UNKNOWN,
    EntityCategory,
)
from homeassistant.core import HomeAssistant, State
from homeassistant.helpers import (
    device_registry as dr,
    entity_registry as er,
    issue_registry as ir,
)
from homeassistant.setup import async_setup_component

from . import TelegramReceiver

DEVICE_ID = [0xDE, 0xAD, 0xBE, 0xEF]
DEVICE_ADDRESS = "DE:AD:BE:EF"
TEMPERATURE = {"min_temp": 0, "max_temp": 40, "range_from": 255, "range_to": 0}


def _yaml_config(*sensors: dict[str, Any]) -> dict[str, Any]:
    """Return the YAML configuration of EnOcean sensors that share an ID."""
    return {
        SENSOR_DOMAIN: [
            {"platform": DOMAIN, "id": DEVICE_ID, **sensor} for sensor in sensors
        ]
    }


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
    ("yaml_sensor", "sensor_type", "settings", "entity_id"),
    [
        pytest.param(
            {"device_class": "temperature"},
            "temperature",
            TEMPERATURE,
            "sensor.temperature_living_room",
            id="temperature",
        ),
        pytest.param(
            {"device_class": "temperature", "max_temp": 60, "min_temp": -20},
            "temperature",
            {**TEMPERATURE, "min_temp": -20, "max_temp": 60},
            "sensor.temperature_living_room",
            id="temperature_with_its_own_range",
        ),
        pytest.param(
            {"device_class": "humidity"},
            "humidity",
            {},
            "sensor.humidity_living_room",
            id="humidity",
        ),
        pytest.param({}, "powersensor", {}, "sensor.power_living_room", id="power"),
        pytest.param(
            {"device_class": "windowhandle"},
            "windowhandle",
            {},
            "sensor.windowhandle_living_room",
            id="window_handle",
        ),
    ],
)
async def test_yaml_sensor_is_imported(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    issue_registry: ir.IssueRegistry,
    mock_config_entry: MockConfigEntry,
    mock_gateway: Mock,
    yaml_sensor: dict[str, Any],
    sensor_type: str,
    settings: dict[str, int],
    entity_id: str,
) -> None:
    """Test that a sensor configured in YAML becomes a device of the gateway."""
    mock_config_entry.add_to_hass(hass)

    assert await async_setup_component(
        hass, SENSOR_DOMAIN, _yaml_config({"name": "Living Room", **yaml_sensor})
    )
    await hass.async_block_till_done()

    (subentry,) = mock_config_entry.subentries.values()
    assert subentry.subentry_type == SUBENTRY_TYPE_DEVICE
    assert subentry.title == "Living Room"
    assert subentry.unique_id == DEVICE_ADDRESS
    assert subentry.data == {
        CONF_ID: DEVICE_ADDRESS,
        SENSOR_DOMAIN: {sensor_type: {"name": "Living Room", **settings}},
    }

    assert hass.states.get(entity_id) is not None
    entity = entity_registry.async_get(entity_id)
    assert entity.unique_id == f"3735928559-{sensor_type}"
    assert entity.config_entry_id == mock_config_entry.entry_id
    assert entity.config_subentry_id == subentry.subentry_id

    assert issue_registry.async_get_issue(DOMAIN, "deprecated_yaml_sensor")
    assert len(issue_registry.issues) == 1
    # the sensor reads the telegrams itself; the library does not decode the device
    mock_gateway.add_device.assert_not_called()


@pytest.mark.usefixtures("mock_gateway")
async def test_yaml_sensors_of_one_device_are_stored_together(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> None:
    """Test that the sensors of one device ID end up in one device."""
    mock_config_entry.add_to_hass(hass)

    assert await async_setup_component(
        hass,
        SENSOR_DOMAIN,
        _yaml_config(
            {"name": "Living Room", "device_class": "temperature"},
            {"name": "Living Room", "device_class": "humidity"},
        ),
    )
    await hass.async_block_till_done()

    (subentry,) = mock_config_entry.subentries.values()
    assert subentry.data == {
        CONF_ID: DEVICE_ADDRESS,
        SENSOR_DOMAIN: {
            "temperature": {"name": "Living Room", **TEMPERATURE},
            "humidity": {"name": "Living Room"},
        },
    }
    assert sorted(hass.states.async_entity_ids(SENSOR_DOMAIN)) == [
        "sensor.humidity_living_room",
        "sensor.temperature_living_room",
    ]


@pytest.mark.usefixtures("mock_gateway")
async def test_yaml_sensor_of_a_device_with_a_binary_sensor(
    hass: HomeAssistant, issue_registry: ir.IssueRegistry
) -> None:
    """Test that a YAML sensor is added to the rocker switch with its ID."""
    config_entry = _config_entry(
        _stored_device(
            **{CONF_DEVICE_TYPE_ID: DEVICE_TYPE_ROCKER_SWITCH, CONF_FROM_YAML: True}
        )
    )
    config_entry.add_to_hass(hass)

    assert await async_setup_component(
        hass,
        SENSOR_DOMAIN,
        _yaml_config({"name": "Window", "device_class": "windowhandle"}),
    )
    await hass.async_block_till_done()

    (subentry,) = config_entry.subentries.values()
    assert subentry.data == {
        CONF_ID: DEVICE_ADDRESS,
        CONF_DEVICE_TYPE_ID: DEVICE_TYPE_ROCKER_SWITCH,
        CONF_FROM_YAML: True,
        SENSOR_DOMAIN: {"windowhandle": {"name": "Window"}},
    }
    assert hass.states.async_entity_ids(SENSOR_DOMAIN) == ["sensor.windowhandle_window"]
    assert hass.states.async_entity_ids(BINARY_SENSOR_DOMAIN) == [
        "binary_sensor.living_room"
    ]
    assert {issue_id for _, issue_id in issue_registry.issues} == {
        "deprecated_yaml_sensor"
    }


@pytest.mark.parametrize(
    "yaml_options",
    [
        pytest.param({}, id="without_device_class"),
        pytest.param({"device_class": "window"}, id="with_device_class"),
    ],
)
@pytest.mark.usefixtures("mock_gateway")
async def test_yaml_binary_sensor_of_a_device_with_a_sensor(
    hass: HomeAssistant,
    issue_registry: ir.IssueRegistry,
    yaml_options: dict[str, str],
) -> None:
    """Test that a YAML binary sensor is added to the device with its ID.

    The device keeps its sensor, and the binary sensor keeps its own name.
    """
    stored_sensor = {SENSOR_DOMAIN: {"windowhandle": {"name": "Handle"}}}
    config_entry = _config_entry(_stored_device(**stored_sensor))
    config_entry.add_to_hass(hass)

    assert await async_setup_component(
        hass,
        BINARY_SENSOR_DOMAIN,
        {
            BINARY_SENSOR_DOMAIN: [
                {"platform": DOMAIN, "id": DEVICE_ID, "name": "Window", **yaml_options}
            ]
        },
    )
    await hass.async_block_till_done()

    (subentry,) = config_entry.subentries.values()
    assert subentry.data == {
        CONF_ID: DEVICE_ADDRESS,
        CONF_DEVICE_TYPE_ID: DEVICE_TYPE_ROCKER_SWITCH,
        CONF_FROM_YAML: True,
        "name": "Window",
        **yaml_options,
        **stored_sensor,
    }
    assert hass.states.async_entity_ids(SENSOR_DOMAIN) == ["sensor.windowhandle_handle"]
    assert hass.states.async_entity_ids(BINARY_SENSOR_DOMAIN) == [
        "binary_sensor.window"
    ]
    state = hass.states.get("binary_sensor.window")
    assert state is not None
    assert state.name == "Window"
    assert {issue_id for _, issue_id in issue_registry.issues} == {
        "deprecated_yaml_binary_sensor"
    }


@pytest.mark.parametrize(
    ("yaml_options", "expected_issues"),
    [
        pytest.param({}, {"deprecated_yaml_binary_sensor"}, id="same_settings"),
        pytest.param(
            {"device_class": "window"},
            {
                "deprecated_yaml_import_issue_already_configured_"
                "binary_sensor_DE:AD:BE:EF_window"
            },
            id="other_settings",
        ),
    ],
)
@pytest.mark.usefixtures("mock_gateway")
async def test_yaml_binary_sensor_of_a_device_is_not_imported_again(
    hass: HomeAssistant,
    issue_registry: ir.IssueRegistry,
    yaml_options: dict[str, str],
    expected_issues: set[str],
) -> None:
    """Test that a binary sensor which joined a device is left as it is stored."""
    stored = {
        CONF_DEVICE_TYPE_ID: DEVICE_TYPE_ROCKER_SWITCH,
        CONF_FROM_YAML: True,
        "name": "Window",
        SENSOR_DOMAIN: {"windowhandle": {"name": "Handle"}},
    }
    config_entry = _config_entry(_stored_device(**stored))
    config_entry.add_to_hass(hass)

    assert await async_setup_component(
        hass,
        BINARY_SENSOR_DOMAIN,
        {
            BINARY_SENSOR_DOMAIN: [
                {"platform": DOMAIN, "id": DEVICE_ID, "name": "Window", **yaml_options}
            ]
        },
    )
    await hass.async_block_till_done()

    (subentry,) = config_entry.subentries.values()
    assert subentry.data == {CONF_ID: DEVICE_ADDRESS, **stored}
    assert {issue_id for _, issue_id in issue_registry.issues} == expected_issues


@pytest.mark.usefixtures("mock_gateway")
async def test_yaml_import_keeps_the_existing_sensor(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test that the entity a YAML sensor had before is the one it has afterwards."""
    mock_config_entry.add_to_hass(hass)
    entity_registry.async_get_or_create(
        SENSOR_DOMAIN,
        DOMAIN,
        "3735928559-temperature",
        suggested_object_id="renamed_by_the_user",
    )

    assert await async_setup_component(
        hass,
        SENSOR_DOMAIN,
        _yaml_config({"name": "Living Room", "device_class": "temperature"}),
    )
    await hass.async_block_till_done()

    assert hass.states.async_entity_ids(SENSOR_DOMAIN) == ["sensor.renamed_by_the_user"]
    entity = entity_registry.async_get("sensor.renamed_by_the_user")
    assert entity.config_entry_id == mock_config_entry.entry_id


@pytest.mark.parametrize(
    "yaml_name",
    [
        pytest.param("Living Room", id="same_name"),
        pytest.param("Renamed in YAML", id="another_name"),
    ],
)
@pytest.mark.usefixtures("mock_gateway")
async def test_yaml_sensor_import_is_not_repeated(
    hass: HomeAssistant, issue_registry: ir.IssueRegistry, yaml_name: str
) -> None:
    """Test that a sensor that was imported before is left as it is stored."""
    stored = {"temperature": {"name": "Living Room", **TEMPERATURE}}
    config_entry = _config_entry(_stored_device(**{SENSOR_DOMAIN: stored}))
    config_entry.add_to_hass(hass)

    assert await async_setup_component(
        hass,
        SENSOR_DOMAIN,
        _yaml_config({"name": yaml_name, "device_class": "temperature"}),
    )
    await hass.async_block_till_done()

    (subentry,) = config_entry.subentries.values()
    assert subentry.data == {CONF_ID: DEVICE_ADDRESS, SENSOR_DOMAIN: stored}
    assert hass.states.async_entity_ids(SENSOR_DOMAIN) == [
        "sensor.temperature_living_room"
    ]
    assert {issue_id for _, issue_id in issue_registry.issues} == {
        "deprecated_yaml_sensor"
    }


@pytest.mark.usefixtures("mock_gateway")
async def test_yaml_sensor_with_other_settings_than_stored(
    hass: HomeAssistant, issue_registry: ir.IssueRegistry
) -> None:
    """Test that a YAML sensor does not change the sensor the device already has."""
    stored = {"temperature": {"name": "Living Room", **TEMPERATURE}}
    config_entry = _config_entry(_stored_device(**{SENSOR_DOMAIN: stored}))
    config_entry.add_to_hass(hass)

    assert await async_setup_component(
        hass,
        SENSOR_DOMAIN,
        _yaml_config({"name": "Attic", "device_class": "temperature", "max_temp": 60}),
    )
    await hass.async_block_till_done()

    (subentry,) = config_entry.subentries.values()
    assert subentry.data == {CONF_ID: DEVICE_ADDRESS, SENSOR_DOMAIN: stored}
    (issue,) = issue_registry.issues.values()
    assert issue.issue_id == (
        "deprecated_yaml_import_issue_entity_already_configured_"
        "sensor_DE:AD:BE:EF_temperature_60_0_255_0"
    )
    assert issue.translation_key == (
        "deprecated_yaml_import_issue_entity_already_configured"
    )
    assert issue.translation_placeholders == {
        "platform": "sensor",
        "name": "Attic",
        "id": DEVICE_ADDRESS,
    }


@pytest.mark.parametrize(
    "yaml_sensor",
    [
        pytest.param({"device_class": "nonsense"}, id="unknown_device_class"),
        pytest.param(
            {"device_class": "temperature", "range_from": 100, "range_to": 100},
            id="temperature_with_one_value_for_both_ends",
        ),
    ],
)
@pytest.mark.usefixtures("mock_gateway")
async def test_yaml_sensor_that_never_had_a_value(
    hass: HomeAssistant,
    issue_registry: ir.IssueRegistry,
    mock_config_entry: MockConfigEntry,
    yaml_sensor: dict[str, Any],
) -> None:
    """Test that a YAML sensor which could never have a value is not imported.

    A repair issue asks the user to remove it.
    """
    mock_config_entry.add_to_hass(hass)

    assert await async_setup_component(
        hass, SENSOR_DOMAIN, _yaml_config({"name": "Attic", **yaml_sensor})
    )
    await hass.async_block_till_done()

    assert not mock_config_entry.subentries
    assert not hass.states.async_entity_ids(SENSOR_DOMAIN)
    (issue,) = issue_registry.issues.values()
    assert issue.issue_id == "deprecated_yaml_import_issue_unusable_sensor_DE:AD:BE:EF"
    assert issue.translation_key == "deprecated_yaml_import_issue_unusable"
    assert issue.translation_placeholders == {"platform": "sensor", "name": "Attic"}


@pytest.mark.usefixtures("mock_gateway")
async def test_yaml_sensor_with_an_id_no_device_can_have(
    hass: HomeAssistant,
    issue_registry: ir.IssueRegistry,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test that a YAML sensor with the broadcast address as its ID is not imported."""
    mock_config_entry.add_to_hass(hass)

    assert await async_setup_component(
        hass,
        SENSOR_DOMAIN,
        {
            SENSOR_DOMAIN: [
                {
                    "platform": DOMAIN,
                    "id": [0xFF, 0xFF, 0xFF, 0xFF],
                    "name": "Attic",
                    "device_class": "humidity",
                }
            ]
        },
    )
    await hass.async_block_till_done()

    assert not mock_config_entry.subentries
    assert not hass.states.async_entity_ids(SENSOR_DOMAIN)
    assert {issue_id for _, issue_id in issue_registry.issues} == {
        "deprecated_yaml_import_issue_invalid_id_sensor_FF:FF:FF:FF"
    }


async def test_yaml_sensor_without_gateway(
    hass: HomeAssistant, issue_registry: ir.IssueRegistry
) -> None:
    """Test that a YAML sensor is not imported as long as there is no gateway."""
    assert await async_setup_component(
        hass, SENSOR_DOMAIN, _yaml_config({"name": "x", "device_class": "humidity"})
    )
    await hass.async_block_till_done()

    assert not hass.states.async_entity_ids(SENSOR_DOMAIN)
    assert {issue_id for _, issue_id in issue_registry.issues} == {
        "deprecated_yaml_import_issue_no_gateway_sensor"
    }


@pytest.mark.parametrize(
    ("sensor_type", "settings", "rorg", "data", "expected_state"),
    [
        pytest.param(
            "temperature",
            TEMPERATURE,
            RORG.RORG_4BS,
            "0053740f",
            "21.8",
            id="temperature",
        ),
        pytest.param(
            "temperature",
            {"min_temp": -20, "max_temp": 60, "range_from": 0, "range_to": 250},
            RORG.RORG_4BS,
            "007d7d08",
            "20.0",
            id="temperature_with_its_own_range",
        ),
        pytest.param("humidity", {}, RORG.RORG_4BS, "007d7d08", "50.0", id="humidity"),
        pytest.param("windowhandle", {}, RORG.RORG_RPS, "f0", "closed", id="closed"),
        pytest.param("windowhandle", {}, RORG.RORG_RPS, "e0", "open", id="open"),
        pytest.param("windowhandle", {}, RORG.RORG_RPS, "d0", "tilt", id="tilted"),
    ],
)
async def test_yaml_sensor_of_stored_device(
    hass: HomeAssistant,
    mock_gateway: Mock,
    sensor_type: str,
    settings: dict[str, int],
    rorg: RORG,
    data: str,
    expected_state: str,
) -> None:
    """Test that a stored sensor reads its value from a telegram without any YAML."""
    config_entry = _config_entry(
        _stored_device(**{SENSOR_DOMAIN: {sensor_type: {"name": "x", **settings}}})
    )
    config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    (entity_id,) = hass.states.async_entity_ids(SENSOR_DOMAIN)
    assert hass.states.get(entity_id).state == STATE_UNKNOWN

    mock_gateway.add_erp1_received_callback.call_args.args[0](
        ERP1Telegram(rorg, bytes.fromhex(data), EURID(DEVICE_ADDRESS))
    )
    await hass.async_block_till_done()

    assert hass.states.get(entity_id).state == expected_state


async def test_removing_a_device_removes_its_yaml_sensors(
    hass: HomeAssistant, entity_registry: er.EntityRegistry, mock_gateway: Mock
) -> None:
    """Test that the sensors of a removed device go without reloading the entry."""
    config_entry = _config_entry(
        _stored_device(
            **{SENSOR_DOMAIN: {"humidity": {"name": "x"}, "powersensor": {"name": "x"}}}
        )
    )
    config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    assert len(hass.states.async_entity_ids(SENSOR_DOMAIN)) == 2

    (subentry_id,) = config_entry.subentries
    hass.config_entries.async_remove_subentry(config_entry, subentry_id)
    await hass.async_block_till_done()

    assert not hass.states.async_entity_ids(SENSOR_DOMAIN)
    assert not er.async_entries_for_config_entry(entity_registry, config_entry.entry_id)
    assert mock_gateway.start.call_count == 1
    mock_gateway.stop.assert_not_called()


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


@pytest.mark.parametrize(
    (
        "device_type_id",
        "entity",
        "observable",
        "value",
        "entity_id",
        "state",
        "attributes",
    ),
    [
        pytest.param(
            "EEP/A5-06-01",
            "illumination",
            Observable.ILLUMINATION,
            250.0,
            "sensor.living_room_illuminance",
            "250.0",
            {ATTR_DEVICE_CLASS: "illuminance", ATTR_UNIT_OF_MEASUREMENT: "lx"},
            id="illumination",
        ),
        pytest.param(
            "EEP/A5-07-01",
            "supply_voltage",
            Observable.VOLTAGE,
            3.2,
            "sensor.living_room_supply_voltage",
            "3.2",
            {ATTR_DEVICE_CLASS: "voltage", ATTR_UNIT_OF_MEASUREMENT: "V"},
            id="voltage",
        ),
        pytest.param(
            "EEP/A5-09-04",
            "co2",
            Observable.CO2,
            900.0,
            "sensor.living_room_carbon_dioxide",
            "900.0",
            {ATTR_DEVICE_CLASS: "carbon_dioxide", ATTR_UNIT_OF_MEASUREMENT: "ppm"},
            id="co2",
        ),
        pytest.param(
            "EEP/A5-09-05",
            "tvoc",
            Observable.TVOC,
            120.0,
            "sensor.living_room_volatile_organic_compounds_parts",
            "120.0",
            {
                ATTR_DEVICE_CLASS: "volatile_organic_compounds_parts",
                ATTR_UNIT_OF_MEASUREMENT: "ppb",
            },
            id="tvoc",
        ),
        pytest.param(
            "EEP/A5-09-0C",
            "tvoc_mass",
            Observable.TVOC_MASS,
            300.0,
            "sensor.living_room_volatile_organic_compounds",
            "300.0",
            {
                ATTR_DEVICE_CLASS: "volatile_organic_compounds",
                ATTR_UNIT_OF_MEASUREMENT: "μg/m³",
            },
            id="tvoc_mass",
        ),
        pytest.param(
            "EEP/A5-09-05",
            "voc_index",
            Observable.VOC_INDEX,
            97,
            "sensor.living_room_voc_index",
            "97",
            {"state_class": "measurement"},
            id="voc_index",
        ),
        pytest.param(
            "ELTAKO/FWS61",
            "wind_speed",
            Observable.WIND_SPEED,
            4.5,
            "sensor.living_room_wind_speed",
            "16.2",  # shown in km/h in a metric system
            {ATTR_DEVICE_CLASS: "wind_speed", ATTR_UNIT_OF_MEASUREMENT: "km/h"},
            id="wind_speed",
        ),
    ],
)
async def test_sensor_reports_more_values(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_gateway: Mock,
    device_type_id: str,
    entity: str,
    observable: Observable,
    value: float,
    entity_id: str,
    state: str,
    attributes: dict[str, Any],
) -> None:
    """Test the sensors of the values beyond those the YAML sensors had."""
    await _setup_device(hass, device_type_id)

    assert hass.states.get(entity_id).state == STATE_UNKNOWN
    assert entity_registry.async_get(entity_id).unique_id == (
        f"{DEVICE_ADDRESS}.{entity}"
    )

    await _observe(hass, mock_gateway, entity, {observable: value})

    sensor = hass.states.get(entity_id)
    assert sensor.state == state
    assert attributes.items() <= sensor.attributes.items()


@pytest.mark.parametrize(
    ("device_type_id", "entity_ids"),
    [
        pytest.param(
            "ELTAKO/FFKB",
            [
                "sensor.living_room_battery_voltage",
                "sensor.living_room_energy_storage_voltage",
            ],
            id="two_voltages",
        ),
        pytest.param(
            "ELTAKO/FWS61",
            [
                "sensor.living_room_sun_east_illuminance",
                "sensor.living_room_sun_south_illuminance",
                "sensor.living_room_sun_west_illuminance",
                "sensor.living_room_temperature",
                "sensor.living_room_twilight_illuminance",
                "sensor.living_room_wind_speed",
            ],
            id="four_illuminances",
        ),
    ],
)
@pytest.mark.usefixtures("mock_gateway")
async def test_sensors_of_the_same_kind_have_their_own_names(
    hass: HomeAssistant, device_type_id: str, entity_ids: list[str]
) -> None:
    """Test that values of the same kind on one device are told apart by name."""
    await _setup_device(hass, device_type_id)

    assert sorted(hass.states.async_entity_ids(SENSOR_DOMAIN)) == entity_ids


async def test_sensors_of_the_same_kind_report_their_own_value(
    hass: HomeAssistant, mock_gateway: Mock
) -> None:
    """Test that each of two voltages of a device follows its own entity."""
    await _setup_device(hass, "ELTAKO/FFKB")

    await _observe(hass, mock_gateway, "battery_voltage", {Observable.VOLTAGE: 3.1})

    assert hass.states.get("sensor.living_room_battery_voltage").state == "3.1"
    assert (
        hass.states.get("sensor.living_room_energy_storage_voltage").state
        == STATE_UNKNOWN
    )


@pytest.mark.usefixtures("mock_gateway")
async def test_acceleration_sensors_are_disabled_by_default(
    hass: HomeAssistant, entity_registry: er.EntityRegistry
) -> None:
    """Test that the three axes of a multi sensor exist but are not enabled."""
    await _setup_device(hass, "EEP/D2-14-41")

    for axis in ("x", "y", "z"):
        entry = entity_registry.async_get(f"sensor.living_room_acceleration_{axis}")
        assert entry is not None
        assert entry.disabled_by is er.RegistryEntryDisabler.INTEGRATION
        assert entry.unique_id == f"{DEVICE_ADDRESS}.acceleration_{axis}"
    assert sorted(hass.states.async_entity_ids(SENSOR_DOMAIN)) == [
        "sensor.living_room_humidity",
        "sensor.living_room_illuminance",
        "sensor.living_room_temperature",
    ]


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_acceleration_sensors_report_their_own_axis(
    hass: HomeAssistant, mock_gateway: Mock
) -> None:
    """Test that each enabled axis of a multi sensor follows its own entity."""
    await _setup_device(hass, "EEP/D2-14-41")

    # lying face down, as an Eltako FMS55ESB reported it
    for axis, value in (("x", 0.0), ("y", -0.05), ("z", -0.95)):
        await _observe(
            hass, mock_gateway, f"acceleration_{axis}", {Observable.ACCELERATION: value}
        )

    assert hass.states.get("sensor.living_room_acceleration_x").state == "0.0"
    assert hass.states.get("sensor.living_room_acceleration_y").state == "-0.05"
    z_axis = hass.states.get("sensor.living_room_acceleration_z")
    assert z_axis.state == "-0.95"
    assert z_axis.attributes[ATTR_UNIT_OF_MEASUREMENT] == "g"
    # no long-term statistics, which would take "g" for grams
    assert SensorEntityCapabilityAttribute.STATE_CLASS not in z_axis.attributes


ENERGY_LEVEL = "sensor.living_room_energy_level"


async def _add_entity(
    hass: HomeAssistant,
    mock_gateway: Mock,
    entity: str,
    values: dict[Observable, Any],
    device: str = DEVICE_ADDRESS,
) -> None:
    """Let the library tell that a device got the entity of a reading, with the reading.

    The library emits the reading as an observation right after; these tests leave
    that out, so that the sensor's first value can only come from here.
    """
    mock_gateway.add_device_entity_added_callback.call_args.args[0](
        EURID(device),
        SIGNAL_ENTITIES[entity],
        Observation(device=EURID(device), entity=entity, values=values),
    )
    await hass.async_block_till_done()


@pytest.mark.parametrize(
    ("entity", "values", "entity_id", "state", "attributes"),
    [
        pytest.param(
            "energy_level",
            {Observable.ENERGY_LEVEL: 34.0},
            ENERGY_LEVEL,
            "34.0",
            {
                ATTR_DEVICE_CLASS: "battery",
                ATTR_UNIT_OF_MEASUREMENT: "%",
                SensorEntityCapabilityAttribute.STATE_CLASS: "measurement",
            },
            id="energy_level",
        ),
        pytest.param(
            "backup_battery_level",
            {Observable.BACKUP_BATTERY_LEVEL: 80.0},
            "sensor.living_room_backup_battery",
            "80.0",
            {
                ATTR_DEVICE_CLASS: "battery",
                ATTR_UNIT_OF_MEASUREMENT: "%",
                SensorEntityCapabilityAttribute.STATE_CLASS: "measurement",
            },
            id="backup_battery",
        ),
        pytest.param(
            "harvester_energy",
            {Observable.HARVESTER_ENERGY: "good"},
            "sensor.living_room_energy_harvesting",
            "good",
            {
                ATTR_DEVICE_CLASS: "enum",
                SensorEntityCapabilityAttribute.OPTIONS: [
                    "very_good",
                    "good",
                    "average",
                    "bad",
                    "very_bad",
                ],
            },
            id="harvester",
        ),
    ],
)
async def test_first_report_of_a_reading_adds_its_sensor(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_gateway: Mock,
    entity: str,
    values: dict[Observable, Any],
    entity_id: str,
    state: str,
    attributes: dict[str, Any],
) -> None:
    """Test that a device gets the sensor of a reading, with it, the first time it reports it."""
    config_entry = await _setup_device(hass, "EEP/D2-14-41")
    assert hass.states.get(entity_id) is None

    await _add_entity(hass, mock_gateway, entity, values)

    sensor = hass.states.get(entity_id)
    assert sensor.state == state
    assert attributes.items() <= sensor.attributes.items()
    registry_entry = entity_registry.async_get(entity_id)
    assert registry_entry.unique_id == f"{DEVICE_ADDRESS}.{entity}"
    assert registry_entry.entity_category is EntityCategory.DIAGNOSTIC
    (subentry,) = config_entry.subentries.values()
    assert subentry.data[CONF_SIGNAL_ENTITIES] == [entity]
    assert registry_entry.config_subentry_id == subentry.subentry_id


async def test_first_reading_is_not_replaced_by_a_restored_value(
    hass: HomeAssistant, mock_gateway: Mock
) -> None:
    """Test that a device added again shows its new first reading, not its old one."""
    mock_restore_cache_with_extra_data(
        hass,
        (
            (
                State(ENERGY_LEVEL, "12.0"),
                {"native_value": 12.0, "native_unit_of_measurement": "%"},
            ),
        ),
    )
    await _setup_device(hass, "EEP/D2-14-41")

    await _add_entity(
        hass, mock_gateway, "energy_level", {Observable.ENERGY_LEVEL: 34.0}
    )

    assert hass.states.get(ENERGY_LEVEL).state == "34.0"


async def test_readings_of_a_device_are_stored_together(
    hass: HomeAssistant, mock_gateway: Mock
) -> None:
    """Test that a device keeps the readings it reported, in order and each once."""
    config_entry = _config_entry(
        _stored_device(
            **{
                CONF_DEVICE_TYPE_ID: "EEP/D2-14-41",
                CONF_SIGNAL_ENTITIES: ["harvester_energy"],
            }
        )
    )
    config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    await _add_entity(
        hass, mock_gateway, "energy_level", {Observable.ENERGY_LEVEL: 34.0}
    )
    await _add_entity(
        hass, mock_gateway, "harvester_energy", {Observable.HARVESTER_ENERGY: "good"}
    )

    (subentry,) = config_entry.subentries.values()
    assert subentry.data[CONF_SIGNAL_ENTITIES] == ["energy_level", "harvester_energy"]


async def test_reading_with_a_sensor_does_not_add_another(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_gateway: Mock,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test that a first report for a sensor the device has adds no second one.

    That happens when a device reports a reading the first time while the entry
    is being set up: its sensors then come from what the library knows.
    """
    config_entry = _config_entry(
        _stored_device(
            **{
                CONF_DEVICE_TYPE_ID: "EEP/D2-14-41",
                CONF_SIGNAL_ENTITIES: ["energy_level"],
            }
        )
    )
    config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    await _add_entity(
        hass, mock_gateway, "energy_level", {Observable.ENERGY_LEVEL: 34.0}
    )

    assert [
        entry.entity_id
        for entry in er.async_entries_for_config_entry(
            entity_registry, config_entry.entry_id
        )
        if entry.unique_id == f"{DEVICE_ADDRESS}.energy_level"
    ] == [ENERGY_LEVEL]
    assert "already exists" not in caplog.text


async def test_stored_readings_have_their_sensors_from_the_start(
    hass: HomeAssistant, mock_gateway: Mock
) -> None:
    """Test that a device has the sensors of the readings it reported before."""
    config_entry = _config_entry(
        _stored_device(
            **{
                CONF_DEVICE_TYPE_ID: "EEP/D2-14-41",
                CONF_SIGNAL_ENTITIES: ["energy_level"],
            }
        )
    )
    config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    mock_gateway.add_device.assert_called_once_with(
        EURID(DEVICE_ADDRESS),
        DEVICE_TYPES["EEP/D2-14-41"],
        signal_entities=["energy_level"],
    )
    assert hass.states.get(ENERGY_LEVEL).state == STATE_UNKNOWN

    await _observe(hass, mock_gateway, "energy_level", {Observable.ENERGY_LEVEL: 47.0})

    assert hass.states.get(ENERGY_LEVEL).state == "47.0"


async def test_sensor_of_a_reading_is_kept_when_the_entry_is_reloaded(
    hass: HomeAssistant, mock_gateway: Mock
) -> None:
    """Test that the sensor of a reading is still there, with its value, after a reload."""
    config_entry = await _setup_device(hass, "EEP/D2-14-41")
    await _add_entity(
        hass, mock_gateway, "energy_level", {Observable.ENERGY_LEVEL: 34.0}
    )

    await hass.config_entries.async_reload(config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_gateway.add_device.call_args.kwargs == {
        "signal_entities": ["energy_level"]
    }
    assert hass.states.get(ENERGY_LEVEL).state == "34.0"


async def test_first_report_of_another_device_adds_no_sensor(
    hass: HomeAssistant, mock_gateway: Mock
) -> None:
    """Test that a reading of a device that is not in the entry changes nothing."""
    config_entry = await _setup_device(hass, "EEP/D2-14-41")
    sensors = hass.states.async_entity_ids(SENSOR_DOMAIN)

    await _add_entity(
        hass,
        mock_gateway,
        "energy_level",
        {Observable.ENERGY_LEVEL: 34.0},
        device="DE:AD:BE:01",
    )

    assert hass.states.async_entity_ids(SENSOR_DOMAIN) == sensors
    (subentry,) = config_entry.subentries.values()
    assert CONF_SIGNAL_ENTITIES not in subentry.data


@pytest.mark.parametrize(
    ("device_type_id", "entity_id", "entity_category"),
    [
        pytest.param(
            "EEP/A5-07-01",
            "sensor.living_room_supply_voltage",
            EntityCategory.DIAGNOSTIC,
            id="voltage",
        ),
        pytest.param(
            "EEP/A5-06-01", "sensor.living_room_illuminance", None, id="illumination"
        ),
    ],
)
@pytest.mark.usefixtures("mock_gateway")
async def test_sensor_entity_category(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    device_type_id: str,
    entity_id: str,
    entity_category: EntityCategory | None,
) -> None:
    """Test that a voltage is a diagnostic value, and a measured value is not."""
    await _setup_device(hass, device_type_id)

    assert entity_registry.async_get(entity_id).entity_category == entity_category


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


async def test_yaml_sensor_of_a_device_the_library_decodes(
    hass: HomeAssistant, entity_registry: er.EntityRegistry, mock_gateway: Mock
) -> None:
    """Test that a device can have sensors of the library and a sensor from YAML.

    The YAML sensor joins the device, and all of them go when the device is removed.
    """
    config_entry = _config_entry(
        _stored_device(**{CONF_DEVICE_TYPE_ID: "EEP/A5-04-01"})
    )
    config_entry.add_to_hass(hass)

    assert await async_setup_component(
        hass, SENSOR_DOMAIN, _yaml_config({"name": "Attic", "device_class": "humidity"})
    )
    await hass.async_block_till_done()

    (subentry,) = config_entry.subentries.values()
    assert subentry.data == {
        CONF_ID: DEVICE_ADDRESS,
        CONF_DEVICE_TYPE_ID: "EEP/A5-04-01",
        SENSOR_DOMAIN: {"humidity": {"name": "Attic"}},
    }
    assert sorted(hass.states.async_entity_ids(SENSOR_DOMAIN)) == [
        "sensor.humidity_attic",
        "sensor.living_room_humidity",
        "sensor.living_room_temperature",
    ]

    await hass.config_entries.async_reload(config_entry.entry_id)
    await hass.async_block_till_done()
    assert len(hass.states.async_entity_ids(SENSOR_DOMAIN)) == 3

    hass.config_entries.async_remove_subentry(config_entry, subentry.subentry_id)
    await hass.async_block_till_done()

    assert not hass.states.async_entity_ids(SENSOR_DOMAIN)
    assert not er.async_entries_for_config_entry(entity_registry, config_entry.entry_id)
    mock_gateway.remove_device.assert_called_once_with(EURID(DEVICE_ADDRESS))


@pytest.mark.usefixtures("mock_gateway")
async def test_imported_sensor_restores_its_value(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> None:
    """Test that a sensor shows after its import what it showed as a YAML sensor."""
    mock_config_entry.add_to_hass(hass)
    mock_restore_cache_with_extra_data(
        hass,
        (
            (
                State("sensor.temperature_living_room", "21.5"),
                {"native_value": 21.5, "native_unit_of_measurement": "°C"},
            ),
        ),
    )

    assert await async_setup_component(
        hass,
        SENSOR_DOMAIN,
        _yaml_config({"name": "Living Room", "device_class": "temperature"}),
    )
    await hass.async_block_till_done()

    assert hass.states.get("sensor.temperature_living_room").state == "21.5"
