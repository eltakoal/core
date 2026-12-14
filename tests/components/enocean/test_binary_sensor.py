"""Tests for the EnOcean binary sensor platform."""

import logging
from types import MappingProxyType
from typing import Any
from unittest.mock import Mock, patch

from enocean_async import EURID, Observable, Observation, ObservationSource
from enocean_async.protocol.erp1.rorg import RORG
from enocean_async.protocol.erp1.telegram import ERP1Telegram
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_capture_events,
    mock_restore_cache,
)

from homeassistant.components.binary_sensor import DOMAIN as BINARY_SENSOR_DOMAIN
from homeassistant.components.enocean import DOMAIN
from homeassistant.components.enocean.const import (
    CONF_DEVICE_TYPE_ID,
    CONF_FROM_YAML,
    DEVICE_TYPE_ROCKER_SWITCH,
    SUBENTRY_TYPE_DEVICE,
)
from homeassistant.components.sensor import DOMAIN as SENSOR_DOMAIN
from homeassistant.config_entries import (
    SOURCE_IGNORE,
    ConfigSubentry,
    ConfigSubentryData,
)
from homeassistant.const import (
    ATTR_DEVICE_CLASS,
    ATTR_FRIENDLY_NAME,
    CONF_DEVICE,
    CONF_DEVICE_CLASS,
    CONF_ID,
    CONF_NAME,
    STATE_OFF,
    STATE_ON,
    STATE_UNAVAILABLE,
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
LEGACY_UNIQUE_ID = "3735928559-None"


def _yaml_config(**options: Any) -> dict[str, Any]:
    """Return the YAML configuration of one EnOcean binary sensor."""
    return {
        BINARY_SENSOR_DOMAIN: [
            {"platform": DOMAIN, "id": DEVICE_ID, "name": "button", **options}
        ]
    }


def _stored_device(
    device_type_id: str, title: str = "button", *, from_yaml: bool = True
) -> ConfigSubentryData:
    """Return a device as it is stored in the config entry.

    A rocker switch is marked as imported from YAML, unless it was added in the UI.
    """
    data: dict[str, Any] = {
        CONF_ID: DEVICE_ADDRESS,
        CONF_DEVICE_TYPE_ID: device_type_id,
    }
    if device_type_id == DEVICE_TYPE_ROCKER_SWITCH and from_yaml:
        data[CONF_FROM_YAML] = True
    return ConfigSubentryData(
        data=data,
        subentry_type=SUBENTRY_TYPE_DEVICE,
        title=title,
        unique_id=DEVICE_ADDRESS,
    )


def _name(hass: HomeAssistant, entity_id: str) -> str:
    """Return the name an entity is shown with."""
    state = hass.states.get(entity_id)
    assert state is not None
    return state.name


def _config_entry(*devices: ConfigSubentryData) -> MockConfigEntry:
    """Return a config entry with stored devices."""
    return MockConfigEntry(
        domain=DOMAIN, data={CONF_DEVICE: "/dev/ttyUSB0"}, subentries_data=devices
    )


@pytest.mark.parametrize(
    ("data", "status", "expected"),
    [
        pytest.param(
            b"\x70", 0x30, {"pushed": 1, "which": 0, "onoff": 0}, id="pressed"
        ),
        pytest.param(
            b"\x10", 0x30, {"pushed": 1, "which": 1, "onoff": 1}, id="other_button"
        ),
        pytest.param(
            b"\x00", 0x20, {"pushed": 0, "which": -1, "onoff": -1}, id="released"
        ),
    ],
)
async def test_button_event(
    hass: HomeAssistant,
    receive_telegram: TelegramReceiver,
    data: bytes,
    status: int,
    expected: dict[str, int],
) -> None:
    """Test that a rocker switch telegram fires a button event."""
    assert await async_setup_component(
        hass,
        BINARY_SENSOR_DOMAIN,
        {
            BINARY_SENSOR_DOMAIN: [
                {"platform": DOMAIN, "id": DEVICE_ID, "name": "button"}
            ]
        },
    )
    await hass.async_block_till_done()
    events = async_capture_events(hass, "button_pressed")

    await receive_telegram(
        ERP1Telegram(RORG.RORG_RPS, data, EURID("DE:AD:BE:EF"), status)
    )

    assert len(events) == 1
    assert events[0].data == {"id": DEVICE_ID, **expected}


@pytest.mark.parametrize(
    ("yaml_options", "expected_unique_id"),
    [
        pytest.param({}, LEGACY_UNIQUE_ID, id="without_device_class"),
        pytest.param(
            {"device_class": "door"}, "3735928559-door", id="with_device_class"
        ),
    ],
)
@pytest.mark.usefixtures("mock_gateway")
async def test_yaml_binary_sensor_is_imported(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    issue_registry: ir.IssueRegistry,
    mock_config_entry: MockConfigEntry,
    yaml_options: dict[str, str],
    expected_unique_id: str,
) -> None:
    """Test that a YAML binary sensor becomes a device of the config entry."""
    mock_config_entry.add_to_hass(hass)

    assert await async_setup_component(
        hass, BINARY_SENSOR_DOMAIN, _yaml_config(**yaml_options)
    )
    await hass.async_block_till_done()

    (subentry,) = mock_config_entry.subentries.values()
    assert subentry.subentry_type == SUBENTRY_TYPE_DEVICE
    assert subentry.title == "button"
    assert subentry.unique_id == DEVICE_ADDRESS
    assert subentry.data == {
        CONF_ID: DEVICE_ADDRESS,
        CONF_DEVICE_TYPE_ID: DEVICE_TYPE_ROCKER_SWITCH,
        CONF_FROM_YAML: True,
        **yaml_options,
    }

    entity = entity_registry.async_get("binary_sensor.button")
    assert entity is not None
    assert entity.unique_id == expected_unique_id
    assert entity.config_entry_id == mock_config_entry.entry_id
    assert entity.config_subentry_id == subentry.subentry_id
    state = hass.states.get("binary_sensor.button")
    assert state is not None
    assert state.attributes.get(ATTR_DEVICE_CLASS) == yaml_options.get("device_class")

    assert issue_registry.async_get_issue(DOMAIN, "deprecated_yaml_binary_sensor")


@pytest.mark.usefixtures("mock_gateway")
async def test_yaml_import_keeps_the_existing_entity(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test that the entity of a YAML binary sensor keeps its entity ID."""
    entity_registry.async_get_or_create(
        BINARY_SENSOR_DOMAIN,
        DOMAIN,
        LEGACY_UNIQUE_ID,
        suggested_object_id="hallway_switch",
    )
    mock_config_entry.add_to_hass(hass)

    assert await async_setup_component(hass, BINARY_SENSOR_DOMAIN, _yaml_config())
    await hass.async_block_till_done()

    entities = er.async_entries_for_config_entry(
        entity_registry, mock_config_entry.entry_id
    )
    # besides its binary sensor, the rocker switch has the event entities of its buttons
    assert sorted(entity.entity_id for entity in entities) == [
        "binary_sensor.hallway_switch",
        "event.button_button_a0",
        "event.button_button_a1",
        "event.button_button_b0",
        "event.button_button_b1",
    ]
    assert hass.states.get("binary_sensor.hallway_switch") is not None
    assert len(hass.states.async_entity_ids(BINARY_SENSOR_DOMAIN)) == 1


@pytest.mark.usefixtures("mock_gateway")
async def test_yaml_import_is_not_repeated(
    hass: HomeAssistant, issue_registry: ir.IssueRegistry
) -> None:
    """Test that a device is left as it is when its YAML is still there."""
    config_entry = _config_entry(_stored_device(DEVICE_TYPE_ROCKER_SWITCH, "renamed"))
    config_entry.add_to_hass(hass)

    assert await async_setup_component(hass, BINARY_SENSOR_DOMAIN, _yaml_config())
    await hass.async_block_till_done()

    (subentry,) = config_entry.subentries.values()
    assert subentry.title == "renamed"
    assert len(hass.states.async_entity_ids(BINARY_SENSOR_DOMAIN)) == 1
    assert issue_registry.async_get_issue(DOMAIN, "deprecated_yaml_binary_sensor")


async def test_yaml_import_without_gateway(
    hass: HomeAssistant, issue_registry: ir.IssueRegistry
) -> None:
    """Test that the user is told when there is no gateway to import devices into."""
    assert await async_setup_component(hass, BINARY_SENSOR_DOMAIN, _yaml_config())
    await hass.async_block_till_done()

    assert not hass.states.async_entity_ids(BINARY_SENSOR_DOMAIN)
    assert issue_registry.async_get_issue(
        DOMAIN, "deprecated_yaml_import_issue_no_gateway_binary_sensor"
    )
    assert not issue_registry.async_get_issue(DOMAIN, "deprecated_yaml_binary_sensor")


@pytest.mark.usefixtures("mock_gateway")
async def test_yaml_import_with_invalid_id(
    hass: HomeAssistant,
    issue_registry: ir.IssueRegistry,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test that a YAML binary sensor whose ID no device can have is not imported."""
    mock_config_entry.add_to_hass(hass)

    assert await async_setup_component(
        hass, BINARY_SENSOR_DOMAIN, _yaml_config(id=[0x01, 0x02, 0x03])
    )
    await hass.async_block_till_done()

    assert not mock_config_entry.subentries
    assert not hass.states.async_entity_ids(BINARY_SENSOR_DOMAIN)
    assert issue_registry.async_get_issue(
        DOMAIN, "deprecated_yaml_import_issue_invalid_id_binary_sensor_01:02:03"
    )


@pytest.mark.parametrize(
    ("device_type_id", "expected_entity_ids"),
    [
        pytest.param(
            DEVICE_TYPE_ROCKER_SWITCH, ["binary_sensor.button"], id="rocker_switch"
        ),
        pytest.param("EEP/A5-02-05", [], id="other_device_type"),
    ],
)
async def test_binary_sensor_of_stored_device(
    hass: HomeAssistant,
    mock_gateway: Mock,
    device_type_id: str,
    expected_entity_ids: list[str],
) -> None:
    """Test that a stored rocker switch gets a binary sensor without any YAML."""
    config_entry = _config_entry(_stored_device(device_type_id))
    config_entry.add_to_hass(hass)

    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    assert hass.states.async_entity_ids(BINARY_SENSOR_DOMAIN) == expected_entity_ids

    events = async_capture_events(hass, "button_pressed")
    mock_gateway.add_erp1_received_callback.call_args.args[0](
        ERP1Telegram(RORG.RORG_RPS, b"\x70", EURID(DEVICE_ADDRESS), 0x30)
    )
    await hass.async_block_till_done()

    assert len(events) == len(expected_entity_ids)


@pytest.mark.parametrize("count", [1, 30])
async def test_yaml_import_does_not_restart_the_gateway(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_gateway: Mock,
    count: int,
) -> None:
    """Test that imported devices get their entities without reloading the entry."""
    mock_config_entry.add_to_hass(hass)

    assert await async_setup_component(
        hass,
        BINARY_SENSOR_DOMAIN,
        {
            BINARY_SENSOR_DOMAIN: [
                {"platform": DOMAIN, "id": [0xDE, 0xAD, 0xBE, n], "name": f"button {n}"}
                for n in range(count)
            ]
        },
    )
    await hass.async_block_till_done()

    assert len(mock_config_entry.subentries) == count
    assert len(hass.states.async_entity_ids(BINARY_SENSOR_DOMAIN)) == count
    assert mock_gateway.start.call_count == 1
    mock_gateway.stop.assert_not_called()


async def test_removing_a_device_removes_its_binary_sensor(
    hass: HomeAssistant, entity_registry: er.EntityRegistry, mock_gateway: Mock
) -> None:
    """Test that the entity of a removed device goes without reloading the entry."""
    config_entry = _config_entry(_stored_device(DEVICE_TYPE_ROCKER_SWITCH))
    config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    assert hass.states.get("binary_sensor.button") is not None

    (subentry_id,) = config_entry.subentries
    hass.config_entries.async_remove_subentry(config_entry, subentry_id)
    await hass.async_block_till_done()

    assert hass.states.get("binary_sensor.button") is None
    assert entity_registry.async_get("binary_sensor.button") is None
    assert mock_gateway.start.call_count == 1
    mock_gateway.stop.assert_not_called()


@pytest.mark.parametrize(
    ("device_type_id", "expected_names"),
    [
        pytest.param(DEVICE_TYPE_ROCKER_SWITCH, ["hall button"], id="rocker_switch"),
        pytest.param("EEP/A5-02-05", [], id="device_without_binary_sensor"),
    ],
)
async def test_renaming_a_device_renames_its_binary_sensor(
    hass: HomeAssistant,
    mock_gateway: Mock,
    device_type_id: str,
    expected_names: list[str],
) -> None:
    """Test that a renamed device renames its entity without reloading the entry."""
    config_entry = _config_entry(_stored_device(device_type_id))
    config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    (subentry,) = config_entry.subentries.values()
    hass.config_entries.async_update_subentry(
        config_entry, subentry, title="hall button"
    )
    await hass.async_block_till_done()

    assert [
        state.attributes[ATTR_FRIENDLY_NAME]
        for state in hass.states.async_all(BINARY_SENSOR_DOMAIN)
    ] == expected_names
    assert mock_gateway.start.call_count == 1
    mock_gateway.stop.assert_not_called()


@pytest.mark.usefixtures("mock_gateway")
async def test_renaming_a_device_leaves_the_other_devices(hass: HomeAssistant) -> None:
    """Test that a rename reaches only the binary sensor of the renamed device."""
    config_entry = _config_entry(
        _stored_device(DEVICE_TYPE_ROCKER_SWITCH),
        ConfigSubentryData(
            data={
                CONF_ID: "DE:AD:BE:00",
                CONF_DEVICE_TYPE_ID: DEVICE_TYPE_ROCKER_SWITCH,
                CONF_FROM_YAML: True,
            },
            subentry_type=SUBENTRY_TYPE_DEVICE,
            title="other button",
            unique_id="DE:AD:BE:00",
        ),
    )
    config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    subentry = next(
        subentry
        for subentry in config_entry.subentries.values()
        if subentry.unique_id == DEVICE_ADDRESS
    )
    hass.config_entries.async_update_subentry(
        config_entry, subentry, title="hall button"
    )
    await hass.async_block_till_done()

    assert sorted(
        state.attributes[ATTR_FRIENDLY_NAME]
        for state in hass.states.async_all(BINARY_SENSOR_DOMAIN)
    ) == ["hall button", "other button"]


@pytest.mark.usefixtures("mock_gateway")
async def test_renaming_a_device_with_a_disabled_binary_sensor(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test that a disabled binary sensor, which is not added, is not renamed."""
    config_entry = _config_entry(_stored_device(DEVICE_TYPE_ROCKER_SWITCH))
    config_entry.add_to_hass(hass)
    entity_registry.async_get_or_create(
        BINARY_SENSOR_DOMAIN,
        DOMAIN,
        LEGACY_UNIQUE_ID,
        config_entry=config_entry,
        disabled_by=er.RegistryEntryDisabler.USER,
    )
    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    (subentry,) = config_entry.subentries.values()
    hass.config_entries.async_update_subentry(
        config_entry, subentry, title="hall button"
    )
    await hass.async_block_till_done()

    assert not hass.states.async_all(BINARY_SENSOR_DOMAIN)
    assert not [r for r in caplog.records if r.levelno >= logging.ERROR]


async def test_yaml_import_skips_an_ignored_gateway(
    hass: HomeAssistant, issue_registry: ir.IssueRegistry
) -> None:
    """Test that devices are not stored on a gateway the user chose to ignore."""
    ignored_entry = MockConfigEntry(domain=DOMAIN, source=SOURCE_IGNORE)
    ignored_entry.add_to_hass(hass)

    assert await async_setup_component(hass, BINARY_SENSOR_DOMAIN, _yaml_config())
    await hass.async_block_till_done()

    assert not ignored_entry.subentries
    assert issue_registry.async_get_issue(
        DOMAIN, "deprecated_yaml_import_issue_no_gateway_binary_sensor"
    )
    assert not issue_registry.async_get_issue(DOMAIN, "deprecated_yaml_binary_sensor")


@pytest.mark.usefixtures("mock_gateway")
async def test_yaml_import_of_two_sensors_with_the_same_id(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    issue_registry: ir.IssueRegistry,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test that a second sensor of a device is not imported and keeps its entity.

    The YAML entries are set up as separate tasks, so either of them can be the
    one that is imported.
    """
    mock_config_entry.add_to_hass(hass)
    device_classes = {"button": None, "door": "door"}

    assert await async_setup_component(
        hass,
        BINARY_SENSOR_DOMAIN,
        {
            BINARY_SENSOR_DOMAIN: [
                {"platform": DOMAIN, "id": DEVICE_ID, "name": "button"},
                {
                    "platform": DOMAIN,
                    "id": DEVICE_ID,
                    "name": "door",
                    "device_class": "door",
                },
            ]
        },
    )
    await hass.async_block_till_done()

    (subentry,) = mock_config_entry.subentries.values()
    imported = subentry.title
    (not_imported,) = device_classes.keys() - {imported}
    assert subentry.data.get(CONF_DEVICE_CLASS) == device_classes[imported]
    assert sorted(hass.states.async_entity_ids(BINARY_SENSOR_DOMAIN)) == [
        "binary_sensor.button",
        "binary_sensor.door",
    ]
    imported_entity = entity_registry.async_get(f"binary_sensor.{imported}")
    assert imported_entity is not None
    assert imported_entity.config_entry_id == mock_config_entry.entry_id
    yaml_entity = entity_registry.async_get(f"binary_sensor.{not_imported}")
    assert yaml_entity is not None
    assert yaml_entity.config_entry_id is None
    assert yaml_entity.unique_id == f"3735928559-{device_classes[not_imported]}"
    state = hass.states.get(f"binary_sensor.{not_imported}")
    assert state is not None
    assert state.attributes.get(ATTR_DEVICE_CLASS) == device_classes[not_imported]
    issue = issue_registry.async_get_issue(
        DOMAIN,
        "deprecated_yaml_import_issue_already_configured_binary_sensor_"
        f"{DEVICE_ADDRESS}_{device_classes[not_imported] or 'none'}",
    )
    assert issue is not None
    assert issue.translation_placeholders == {
        "platform": "binary_sensor",
        "name": not_imported,
        "id": DEVICE_ADDRESS,
        "device_class": device_classes[not_imported] or "none",
    }
    assert issue_registry.async_get_issue(DOMAIN, "deprecated_yaml_binary_sensor")


@pytest.mark.usefixtures("mock_gateway")
async def test_binary_sensor_that_joined_a_device_keeps_its_name(
    hass: HomeAssistant,
) -> None:
    """Test that a YAML binary sensor in a device named after a YAML sensor keeps its name.

    The import stores the binary sensor's own name beside the device's title. It is
    kept when the device is updated or renamed, as it is after a restart.
    """
    config_entry = _config_entry(
        ConfigSubentryData(
            data={
                CONF_ID: DEVICE_ADDRESS,
                SENSOR_DOMAIN: {"humidity": {CONF_NAME: "hall"}},
                CONF_DEVICE_TYPE_ID: DEVICE_TYPE_ROCKER_SWITCH,
                CONF_FROM_YAML: True,
                CONF_NAME: "hall switch",
            },
            subentry_type=SUBENTRY_TYPE_DEVICE,
            title="hall",
            unique_id=DEVICE_ADDRESS,
        )
    )
    config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    names = [_name(hass, "binary_sensor.hall_switch")]

    hass.config_entries.async_add_subentry(
        config_entry,
        ConfigSubentry(
            data=MappingProxyType(
                {
                    CONF_ID: "DE:AD:BE:F0",
                    CONF_DEVICE_TYPE_ID: DEVICE_TYPE_ROCKER_SWITCH,
                    CONF_FROM_YAML: True,
                }
            ),
            subentry_type=SUBENTRY_TYPE_DEVICE,
            title="other",
            unique_id="DE:AD:BE:F0",
        ),
    )
    await hass.async_block_till_done()
    names.append(_name(hass, "binary_sensor.hall_switch"))
    subentry = next(
        subentry
        for subentry in config_entry.subentries.values()
        if subentry.unique_id == DEVICE_ADDRESS
    )
    hass.config_entries.async_update_subentry(config_entry, subentry, title="hallway")
    await hass.async_block_till_done()
    names.append(_name(hass, "binary_sensor.hall_switch"))

    assert names == ["hall switch"] * 3


@pytest.mark.usefixtures("mock_gateway")
async def test_yaml_import_of_three_sensors_with_the_same_id(
    hass: HomeAssistant,
    issue_registry: ir.IssueRegistry,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test that every sensor that is not imported gets a repair issue of its own."""
    mock_config_entry.add_to_hass(hass)
    device_classes = {"button": "none", "door": "door", "window": "window"}

    assert await async_setup_component(
        hass,
        BINARY_SENSOR_DOMAIN,
        {
            BINARY_SENSOR_DOMAIN: [
                {"platform": DOMAIN, "id": DEVICE_ID, "name": "button"},
                {
                    "platform": DOMAIN,
                    "id": DEVICE_ID,
                    "name": "door",
                    "device_class": "door",
                },
                {
                    "platform": DOMAIN,
                    "id": DEVICE_ID,
                    "name": "window",
                    "device_class": "window",
                },
            ]
        },
    )
    await hass.async_block_till_done()

    (subentry,) = mock_config_entry.subentries.values()
    not_imported = device_classes.keys() - {subentry.title}
    assert len(not_imported) == 2
    for name in not_imported:
        issue = issue_registry.async_get_issue(
            DOMAIN,
            "deprecated_yaml_import_issue_already_configured_binary_sensor_"
            f"{DEVICE_ADDRESS}_{device_classes[name]}",
        )
        assert issue is not None
        assert issue.translation_placeholders is not None
        assert issue.translation_placeholders["name"] == name
        assert issue.translation_placeholders["device_class"] == device_classes[name]
    assert len(hass.states.async_entity_ids(BINARY_SENSOR_DOMAIN)) == 3


async def test_yaml_sensor_that_is_not_imported_keeps_working(
    hass: HomeAssistant, mock_gateway: Mock
) -> None:
    """Test that a YAML sensor of a stored device still fires its button event."""
    config_entry = _config_entry(_stored_device(DEVICE_TYPE_ROCKER_SWITCH))
    config_entry.add_to_hass(hass)

    assert await async_setup_component(
        hass, BINARY_SENSOR_DOMAIN, _yaml_config(name="door", device_class="door")
    )
    await hass.async_block_till_done()

    assert sorted(hass.states.async_entity_ids(BINARY_SENSOR_DOMAIN)) == [
        "binary_sensor.button",
        "binary_sensor.door",
    ]
    assert len(config_entry.subentries) == 1

    events = async_capture_events(hass, "button_pressed")
    mock_gateway.add_erp1_received_callback.call_args.args[0](
        ERP1Telegram(RORG.RORG_RPS, b"\x70", EURID(DEVICE_ADDRESS), 0x30)
    )
    await hass.async_block_till_done()

    # one event from each binary sensor, as when both were set up from YAML
    assert len(events) == 2


@pytest.mark.usefixtures("mock_gateway")
async def test_yaml_sensor_that_is_not_imported_keeps_the_existing_entity(
    hass: HomeAssistant, entity_registry: er.EntityRegistry
) -> None:
    """Test that a YAML sensor of a stored device keeps its entity ID."""
    entity_registry.async_get_or_create(
        BINARY_SENSOR_DOMAIN,
        DOMAIN,
        "3735928559-door",
        suggested_object_id="hallway_door",
    )
    config_entry = _config_entry(_stored_device(DEVICE_TYPE_ROCKER_SWITCH))
    config_entry.add_to_hass(hass)

    assert await async_setup_component(
        hass, BINARY_SENSOR_DOMAIN, _yaml_config(name="door", device_class="door")
    )
    await hass.async_block_till_done()

    assert sorted(hass.states.async_entity_ids(BINARY_SENSOR_DOMAIN)) == [
        "binary_sensor.button",
        "binary_sensor.hallway_door",
    ]
    entity = entity_registry.async_get("binary_sensor.hallway_door")
    assert entity is not None
    assert entity.config_entry_id is None


@pytest.mark.usefixtures("mock_gateway")
async def test_yaml_sensor_of_a_rocker_switch_that_was_added_in_the_ui(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test that a YAML entry does not turn a device from the UI into one from YAML.

    The device keeps its event entities and gets no binary sensor; the YAML entry
    keeps its own entity and is reported as not imported.
    """
    config_entry = _config_entry(
        _stored_device(DEVICE_TYPE_ROCKER_SWITCH, from_yaml=False)
    )
    config_entry.add_to_hass(hass)

    assert await async_setup_component(hass, BINARY_SENSOR_DOMAIN, _yaml_config())
    await hass.async_block_till_done()

    (subentry,) = config_entry.subentries.values()
    assert CONF_FROM_YAML not in subentry.data
    assert hass.states.async_entity_ids(BINARY_SENSOR_DOMAIN) == [
        "binary_sensor.button"
    ]
    entity = entity_registry.async_get("binary_sensor.button")
    assert entity is not None
    assert entity.config_entry_id is None
    assert len(hass.states.async_entity_ids("event")) == 4
    assert issue_registry.async_get_issue(
        DOMAIN,
        f"deprecated_yaml_import_issue_already_configured_binary_sensor_{DEVICE_ADDRESS}_none",
    )
    assert not issue_registry.async_get_issue(DOMAIN, "deprecated_yaml_binary_sensor")


@pytest.mark.usefixtures("mock_gateway")
async def test_device_added_while_the_platforms_are_set_up(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> None:
    """Test that a device added right after the platform read the devices is not missed."""
    mock_config_entry.add_to_hass(hass)
    forward_entry_setups = hass.config_entries.async_forward_entry_setups

    async def forward_then_add_device(*args: Any) -> None:
        await forward_entry_setups(*args)
        hass.config_entries.async_add_subentry(
            mock_config_entry,
            ConfigSubentry(
                data=MappingProxyType(
                    {
                        CONF_ID: DEVICE_ADDRESS,
                        CONF_DEVICE_TYPE_ID: DEVICE_TYPE_ROCKER_SWITCH,
                        CONF_FROM_YAML: True,
                    }
                ),
                subentry_type=SUBENTRY_TYPE_DEVICE,
                title="button",
                unique_id=DEVICE_ADDRESS,
            ),
        )

    with patch.object(
        hass.config_entries,
        "async_forward_entry_setups",
        side_effect=forward_then_add_device,
    ):
        await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert hass.states.async_entity_ids(BINARY_SENSOR_DOMAIN) == [
        "binary_sensor.button"
    ]


WATER_SENSOR = "binary_sensor.water_sensor_moisture"


async def _setup_water_sensor(
    hass: HomeAssistant, device_type_id: str = "ELTAKO/FWS81"
) -> MockConfigEntry:
    """Set up a gateway with a stored water sensor."""
    config_entry = _config_entry(_stored_device(device_type_id, "Water sensor"))
    config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    return config_entry


async def _observe(
    hass: HomeAssistant, mock_gateway: Mock, observation: Observation
) -> None:
    """Let the library report what it observed."""
    mock_gateway.add_observation_callback.call_args.args[0](observation)
    await hass.async_block_till_done()


def _water(detected: bool, device: str = DEVICE_ADDRESS) -> Observation:
    """Return what the library reports for a water sensor."""
    return Observation(
        device=EURID(device),
        entity="water_detected",
        values={Observable.WATER_DETECTED: detected},
    )


def _connection(status: str) -> Observation:
    """Return what the library reports about the connection to the dongle."""
    return Observation(
        device=EURID("01:02:03:04"),
        entity="connection_status",
        values={Observable.CONNECTION_STATUS: status},
        source=ObservationSource.GATEWAY,
    )


@pytest.mark.parametrize(
    ("device_type_id", "entity_ids"),
    [
        pytest.param("ELTAKO/FWS81", [WATER_SENSOR], id="fws81"),
        pytest.param("ELTAKO/FSM60B", [WATER_SENSOR], id="fsm60b"),
        pytest.param(
            "ELTAKO/FSM60B/A5-30-01",
            ["binary_sensor.water_sensor_battery", WATER_SENSOR],
            id="fsm60b_jumper_position_4",
        ),
    ],
)
async def test_water_sensor_reports_water(
    hass: HomeAssistant,
    mock_gateway: Mock,
    device_type_id: str,
    entity_ids: list[str],
) -> None:
    """Test that a stored water sensor follows what the library observes.

    On jumper position 4 the FSM60B also reports a low battery.
    """
    await _setup_water_sensor(hass, device_type_id)

    state = hass.states.get(WATER_SENSOR)
    assert state is not None
    assert state.state == STATE_UNKNOWN
    assert state.attributes[ATTR_DEVICE_CLASS] == "moisture"
    assert sorted(hass.states.async_entity_ids(BINARY_SENSOR_DOMAIN)) == entity_ids

    await _observe(hass, mock_gateway, _water(True))
    assert hass.states.get(WATER_SENSOR).state == STATE_ON

    await _observe(hass, mock_gateway, _water(False))
    assert hass.states.get(WATER_SENSOR).state == STATE_OFF


@pytest.mark.parametrize(
    "observation",
    [
        pytest.param(_water(True, device="DE:AD:BE:01"), id="another_device"),
        pytest.param(
            Observation(
                device=EURID(DEVICE_ADDRESS),
                entity="battery_low",
                values={Observable.BATTERY_LOW: True},
            ),
            id="another_entity_of_the_device",
        ),
    ],
)
async def test_water_sensor_ignores_other_observations(
    hass: HomeAssistant, mock_gateway: Mock, observation: Observation
) -> None:
    """Test that only the observations of its own entity change a water sensor."""
    await _setup_water_sensor(hass)
    await _observe(hass, mock_gateway, _water(False))

    await _observe(hass, mock_gateway, observation)

    assert hass.states.get(WATER_SENSOR).state == STATE_OFF


@pytest.mark.usefixtures("mock_gateway")
async def test_water_sensor_device(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test that a water sensor is a device with what the library knows about it."""
    config_entry = await _setup_water_sensor(hass)
    (subentry_id,) = config_entry.subentries

    entity = entity_registry.async_get(WATER_SENSOR)
    assert entity.unique_id == "DE:AD:BE:EF.water_detected"
    assert entity.config_subentry_id == subentry_id

    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, DEVICE_ADDRESS), config_entry.entry_id
    )

    assert device is not None
    assert device.name == "Water sensor"
    assert device.manufacturer == "Eltako"
    assert device.model == "FWS81"
    assert device.serial_number == DEVICE_ADDRESS
    assert device.config_entry_id == config_entry.entry_id
    assert device.config_subentry_id == subentry_id


async def test_renaming_a_water_sensor_renames_its_device(
    hass: HomeAssistant, device_registry: dr.DeviceRegistry, mock_gateway: Mock
) -> None:
    """Test that a renamed water sensor renames its device without a reload."""
    config_entry = await _setup_water_sensor(hass)

    (subentry,) = config_entry.subentries.values()
    hass.config_entries.async_update_subentry(config_entry, subentry, title="Basement")
    await hass.async_block_till_done()

    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, DEVICE_ADDRESS), config_entry.entry_id
    )
    assert device.name == "Basement"
    assert hass.states.get(WATER_SENSOR).attributes[ATTR_FRIENDLY_NAME] == (
        "Basement Moisture"
    )
    assert mock_gateway.start.call_count == 1
    mock_gateway.stop.assert_not_called()


@pytest.mark.usefixtures("mock_gateway")
async def test_renaming_a_water_sensor_keeps_the_name_the_user_gave(
    hass: HomeAssistant, device_registry: dr.DeviceRegistry
) -> None:
    """Test that a name the user gave the device still wins after a rename."""
    config_entry = await _setup_water_sensor(hass)
    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, DEVICE_ADDRESS), config_entry.entry_id
    )
    device_registry.async_update_device(device.id, name_by_user="Laundry")

    (subentry,) = config_entry.subentries.values()
    hass.config_entries.async_update_subentry(config_entry, subentry, title="Basement")
    await hass.async_block_till_done()

    device = device_registry.async_get(device.id)
    assert (device.name, device.name_by_user) == ("Basement", "Laundry")
    assert hass.states.get(WATER_SENSOR).attributes[ATTR_FRIENDLY_NAME] == (
        "Laundry Moisture"
    )


async def test_water_sensor_follows_the_gateway_connection(
    hass: HomeAssistant, mock_gateway: Mock
) -> None:
    """Test that a water sensor is unavailable while the dongle is not connected."""
    await _setup_water_sensor(hass)
    await _observe(hass, mock_gateway, _water(True))

    await _observe(hass, mock_gateway, _connection("disconnected"))
    assert hass.states.get(WATER_SENSOR).state == STATE_UNAVAILABLE

    await _observe(hass, mock_gateway, _connection("reconnecting"))
    assert hass.states.get(WATER_SENSOR).state == STATE_UNAVAILABLE

    await _observe(hass, mock_gateway, _connection("connected"))
    assert hass.states.get(WATER_SENSOR).state == STATE_ON


async def test_water_sensor_of_a_gateway_that_is_not_connected(
    hass: HomeAssistant, mock_gateway: Mock
) -> None:
    """Test that a water sensor starts unavailable if the dongle is not connected."""
    mock_gateway.is_connected = False

    await _setup_water_sensor(hass)

    assert hass.states.get(WATER_SENSOR).state == STATE_UNAVAILABLE

    await _observe(hass, mock_gateway, _connection("connected"))
    assert hass.states.get(WATER_SENSOR).state == STATE_UNKNOWN


@pytest.mark.parametrize(
    ("last_state", "expected_state"),
    [
        pytest.param(STATE_ON, STATE_ON, id="water"),
        pytest.param(STATE_OFF, STATE_OFF, id="no_water"),
        pytest.param(STATE_UNAVAILABLE, STATE_UNKNOWN, id="was_unavailable"),
    ],
)
async def test_water_sensor_restores_its_state(
    hass: HomeAssistant, mock_gateway: Mock, last_state: str, expected_state: str
) -> None:
    """Test that a water sensor shows after a restart what it showed before.

    A sensor without a battery only sends when its state changes.
    """
    mock_restore_cache(hass, [State(WATER_SENSOR, last_state)])

    await _setup_water_sensor(hass)

    assert hass.states.get(WATER_SENSOR).state == expected_state

    await _observe(hass, mock_gateway, _water(False))
    assert hass.states.get(WATER_SENSOR).state == STATE_OFF


async def test_water_sensor_keeps_its_state_when_the_entry_is_reloaded(
    hass: HomeAssistant, mock_gateway: Mock
) -> None:
    """Test that reloading the gateway does not make a water sensor forget water."""
    config_entry = await _setup_water_sensor(hass)
    await _observe(hass, mock_gateway, _water(True))
    assert hass.states.get(WATER_SENSOR).state == STATE_ON

    await hass.config_entries.async_reload(config_entry.entry_id)
    await hass.async_block_till_done()

    assert hass.states.get(WATER_SENSOR).state == STATE_ON


async def test_removing_a_water_sensor(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    mock_gateway: Mock,
) -> None:
    """Test that a removed water sensor goes, and the library stops decoding it."""
    config_entry = await _setup_water_sensor(hass)
    assert hass.states.get(WATER_SENSOR) is not None
    mock_gateway.remove_device.assert_not_called()

    (subentry_id,) = config_entry.subentries
    hass.config_entries.async_remove_subentry(config_entry, subentry_id)
    await hass.async_block_till_done()

    assert hass.states.get(WATER_SENSOR) is None
    assert entity_registry.async_get(WATER_SENSOR) is None
    assert not device_registry.async_get_device_by_identifier(
        (DOMAIN, DEVICE_ADDRESS), config_entry.entry_id
    )
    mock_gateway.remove_device.assert_called_once_with(EURID(DEVICE_ADDRESS))
    assert mock_gateway.start.call_count == 1
    mock_gateway.stop.assert_not_called()


async def _setup_device(hass: HomeAssistant, device_type_id: str) -> MockConfigEntry:
    """Set up a gateway with a stored device of a type the library decodes."""
    config_entry = _config_entry(_stored_device(device_type_id, "Hall"))
    config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    return config_entry


@pytest.mark.parametrize(
    ("device_type_id", "entity", "observable", "entity_id", "device_class"),
    [
        pytest.param(
            "ELTAKO/FABH130",
            "motion",
            Observable.MOTION,
            "binary_sensor.hall_motion",
            "motion",
            id="motion",
        ),
        pytest.param(
            "EEP/D5-00-01",
            "contact_state",
            Observable.CONTACT_STATE,
            "binary_sensor.hall_opening",
            "opening",
            id="contact",
        ),
        pytest.param(
            "ELTAKO/MTRONIC",
            "vibration",
            Observable.VIBRATION,
            "binary_sensor.hall_vibration",
            "vibration",
            id="vibration",
        ),
        pytest.param(
            "ELTAKO/FWS61",
            "rain",
            Observable.RAIN,
            "binary_sensor.hall_rain",
            "moisture",
            id="rain",
        ),
        pytest.param(
            "ELTAKO/FSM60B/A5-30-01",
            "battery_low",
            Observable.BATTERY_LOW,
            "binary_sensor.hall_battery",
            "battery",
            id="battery_low",
        ),
    ],
)
async def test_binary_sensor_reports_value(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_gateway: Mock,
    device_type_id: str,
    entity: str,
    observable: Observable,
    entity_id: str,
    device_class: str,
) -> None:
    """Test the binary sensors of the two-state values the library observes."""
    await _setup_device(hass, device_type_id)

    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == STATE_UNKNOWN
    assert state.attributes[ATTR_DEVICE_CLASS] == device_class
    assert entity_registry.async_get(entity_id).unique_id == (
        f"{DEVICE_ADDRESS}.{entity}"
    )

    observation = Observation(
        device=EURID(DEVICE_ADDRESS), entity=entity, values={observable: True}
    )
    await _observe(hass, mock_gateway, observation)
    assert hass.states.get(entity_id).state == STATE_ON

    observation.values[observable] = False
    await _observe(hass, mock_gateway, observation)
    assert hass.states.get(entity_id).state == STATE_OFF


MOVING = "binary_sensor.hall_moving"


def _acceleration_status(status: str) -> Observation:
    """Return what the library reports about the acceleration of a multi sensor."""
    return Observation(
        device=EURID(DEVICE_ADDRESS),
        entity="acceleration_status",
        values={Observable.ACCELERATION_STATUS: status},
    )


@pytest.mark.parametrize(
    ("status", "state"),
    [
        pytest.param("threshold_1", STATE_ON, id="above_the_first_threshold"),
        pytest.param("threshold_2", STATE_ON, id="above_the_second_threshold"),
        pytest.param("periodic_update", STATE_OFF, id="regular_report"),
    ],
)
async def test_moving_binary_sensor(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_gateway: Mock,
    status: str,
    state: str,
) -> None:
    """Test that a multi sensor is moving when it reports acceleration above a threshold."""
    await _setup_device(hass, "EEP/D2-14-41")
    assert hass.states.get(MOVING).attributes[ATTR_DEVICE_CLASS] == "moving"
    assert entity_registry.async_get(MOVING).unique_id == (
        f"{DEVICE_ADDRESS}.acceleration_status"
    )

    await _observe(hass, mock_gateway, _acceleration_status(status))

    assert hass.states.get(MOVING).state == state


async def test_moving_ends_with_a_periodic_update(
    hass: HomeAssistant, mock_gateway: Mock
) -> None:
    """Test that a multi sensor that was moved is off with a report without movement."""
    await _setup_device(hass, "EEP/D2-14-41")

    await _observe(hass, mock_gateway, _acceleration_status("threshold_1"))
    assert hass.states.get(MOVING).state == STATE_ON

    await _observe(hass, mock_gateway, _acceleration_status("periodic_update"))
    assert hass.states.get(MOVING).state == STATE_OFF


@pytest.mark.parametrize(
    "observation",
    [
        pytest.param(
            Observation(
                device=EURID("DE:AD:BE:01"),
                entity="motion",
                values={Observable.MOTION: True},
            ),
            id="another_device",
        ),
        pytest.param(
            Observation(
                device=EURID(DEVICE_ADDRESS),
                entity="supply_voltage",
                values={Observable.VOLTAGE: 3.2},
            ),
            id="another_entity_of_the_device",
        ),
    ],
)
async def test_binary_sensor_ignores_other_observations(
    hass: HomeAssistant, mock_gateway: Mock, observation: Observation
) -> None:
    """Test that only the observations of its own entity change a binary sensor."""
    await _setup_device(hass, "EEP/A5-07-01")
    motion = Observation(
        device=EURID(DEVICE_ADDRESS), entity="motion", values={Observable.MOTION: False}
    )
    await _observe(hass, mock_gateway, motion)

    await _observe(hass, mock_gateway, observation)

    assert hass.states.get("binary_sensor.hall_motion").state == STATE_OFF


@pytest.mark.parametrize(
    ("entity_id", "entity_category"),
    [
        pytest.param(
            "binary_sensor.hall_battery", EntityCategory.DIAGNOSTIC, id="battery_low"
        ),
        pytest.param("binary_sensor.hall_moisture", None, id="water_detected"),
    ],
)
@pytest.mark.usefixtures("mock_gateway")
async def test_binary_sensor_entity_category(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    entity_id: str,
    entity_category: EntityCategory | None,
) -> None:
    """Test that a low battery is a diagnostic value, and water is not."""
    await _setup_device(hass, "ELTAKO/FSM60B/A5-30-01")

    assert entity_registry.async_get(entity_id).entity_category == entity_category
