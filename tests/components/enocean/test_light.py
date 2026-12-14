"""Tests for the EnOcean light platform."""

from typing import Any
from unittest.mock import Mock

from enocean_async import (
    EURID,
    BaseAddress,
    CentralDim,
    CentralDimOff,
    Observable,
    Observation,
)
from enocean_async.gateway import SendResult
from enocean_async.protocol.erp1.rorg import RORG
from enocean_async.protocol.erp1.telegram import ERP1Telegram
from enocean_async.protocol.esp3.response import ResponseCode, ResponseTelegram
import pytest
from pytest_homeassistant.common import MockConfigEntry, mock_restore_cache

from homeassistant.components.binary_sensor import DOMAIN as BINARY_SENSOR_DOMAIN
from homeassistant.components.enocean import DOMAIN
from homeassistant.components.enocean.const import (
    CONF_DEVICE_TYPE_ID,
    CONF_FROM_YAML,
    CONF_SENDER_SLOT,
    DEVICE_TYPE_ROCKER_SWITCH,
    SUBENTRY_TYPE_DEVICE,
)
from homeassistant.components.light import (
    DOMAIN as LIGHT_DOMAIN,
    ColorMode,
    LightEntityCapabilityAttribute,
    LightEntityStateAttribute,
    LightService,
    LightServiceArgument,
)
from homeassistant.config_entries import ConfigSubentryData
from homeassistant.const import (
    ATTR_ENTITY_ID,
    ATTR_SUPPORTED_FEATURES,
    CONF_DEVICE,
    CONF_ID,
    SERVICE_TURN_OFF,
    SERVICE_TURN_ON,
    STATE_OFF,
    STATE_ON,
    STATE_UNKNOWN,
    TargetKey,
)
from homeassistant.core import HomeAssistant, State
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er, issue_registry as ir
from homeassistant.setup import async_setup_component

from . import TelegramReceiver

DEVICE_ID = [0xDE, 0xAD, 0xBE, 0xEF]
DEVICE_ADDRESS = "DE:AD:BE:EF"
SENDER_ID = [0xFF, 0x80, 0x00, 0x01]
DIMMER = "ELTAKO/FUD61NPN"
LIGHT_CONFIG = {
    LIGHT_DOMAIN: [
        {
            "platform": DOMAIN,
            "id": [0xFF, 0x80, 0x00, 0x02],
            "sender_id": [0xFF, 0x80, 0x00, 0x01],
            "name": "dimmer",
        }
    ]
}


async def test_dimmer_status(
    hass: HomeAssistant, receive_telegram: TelegramReceiver
) -> None:
    """Test that a dimming telegram from a base address updates the light."""
    assert await async_setup_component(hass, LIGHT_DOMAIN, LIGHT_CONFIG)
    await hass.async_block_till_done()

    await receive_telegram(
        ERP1Telegram(
            RORG.RORG_4BS, bytes.fromhex("02320009"), BaseAddress("FF:80:00:02")
        )
    )

    state = hass.states.get("light.dimmer")
    assert state.state == STATE_ON
    assert state.attributes[LightEntityStateAttribute.BRIGHTNESS] == 128


def _yaml_config(**light: Any) -> dict[str, Any]:
    """Return the YAML configuration of one EnOcean light."""
    return {
        LIGHT_DOMAIN: [
            {
                "platform": DOMAIN,
                "id": DEVICE_ID,
                "sender_id": SENDER_ID,
                "name": "Dimmer",
                **light,
            }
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


# A light as the import from YAML stores it with its device
STORED_LIGHT = {LIGHT_DOMAIN: {"light": {"name": "Dimmer", "sender_id": SENDER_ID}}}


async def _setup_stored_light(hass: HomeAssistant) -> MockConfigEntry:
    """Set up a gateway with a light that was imported from YAML."""
    config_entry = _config_entry(_stored_device(**STORED_LIGHT))
    config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    return config_entry


async def _setup_dimmer(hass: HomeAssistant) -> MockConfigEntry:
    """Set up a gateway with a stored dimmer of a type the library decodes."""
    config_entry = _config_entry(
        _stored_device(**{CONF_DEVICE_TYPE_ID: DIMMER, CONF_SENDER_SLOT: "5"})
    )
    config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    return config_entry


async def _observe(
    hass: HomeAssistant,
    mock_gateway: Mock,
    entity: str,
    values: dict[Observable, Any],
    device: str = DEVICE_ADDRESS,
) -> None:
    """Let the library report what it observed for an entity of a device."""
    mock_gateway.add_observation_callback.call_args.args[0](
        Observation(device=EURID(device), entity=entity, values=values)
    )
    await hass.async_block_till_done()


async def _turn_on(hass: HomeAssistant, entity_id: str, **data: Any) -> None:
    """Turn a light on."""
    await hass.services.async_call(
        LIGHT_DOMAIN,
        SERVICE_TURN_ON,
        {ATTR_ENTITY_ID: entity_id, **data},
        blocking=True,
    )


async def _turn_off(hass: HomeAssistant, entity_id: str) -> None:
    """Turn a light off."""
    await hass.services.async_call(
        LIGHT_DOMAIN, SERVICE_TURN_OFF, {ATTR_ENTITY_ID: entity_id}, blocking=True
    )


async def test_yaml_light_is_imported(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    issue_registry: ir.IssueRegistry,
    mock_config_entry: MockConfigEntry,
    mock_gateway: Mock,
) -> None:
    """Test that a light configured in YAML becomes a device of the gateway."""
    mock_config_entry.add_to_hass(hass)

    assert await async_setup_component(hass, LIGHT_DOMAIN, _yaml_config())
    await hass.async_block_till_done()

    (subentry,) = mock_config_entry.subentries.values()
    assert subentry.subentry_type == SUBENTRY_TYPE_DEVICE
    assert subentry.title == "Dimmer"
    assert subentry.unique_id == DEVICE_ADDRESS
    assert subentry.data == {CONF_ID: DEVICE_ADDRESS, **STORED_LIGHT}

    assert hass.states.get("light.dimmer") is not None
    entity = entity_registry.async_get("light.dimmer")
    assert entity.unique_id == "3735928559"
    assert entity.config_entry_id == mock_config_entry.entry_id
    assert entity.config_subentry_id == subentry.subentry_id

    assert issue_registry.async_get_issue(DOMAIN, "deprecated_yaml_light")
    assert len(issue_registry.issues) == 1
    # the light reads the telegrams itself; the library does not decode the device
    mock_gateway.add_device.assert_not_called()


@pytest.mark.usefixtures("mock_gateway")
async def test_yaml_light_import_keeps_the_existing_entity(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test that the entity of a YAML light keeps its entity ID."""
    entity_registry.async_get_or_create(
        LIGHT_DOMAIN, DOMAIN, "3735928559", suggested_object_id="hallway"
    )
    mock_config_entry.add_to_hass(hass)

    assert await async_setup_component(hass, LIGHT_DOMAIN, _yaml_config())
    await hass.async_block_till_done()

    entities = er.async_entries_for_config_entry(
        entity_registry, mock_config_entry.entry_id
    )
    assert [entity.entity_id for entity in entities] == ["light.hallway"]
    assert hass.states.get("light.hallway") is not None
    assert len(hass.states.async_entity_ids(LIGHT_DOMAIN)) == 1


@pytest.mark.usefixtures("mock_gateway")
async def test_yaml_light_that_got_its_id_keeps_its_entity(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test that a light keeps its entity when the ID of its dimmer is added in YAML.

    Without an ID, the light had the unique ID of an empty ID.
    """
    entity_registry.async_get_or_create(
        LIGHT_DOMAIN,
        DOMAIN,
        "0",
        suggested_object_id="hallway",
        original_name="Dimmer",
    )
    mock_config_entry.add_to_hass(hass)

    assert await async_setup_component(hass, LIGHT_DOMAIN, _yaml_config())
    await hass.async_block_till_done()

    (entity,) = er.async_entries_for_config_entry(
        entity_registry, mock_config_entry.entry_id
    )
    assert entity.entity_id == "light.hallway"
    assert entity.unique_id == "3735928559"
    assert hass.states.async_entity_ids(LIGHT_DOMAIN) == ["light.hallway"]
    assert entity_registry.async_get_entity_id(LIGHT_DOMAIN, DOMAIN, "0") is None


@pytest.mark.usefixtures("mock_gateway")
@pytest.mark.parametrize(
    ("unique_id", "original_name"),
    [
        pytest.param("0", "Another light", id="light_with_another_name"),
        pytest.param("66051", "Dimmer", id="light_with_a_malformed_id"),
    ],
)
async def test_yaml_light_does_not_take_the_entity_of_another_light(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_config_entry: MockConfigEntry,
    unique_id: str,
    original_name: str,
) -> None:
    """Test that only the light without an ID that has the same name is carried over."""
    entity_registry.async_get_or_create(
        LIGHT_DOMAIN,
        DOMAIN,
        unique_id,
        suggested_object_id="hallway",
        original_name=original_name,
    )
    mock_config_entry.add_to_hass(hass)

    assert await async_setup_component(hass, LIGHT_DOMAIN, _yaml_config())
    await hass.async_block_till_done()

    (entity,) = er.async_entries_for_config_entry(
        entity_registry, mock_config_entry.entry_id
    )
    assert entity.entity_id == "light.dimmer"
    assert entity.unique_id == "3735928559"
    assert entity_registry.async_get("light.hallway").unique_id == unique_id


@pytest.mark.usefixtures("mock_gateway")
@pytest.mark.parametrize("yaml_name", ["Dimmer", "Renamed in YAML"])
async def test_yaml_light_import_is_not_repeated(
    hass: HomeAssistant, issue_registry: ir.IssueRegistry, yaml_name: str
) -> None:
    """Test that a light that was imported before is left as it is stored."""
    config_entry = _config_entry(_stored_device(**STORED_LIGHT))
    config_entry.add_to_hass(hass)

    assert await async_setup_component(hass, LIGHT_DOMAIN, _yaml_config(name=yaml_name))
    await hass.async_block_till_done()

    (subentry,) = config_entry.subentries.values()
    assert subentry.data == {CONF_ID: DEVICE_ADDRESS, **STORED_LIGHT}
    assert hass.states.async_entity_ids(LIGHT_DOMAIN) == ["light.dimmer"]
    assert {issue_id for _, issue_id in issue_registry.issues} == {
        "deprecated_yaml_light"
    }


@pytest.mark.usefixtures("mock_gateway")
async def test_yaml_light_with_another_sender_than_stored(
    hass: HomeAssistant, issue_registry: ir.IssueRegistry
) -> None:
    """Test that a device keeps the one light it has: a dimmer is one light."""
    config_entry = _config_entry(_stored_device(**STORED_LIGHT))
    config_entry.add_to_hass(hass)

    assert await async_setup_component(
        hass, LIGHT_DOMAIN, _yaml_config(sender_id=[0xFF, 0x80, 0x00, 0x02])
    )
    await hass.async_block_till_done()

    (subentry,) = config_entry.subentries.values()
    assert subentry.data == {CONF_ID: DEVICE_ADDRESS, **STORED_LIGHT}
    assert hass.states.async_entity_ids(LIGHT_DOMAIN) == ["light.dimmer"]
    (issue,) = issue_registry.issues.values()
    assert issue.issue_id == (
        "deprecated_yaml_import_issue_entity_already_configured_"
        "light_DE:AD:BE:EF_light_FF:80:00:02"
    )
    assert issue.translation_key == (
        "deprecated_yaml_import_issue_entity_already_configured"
    )
    assert issue.translation_placeholders == {
        "platform": "light",
        "name": "Dimmer",
        "id": DEVICE_ADDRESS,
    }


@pytest.mark.parametrize(
    "light_id",
    [
        pytest.param([], id="no_id"),
        pytest.param([0xDE, 0xAD, 0xBE], id="three_bytes"),
        pytest.param([0xFF, 0xFF, 0xFF, 0xFF], id="broadcast_address"),
    ],
)
async def test_yaml_light_without_the_id_of_its_dimmer(
    hass: HomeAssistant,
    issue_registry: ir.IssueRegistry,
    mock_config_entry: MockConfigEntry,
    mock_gateway: Mock,
    light_id: list[int],
) -> None:
    """Test that a light that cannot be stored keeps working as a YAML light.

    A stored device needs the ID of the dimmer; such a light only sends.
    """
    mock_config_entry.add_to_hass(hass)

    assert await async_setup_component(hass, LIGHT_DOMAIN, _yaml_config(id=light_id))
    await hass.async_block_till_done()

    assert not mock_config_entry.subentries
    assert hass.states.get("light.dimmer").state == STATE_OFF
    (issue,) = issue_registry.issues.values()
    assert issue.issue_id == "deprecated_yaml_light_without_id_FF:80:00:01"
    assert issue.translation_key == "deprecated_yaml_light_without_id"
    assert issue.translation_placeholders == {"name": "Dimmer"}

    await _turn_on(hass, "light.dimmer", brightness=128)
    await hass.async_block_till_done()

    packet = mock_gateway.send_esp3_packet.call_args.args[0]
    assert packet.data == bytes.fromhex("a502320109ff80000100")
    assert hass.states.get("light.dimmer").state == STATE_ON


async def test_yaml_light_without_id_and_without_gateway(
    hass: HomeAssistant, issue_registry: ir.IssueRegistry
) -> None:
    """Test that a light that cannot be stored is there without a gateway, as before."""
    assert await async_setup_component(hass, LIGHT_DOMAIN, _yaml_config(id=[]))
    await hass.async_block_till_done()

    assert hass.states.async_entity_ids(LIGHT_DOMAIN) == ["light.dimmer"]
    assert {issue_id for _, issue_id in issue_registry.issues} == {
        "deprecated_yaml_light_without_id_FF:80:00:01"
    }


async def test_yaml_light_without_gateway(
    hass: HomeAssistant, issue_registry: ir.IssueRegistry
) -> None:
    """Test that a YAML light is not imported as long as there is no gateway."""
    assert await async_setup_component(hass, LIGHT_DOMAIN, _yaml_config())
    await hass.async_block_till_done()

    assert not hass.states.async_entity_ids(LIGHT_DOMAIN)
    assert {issue_id for _, issue_id in issue_registry.issues} == {
        "deprecated_yaml_import_issue_no_gateway_light"
    }


async def test_yaml_light_of_stored_device(
    hass: HomeAssistant, mock_gateway: Mock
) -> None:
    """Test that a stored light works as before, without any YAML."""
    await _setup_stored_light(hass)
    assert hass.states.get("light.dimmer").state == STATE_OFF

    mock_gateway.add_erp1_received_callback.call_args.args[0](
        ERP1Telegram(RORG.RORG_4BS, bytes.fromhex("02320009"), EURID(DEVICE_ADDRESS))
    )
    await hass.async_block_till_done()
    state = hass.states.get("light.dimmer")
    assert state.state == STATE_ON
    assert state.attributes[LightEntityStateAttribute.BRIGHTNESS] == 128

    await _turn_off(hass, "light.dimmer")
    await hass.async_block_till_done()

    packet = mock_gateway.send_esp3_packet.call_args.args[0]
    assert packet.data == bytes.fromhex("a502000108ff80000100")
    assert not packet.optional
    assert hass.states.get("light.dimmer").state == STATE_OFF
    # the library does not decode the device, so it is not asked to send either
    mock_gateway.send_command.assert_not_called()


@pytest.mark.usefixtures("mock_gateway")
async def test_yaml_binary_sensor_of_a_device_with_a_light(
    hass: HomeAssistant, issue_registry: ir.IssueRegistry
) -> None:
    """Test that the light of a device does not count as a setting of the device.

    A binary sensor configured with the ID of the dimmer is imported as before.
    """
    stored = {
        CONF_DEVICE_TYPE_ID: DEVICE_TYPE_ROCKER_SWITCH,
        CONF_FROM_YAML: True,
        "name": "Dimmer",
    }
    config_entry = _config_entry(_stored_device(**stored, **STORED_LIGHT))
    config_entry.add_to_hass(hass)

    assert await async_setup_component(
        hass,
        BINARY_SENSOR_DOMAIN,
        {
            BINARY_SENSOR_DOMAIN: [
                {"platform": DOMAIN, "id": DEVICE_ID, "name": "Dimmer"}
            ]
        },
    )
    await hass.async_block_till_done()

    (subentry,) = config_entry.subentries.values()
    assert subentry.data == {CONF_ID: DEVICE_ADDRESS, **stored, **STORED_LIGHT}
    assert {issue_id for _, issue_id in issue_registry.issues} == {
        "deprecated_yaml_binary_sensor"
    }


async def test_removing_a_device_removes_its_yaml_light(
    hass: HomeAssistant, entity_registry: er.EntityRegistry, mock_gateway: Mock
) -> None:
    """Test that the light of a removed device goes without reloading the entry."""
    config_entry = await _setup_stored_light(hass)
    assert hass.states.async_entity_ids(LIGHT_DOMAIN) == ["light.dimmer"]

    (subentry_id,) = config_entry.subentries
    hass.config_entries.async_remove_subentry(config_entry, subentry_id)
    await hass.async_block_till_done()

    assert not hass.states.async_entity_ids(LIGHT_DOMAIN)
    assert not er.async_entries_for_config_entry(entity_registry, config_entry.entry_id)
    assert mock_gateway.start.call_count == 1
    mock_gateway.stop.assert_not_called()


async def test_dimmer_is_dimmed(
    hass: HomeAssistant, entity_registry: er.EntityRegistry, mock_gateway: Mock
) -> None:
    """Test that a dimmer is dimmed by the library and shows its new state at once."""
    await _setup_dimmer(hass)

    state = hass.states.get("light.living_room")
    assert state.state == STATE_UNKNOWN
    assert state.attributes[LightEntityCapabilityAttribute.SUPPORTED_COLOR_MODES] == [
        ColorMode.BRIGHTNESS
    ]
    # a dimmer takes a speed, not a time, so no transition is offered
    assert state.attributes[ATTR_SUPPORTED_FEATURES] == 0
    assert hass.states.async_entity_ids(LIGHT_DOMAIN) == ["light.living_room"]
    assert entity_registry.async_get("light.living_room").unique_id == (
        f"{DEVICE_ADDRESS}.light"
    )

    await _turn_on(hass, "light.living_room", brightness=128)

    mock_gateway.send_command.assert_awaited_once_with(
        EURID(DEVICE_ADDRESS), CentralDim(dim_value=50, entity_id="light")
    )
    state = hass.states.get("light.living_room")
    assert state.state == STATE_ON
    assert state.attributes[LightEntityStateAttribute.BRIGHTNESS] == 128


@pytest.mark.parametrize(
    ("brightness", "dim_value"),
    [
        pytest.param(1, 1, id="lowest"),
        pytest.param(77, 30, id="between"),
        pytest.param(255, 100, id="full"),
    ],
)
async def test_dimmer_brightness_is_sent_in_percent(
    hass: HomeAssistant, mock_gateway: Mock, brightness: int, dim_value: int
) -> None:
    """Test that a brightness is sent as 1 to 100 %, never as 0, which is off."""
    await _setup_dimmer(hass)

    await _turn_on(hass, "light.living_room", brightness=brightness)

    mock_gateway.send_command.assert_awaited_once_with(
        EURID(DEVICE_ADDRESS), CentralDim(dim_value=dim_value, entity_id="light")
    )


async def test_dimmer_is_turned_on_with_its_last_brightness(
    hass: HomeAssistant, mock_gateway: Mock
) -> None:
    """Test that a dimmer turned on without a brightness takes the one it had.

    A dimmer of which no brightness is known is turned on fully.
    """
    await _setup_dimmer(hass)

    await _turn_on(hass, "light.living_room")
    assert mock_gateway.send_command.await_args.args[1] == CentralDim(
        dim_value=100, entity_id="light"
    )
    assert (
        hass.states.get("light.living_room").attributes[
            LightEntityStateAttribute.BRIGHTNESS
        ]
        == 255
    )

    await _observe(hass, mock_gateway, "light", {Observable.OUTPUT_VALUE: 30.0})
    await _turn_off(hass, "light.living_room")
    await _turn_on(hass, "light.living_room")

    assert mock_gateway.send_command.await_args.args[1] == CentralDim(
        dim_value=30, entity_id="light"
    )
    state = hass.states.get("light.living_room")
    assert state.state == STATE_ON
    assert state.attributes[LightEntityStateAttribute.BRIGHTNESS] == 76


async def test_dimmer_is_turned_off(hass: HomeAssistant, mock_gateway: Mock) -> None:
    """Test that a dimmer is turned off with the command for it, not by dimming to 0 %.

    A dimmer that was dimmed to 0 % could still report that it is on.
    """
    await _setup_dimmer(hass)
    await _observe(hass, mock_gateway, "dimmer_state", {Observable.SWITCH_STATE: True})

    await _turn_off(hass, "light.living_room")

    mock_gateway.send_command.assert_awaited_once_with(
        EURID(DEVICE_ADDRESS), CentralDimOff(entity_id="light")
    )
    assert hass.states.get("light.living_room").state == STATE_OFF


async def test_dimmer_follows_its_confirmations(
    hass: HomeAssistant, mock_gateway: Mock
) -> None:
    """Test that what the dimmer reports corrects the state Home Assistant assumed.

    It reports whether it is on, and in its status telegram its dimming value.
    """
    await _setup_dimmer(hass)
    await _turn_on(hass, "light.living_room", brightness=255)

    await _observe(hass, mock_gateway, "light", {Observable.OUTPUT_VALUE: 50.0})
    state = hass.states.get("light.living_room")
    assert state.state == STATE_ON
    assert state.attributes[LightEntityStateAttribute.BRIGHTNESS] == 128

    await _observe(hass, mock_gateway, "dimmer_state", {Observable.SWITCH_STATE: False})
    assert hass.states.get("light.living_room").state == STATE_OFF

    # a dimmer that is off may report the dimming value 0: it keeps its brightness
    await _observe(hass, mock_gateway, "light", {Observable.OUTPUT_VALUE: 0.0})
    await _observe(hass, mock_gateway, "dimmer_state", {Observable.SWITCH_STATE: True})
    state = hass.states.get("light.living_room")
    assert state.state == STATE_ON
    assert state.attributes[LightEntityStateAttribute.BRIGHTNESS] == 128


@pytest.mark.parametrize(
    ("entity", "values", "device"),
    [
        pytest.param(
            "dimmer_state",
            {Observable.SWITCH_STATE: True},
            "DE:AD:BE:01",
            id="another_device",
        ),
        pytest.param(
            "dimmer_output",
            {Observable.SWITCH_STATE: True, Observable.OUTPUT_VALUE: 80.0},
            DEVICE_ADDRESS,
            id="another_entity",
        ),
    ],
)
async def test_dimmer_ignores_other_observations(
    hass: HomeAssistant,
    mock_gateway: Mock,
    entity: str,
    values: dict[Observable, Any],
    device: str,
) -> None:
    """Test that only the observations of its own entities change a light."""
    await _setup_dimmer(hass)
    await _observe(hass, mock_gateway, "light", {Observable.OUTPUT_VALUE: 50.0})
    await _observe(hass, mock_gateway, "dimmer_state", {Observable.SWITCH_STATE: False})

    await _observe(hass, mock_gateway, entity, values, device=device)

    assert hass.states.get("light.living_room").state == STATE_OFF
    await _observe(hass, mock_gateway, "dimmer_state", {Observable.SWITCH_STATE: True})
    assert (
        hass.states.get("light.living_room").attributes[
            LightEntityStateAttribute.BRIGHTNESS
        ]
        == 128
    )


@pytest.mark.parametrize(
    "failure",
    [
        pytest.param({"side_effect": ConnectionError("no dongle")}, id="not_connected"),
        pytest.param({"side_effect": ValueError("no sender")}, id="cannot_be_sent"),
        pytest.param({"return_value": SendResult(None, 500.0)}, id="no_answer"),
        pytest.param(
            {
                "return_value": SendResult(
                    ResponseTelegram(return_code=ResponseCode.DUTY_CYCLE_LOCK), 1.0
                )
            },
            id="refused_by_the_dongle",
        ),
    ],
)
async def test_failed_command_is_reported(
    hass: HomeAssistant, mock_gateway: Mock, failure: dict[str, Any]
) -> None:
    """Test that a command the dongle did not send raises, and leaves the state."""
    await _setup_dimmer(hass)
    await _observe(hass, mock_gateway, "dimmer_state", {Observable.SWITCH_STATE: False})
    mock_gateway.send_command.configure_mock(**failure)

    with pytest.raises(HomeAssistantError) as exc_info:
        await _turn_on(hass, "light.living_room")

    assert exc_info.value.translation_domain == DOMAIN
    assert exc_info.value.translation_key == "command_not_sent"
    assert hass.states.get("light.living_room").state == STATE_OFF


@pytest.mark.usefixtures("mock_gateway")
@pytest.mark.parametrize(
    ("last_state", "expected_state", "expected_brightness"),
    [
        pytest.param(
            State(
                "light.living_room",
                STATE_ON,
                {LightEntityStateAttribute.BRIGHTNESS: 77},
            ),
            STATE_ON,
            77,
            id="was_on",
        ),
        pytest.param(
            State("light.living_room", STATE_OFF), STATE_OFF, None, id="was_off"
        ),
        pytest.param(
            State("light.living_room", "unavailable"),
            STATE_UNKNOWN,
            None,
            id="was_unavailable",
        ),
    ],
)
async def test_dimmer_restores_its_state(
    hass: HomeAssistant,
    last_state: State,
    expected_state: str,
    expected_brightness: int | None,
) -> None:
    """Test that a dimmer shows after a restart what it showed before.

    A dimmer only reports when it is switched or dimmed.
    """
    mock_restore_cache(hass, [last_state])

    await _setup_dimmer(hass)

    state = hass.states.get("light.living_room")
    assert state.state == expected_state
    assert (
        state.attributes.get(LightEntityStateAttribute.BRIGHTNESS)
        == expected_brightness
    )


@pytest.mark.usefixtures("receive_telegram")
@pytest.mark.parametrize(
    ("service", "service_data", "expected_data"),
    [
        pytest.param(
            LightService.TURN_ON,
            {LightServiceArgument.BRIGHTNESS: 128},
            "a502320109ff80000100",
            id="turn_on",
        ),
        pytest.param(LightService.TURN_OFF, {}, "a502000108ff80000100", id="turn_off"),
    ],
)
async def test_dimmer_command(
    hass: HomeAssistant,
    mock_gateway: Mock,
    service: str,
    service_data: dict[str, Any],
    expected_data: str,
) -> None:
    """Test that the light sends the dimming command of A5-38-08.

    DB0 bit 0 is the switching command: 1 switches the dimmer on, 0 off.
    """
    assert await async_setup_component(hass, LIGHT_DOMAIN, LIGHT_CONFIG)
    await hass.async_block_till_done()

    await hass.services.async_call(
        LIGHT_DOMAIN,
        service,
        {TargetKey.ENTITY_ID: "light.dimmer", **service_data},
        blocking=True,
    )
    await hass.async_block_till_done()

    packet = mock_gateway.send_esp3_packet.call_args.args[0]
    assert packet.data == bytes.fromhex(expected_data)
