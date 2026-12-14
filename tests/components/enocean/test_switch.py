"""Tests for the EnOcean switch platform."""

from typing import Any
from unittest.mock import Mock

from enocean_async import EURID, CentralSwitch, Observable, Observation, SetSwitchOutput
from enocean_async.gateway import SendResult
from enocean_async.protocol.erp1.rorg import RORG
from enocean_async.protocol.erp1.telegram import ERP1Telegram
from enocean_async.protocol.esp3.response import ResponseCode, ResponseTelegram
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    assert_setup_component,
    mock_restore_cache,
)

from homeassistant.components.binary_sensor import DOMAIN as BINARY_SENSOR_DOMAIN
from homeassistant.components.enocean import DOMAIN
from homeassistant.components.enocean.const import (
    CONF_DEVICE_TYPE_ID,
    CONF_FROM_YAML,
    CONF_SENDER_SLOT,
    DEVICE_TYPE_ROCKER_SWITCH,
    SUBENTRY_TYPE_DEVICE,
)
from homeassistant.components.enocean.entity import combine_hex
from homeassistant.components.sensor import DOMAIN as SENSOR_DOMAIN
from homeassistant.components.switch import DOMAIN as SWITCH_DOMAIN, SwitchService
from homeassistant.config_entries import ConfigSubentryData
from homeassistant.const import (
    ATTR_ENTITY_ID,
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

SWITCH_CONFIG = {
    "switch": [
        {
            "platform": DOMAIN,
            "id": [0xDE, 0xAD, 0xBE, 0xEF],
            "channel": 1,
            "name": "room0",
        },
    ]
}


async def test_unique_id_migration(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test EnOcean switch ID migration."""

    entity_name = SWITCH_CONFIG["switch"][0]["name"]
    switch_entity_id = f"{SWITCH_DOMAIN}.{entity_name}"
    dev_id = SWITCH_CONFIG["switch"][0]["id"]
    channel = SWITCH_CONFIG["switch"][0]["channel"]

    old_unique_id = f"{combine_hex(dev_id)}"

    entry = MockConfigEntry(domain=DOMAIN, data={"device": "/dev/null"})

    entry.add_to_hass(hass)

    # Add a switch with an old unique_id to the entity registry
    entity_entry = entity_registry.async_get_or_create(
        SWITCH_DOMAIN,
        DOMAIN,
        old_unique_id,
        suggested_object_id=entity_name,
        config_entry=entry,
        original_name=entity_name,
    )

    assert entity_entry.entity_id == switch_entity_id
    assert entity_entry.unique_id == old_unique_id

    # Now add the sensor to check, whether the old unique_id is migrated

    with assert_setup_component(1, SWITCH_DOMAIN):
        assert await async_setup_component(
            hass,
            SWITCH_DOMAIN,
            SWITCH_CONFIG,
        )

    await hass.async_block_till_done()

    # Check that new entry has a new unique_id
    entity_entry = entity_registry.async_get(switch_entity_id)
    new_unique_id = f"{combine_hex(dev_id)}-{channel}"

    assert entity_entry.unique_id == new_unique_id
    assert (
        entity_registry.async_get_entity_id(SWITCH_DOMAIN, DOMAIN, old_unique_id)
        is None
    )


@pytest.mark.parametrize(
    ("rorg", "data", "expected_state"),
    [
        pytest.param(RORG.RORG_VLD, "046164", STATE_ON, id="actuator_status_on"),
        pytest.param(RORG.RORG_VLD, "046100", STATE_OFF, id="actuator_status_off"),
        pytest.param(RORG.RORG_VLD, "046264", STATE_OFF, id="other_channel"),
        pytest.param(RORG.RORG_4BS, "0000640c", STATE_ON, id="power_reading"),
    ],
)
async def test_status_telegram(
    hass: HomeAssistant,
    receive_telegram: TelegramReceiver,
    rorg: RORG,
    data: str,
    expected_state: str,
) -> None:
    """Test that telegrams of the actuator update the switch state."""
    assert await async_setup_component(hass, SWITCH_DOMAIN, SWITCH_CONFIG)
    await hass.async_block_till_done()

    await receive_telegram(
        ERP1Telegram(rorg, bytes.fromhex(data), EURID("DE:AD:BE:EF"))
    )

    assert hass.states.get("switch.room0").state == expected_state


@pytest.mark.usefixtures("receive_telegram")
@pytest.mark.parametrize(
    ("service", "expected_data"),
    [
        pytest.param(SwitchService.TURN_ON, "d20101640000000000", id="turn_on"),
        pytest.param(SwitchService.TURN_OFF, "d20101000000000000", id="turn_off"),
    ],
)
async def test_switch_command(
    hass: HomeAssistant, mock_gateway: Mock, service: str, expected_data: str
) -> None:
    """Test that switching sends a command to the actuator."""
    assert await async_setup_component(hass, SWITCH_DOMAIN, SWITCH_CONFIG)
    await hass.async_block_till_done()

    await hass.services.async_call(
        SWITCH_DOMAIN, service, {TargetKey.ENTITY_ID: "switch.room0"}, blocking=True
    )
    await hass.async_block_till_done()

    packet = mock_gateway.send_esp3_packet.call_args.args[0]
    assert packet.data == bytes.fromhex(expected_data)
    assert packet.optional == bytes.fromhex("03deadbeefff00")


def _yaml_config(*switches: dict[str, Any]) -> dict[str, Any]:
    """Return the YAML configuration of EnOcean switches that share an ID."""
    return {
        SWITCH_DOMAIN: [
            {"platform": DOMAIN, "id": DEVICE_ID, **switch} for switch in switches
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


async def _setup_device(
    hass: HomeAssistant, device_type_id: str, sender_slot: str
) -> MockConfigEntry:
    """Set up a gateway with a stored actuator of a type the library decodes."""
    config_entry = _config_entry(
        _stored_device(
            **{CONF_DEVICE_TYPE_ID: device_type_id, CONF_SENDER_SLOT: sender_slot}
        )
    )
    config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    return config_entry


async def _observe(
    hass: HomeAssistant,
    mock_gateway: Mock,
    entity: str,
    is_on: bool,
    device: str = DEVICE_ADDRESS,
) -> None:
    """Let the library report the state it observed for an entity of a device."""
    mock_gateway.add_observation_callback.call_args.args[0](
        Observation(
            device=EURID(device),
            entity=entity,
            values={Observable.SWITCH_STATE: is_on},
        )
    )
    await hass.async_block_till_done()


async def _switch(hass: HomeAssistant, service: str, entity_id: str) -> None:
    """Switch an entity on or off."""
    await hass.services.async_call(
        SWITCH_DOMAIN, service, {ATTR_ENTITY_ID: entity_id}, blocking=True
    )


async def test_yaml_switch_is_imported(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    issue_registry: ir.IssueRegistry,
    mock_config_entry: MockConfigEntry,
    mock_gateway: Mock,
) -> None:
    """Test that a switch configured in YAML becomes a device of the gateway."""
    mock_config_entry.add_to_hass(hass)

    assert await async_setup_component(
        hass, SWITCH_DOMAIN, _yaml_config({"name": "Pump", "channel": 1})
    )
    await hass.async_block_till_done()

    (subentry,) = mock_config_entry.subentries.values()
    assert subentry.subentry_type == SUBENTRY_TYPE_DEVICE
    assert subentry.title == "Pump"
    assert subentry.unique_id == DEVICE_ADDRESS
    assert subentry.data == {
        CONF_ID: DEVICE_ADDRESS,
        SWITCH_DOMAIN: {"1": {"name": "Pump"}},
    }

    assert hass.states.get("switch.pump") is not None
    entity = entity_registry.async_get("switch.pump")
    assert entity.unique_id == "3735928559-1"
    assert entity.config_entry_id == mock_config_entry.entry_id
    assert entity.config_subentry_id == subentry.subentry_id

    assert issue_registry.async_get_issue(DOMAIN, "deprecated_yaml_switch")
    assert len(issue_registry.issues) == 1
    # the switch reads the telegrams itself; the library does not decode the device
    mock_gateway.add_device.assert_not_called()


@pytest.mark.usefixtures("mock_gateway")
async def test_yaml_switch_import_keeps_the_existing_entity(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test that the entity of a YAML switch keeps its entity ID."""
    entity_registry.async_get_or_create(
        SWITCH_DOMAIN, DOMAIN, "3735928559-1", suggested_object_id="garden_pump"
    )
    mock_config_entry.add_to_hass(hass)

    assert await async_setup_component(
        hass, SWITCH_DOMAIN, _yaml_config({"name": "Pump", "channel": 1})
    )
    await hass.async_block_till_done()

    entities = er.async_entries_for_config_entry(
        entity_registry, mock_config_entry.entry_id
    )
    assert [entity.entity_id for entity in entities] == ["switch.garden_pump"]
    assert hass.states.get("switch.garden_pump") is not None
    assert len(hass.states.async_entity_ids(SWITCH_DOMAIN)) == 1


@pytest.mark.usefixtures("mock_gateway")
async def test_yaml_switches_of_one_device_are_stored_together(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> None:
    """Test that the channels of one device ID end up in one device."""
    mock_config_entry.add_to_hass(hass)

    assert await async_setup_component(
        hass,
        SWITCH_DOMAIN,
        _yaml_config({"name": "Pump"}, {"name": "Fan", "channel": 1}),
    )
    await hass.async_block_till_done()

    (subentry,) = mock_config_entry.subentries.values()
    assert subentry.data == {
        CONF_ID: DEVICE_ADDRESS,
        SWITCH_DOMAIN: {"0": {"name": "Pump"}, "1": {"name": "Fan"}},
    }
    assert sorted(hass.states.async_entity_ids(SWITCH_DOMAIN)) == [
        "switch.fan",
        "switch.pump",
    ]


@pytest.mark.usefixtures("mock_gateway")
@pytest.mark.parametrize("yaml_name", ["Pump", "Renamed in YAML"])
async def test_yaml_switch_import_is_not_repeated(
    hass: HomeAssistant, issue_registry: ir.IssueRegistry, yaml_name: str
) -> None:
    """Test that a switch that was imported before is left as it is stored."""
    stored = {"1": {"name": "Pump"}}
    config_entry = _config_entry(_stored_device(**{SWITCH_DOMAIN: stored}))
    config_entry.add_to_hass(hass)

    assert await async_setup_component(
        hass, SWITCH_DOMAIN, _yaml_config({"name": yaml_name, "channel": 1})
    )
    await hass.async_block_till_done()

    (subentry,) = config_entry.subentries.values()
    assert subentry.data == {CONF_ID: DEVICE_ADDRESS, SWITCH_DOMAIN: stored}
    assert hass.states.async_entity_ids(SWITCH_DOMAIN) == ["switch.pump"]
    assert {issue_id for _, issue_id in issue_registry.issues} == {
        "deprecated_yaml_switch"
    }


@pytest.mark.usefixtures("mock_gateway")
async def test_yaml_switch_with_an_id_no_device_can_have(
    hass: HomeAssistant,
    issue_registry: ir.IssueRegistry,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test that a YAML switch with the broadcast address as its ID is not imported."""
    mock_config_entry.add_to_hass(hass)

    assert await async_setup_component(
        hass,
        SWITCH_DOMAIN,
        {
            SWITCH_DOMAIN: [
                {"platform": DOMAIN, "id": [0xFF, 0xFF, 0xFF, 0xFF], "name": "Pump"}
            ]
        },
    )
    await hass.async_block_till_done()

    assert not mock_config_entry.subentries
    assert not hass.states.async_entity_ids(SWITCH_DOMAIN)
    assert {issue_id for _, issue_id in issue_registry.issues} == {
        "deprecated_yaml_import_issue_invalid_id_switch_FF:FF:FF:FF"
    }


async def test_yaml_switch_without_gateway(
    hass: HomeAssistant, issue_registry: ir.IssueRegistry
) -> None:
    """Test that a YAML switch is not imported as long as there is no gateway."""
    assert await async_setup_component(
        hass, SWITCH_DOMAIN, _yaml_config({"name": "Pump"})
    )
    await hass.async_block_till_done()

    assert not hass.states.async_entity_ids(SWITCH_DOMAIN)
    assert {issue_id for _, issue_id in issue_registry.issues} == {
        "deprecated_yaml_import_issue_no_gateway_switch"
    }


async def test_yaml_switch_of_stored_device(
    hass: HomeAssistant, mock_gateway: Mock
) -> None:
    """Test that a stored switch works as before, without any YAML."""
    config_entry = _config_entry(
        _stored_device(**{SWITCH_DOMAIN: {"1": {"name": "Pump"}}})
    )
    config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    mock_gateway.add_erp1_received_callback.call_args.args[0](
        ERP1Telegram(RORG.RORG_VLD, bytes.fromhex("046164"), EURID(DEVICE_ADDRESS))
    )
    await hass.async_block_till_done()
    assert hass.states.get("switch.pump").state == STATE_ON

    await _switch(hass, SERVICE_TURN_OFF, "switch.pump")
    await hass.async_block_till_done()

    packet = mock_gateway.send_esp3_packet.call_args.args[0]
    assert packet.data == bytes.fromhex("d20101000000000000")
    assert packet.optional == bytes.fromhex("03deadbeefff00")
    # the library does not decode the device, so it is not asked to send either
    mock_gateway.send_command.assert_not_called()


@pytest.mark.usefixtures("mock_gateway")
async def test_yaml_binary_sensor_of_a_device_with_a_switch(
    hass: HomeAssistant, issue_registry: ir.IssueRegistry
) -> None:
    """Test that the switches of a device do not count as settings of the device.

    A binary sensor configured with the ID of the actuator is imported as before.
    """
    stored = {
        CONF_DEVICE_TYPE_ID: DEVICE_TYPE_ROCKER_SWITCH,
        CONF_FROM_YAML: True,
        "name": "Pump",
        SWITCH_DOMAIN: {"1": {"name": "Pump"}},
    }
    config_entry = _config_entry(_stored_device(**stored))
    config_entry.add_to_hass(hass)

    assert await async_setup_component(
        hass,
        BINARY_SENSOR_DOMAIN,
        {BINARY_SENSOR_DOMAIN: [{"platform": DOMAIN, "id": DEVICE_ID, "name": "Pump"}]},
    )
    await hass.async_block_till_done()

    (subentry,) = config_entry.subentries.values()
    assert subentry.data == {CONF_ID: DEVICE_ADDRESS, **stored}
    assert {issue_id for _, issue_id in issue_registry.issues} == {
        "deprecated_yaml_binary_sensor"
    }


async def test_removing_a_device_removes_its_yaml_switches(
    hass: HomeAssistant, entity_registry: er.EntityRegistry, mock_gateway: Mock
) -> None:
    """Test that the switches of a removed device go without reloading the entry."""
    config_entry = _config_entry(
        _stored_device(**{SWITCH_DOMAIN: {"0": {"name": "x"}, "1": {"name": "y"}}})
    )
    config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    assert len(hass.states.async_entity_ids(SWITCH_DOMAIN)) == 2

    (subentry_id,) = config_entry.subentries
    hass.config_entries.async_remove_subentry(config_entry, subentry_id)
    await hass.async_block_till_done()

    assert not hass.states.async_entity_ids(SWITCH_DOMAIN)
    assert not er.async_entries_for_config_entry(entity_registry, config_entry.entry_id)
    assert mock_gateway.start.call_count == 1
    mock_gateway.stop.assert_not_called()


@pytest.mark.parametrize(
    ("service", "switch_on", "expected_state"),
    [
        pytest.param(SERVICE_TURN_ON, True, STATE_ON, id="turn_on"),
        pytest.param(SERVICE_TURN_OFF, False, STATE_OFF, id="turn_off"),
    ],
)
async def test_relay_is_switched(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_gateway: Mock,
    service: str,
    switch_on: bool,
    expected_state: str,
) -> None:
    """Test that a relay is switched by the library and shows its new state at once."""
    await _setup_device(hass, "ELTAKO/FSR61NP", "5")

    assert hass.states.get("switch.living_room").state == STATE_UNKNOWN
    assert entity_registry.async_get("switch.living_room").unique_id == (
        f"{DEVICE_ADDRESS}.switch"
    )

    await _switch(hass, service, "switch.living_room")

    mock_gateway.send_command.assert_awaited_once_with(
        EURID(DEVICE_ADDRESS), CentralSwitch(switch_on=switch_on, entity_id="switch")
    )
    assert hass.states.get("switch.living_room").state == expected_state


async def test_relay_follows_its_confirmation(
    hass: HomeAssistant, mock_gateway: Mock
) -> None:
    """Test that what the relay reports corrects the state Home Assistant assumed."""
    await _setup_device(hass, "ELTAKO/FSR61NP", "5")
    await _switch(hass, SERVICE_TURN_ON, "switch.living_room")

    await _observe(hass, mock_gateway, "switch", False)
    assert hass.states.get("switch.living_room").state == STATE_OFF

    await _observe(hass, mock_gateway, "switch", True)
    assert hass.states.get("switch.living_room").state == STATE_ON


@pytest.mark.parametrize(
    ("entity", "device"),
    [
        pytest.param("switch", "DE:AD:BE:01", id="another_device"),
        pytest.param("learn_telegram", DEVICE_ADDRESS, id="another_entity"),
    ],
)
async def test_relay_ignores_other_observations(
    hass: HomeAssistant, mock_gateway: Mock, entity: str, device: str
) -> None:
    """Test that only the observations of its own entity change a switch."""
    await _setup_device(hass, "ELTAKO/FSR61NP", "5")
    await _observe(hass, mock_gateway, "switch", False)

    await _observe(hass, mock_gateway, entity, True, device=device)

    assert hass.states.get("switch.living_room").state == STATE_OFF


async def test_single_output_is_named_after_its_device(
    hass: HomeAssistant, mock_gateway: Mock
) -> None:
    """Test that the switch of an actuator with one output is switched by the library."""
    await _setup_device(hass, "NODON/SIN-2-1-01", "eurid")

    assert hass.states.async_entity_ids(SWITCH_DOMAIN) == ["switch.living_room"]

    await _switch(hass, SERVICE_TURN_ON, "switch.living_room")

    mock_gateway.send_command.assert_awaited_once_with(
        EURID(DEVICE_ADDRESS),
        SetSwitchOutput(output_value=100, entity_id="ch1_switch_state"),
    )
    assert hass.states.get("switch.living_room").state == STATE_ON


async def test_output_that_can_dim_is_switched_fully(
    hass: HomeAssistant, mock_gateway: Mock
) -> None:
    """Test that an actuator of a profile that can also dim is switched on and off.

    The Permundo PSC234, a switching socket, has such a profile.
    """
    await _setup_device(hass, "PERMUNDO/PSC234", "eurid")

    assert hass.states.async_entity_ids(SWITCH_DOMAIN) == ["switch.living_room"]

    await _switch(hass, SERVICE_TURN_ON, "switch.living_room")
    await _switch(hass, SERVICE_TURN_OFF, "switch.living_room")

    assert [call.args[1] for call in mock_gateway.send_command.await_args_list] == [
        SetSwitchOutput(output_value=100, entity_id="ch1_switch_state"),
        SetSwitchOutput(output_value=0, entity_id="ch1_switch_state"),
    ]


async def test_outputs_are_switched_on_their_own(
    hass: HomeAssistant, entity_registry: er.EntityRegistry, mock_gateway: Mock
) -> None:
    """Test that each output of an actuator with two outputs has its own switch."""
    await _setup_device(hass, "NODON/SIN-2-2-01", "eurid")

    assert sorted(hass.states.async_entity_ids(SWITCH_DOMAIN)) == [
        "switch.living_room_channel_1",
        "switch.living_room_channel_2",
    ]
    assert entity_registry.async_get("switch.living_room_channel_2").unique_id == (
        f"{DEVICE_ADDRESS}.ch2_switch_state"
    )

    await _switch(hass, SERVICE_TURN_ON, "switch.living_room_channel_2")
    mock_gateway.send_command.assert_awaited_once_with(
        EURID(DEVICE_ADDRESS),
        SetSwitchOutput(output_value=100, entity_id="ch2_switch_state"),
    )
    assert hass.states.get("switch.living_room_channel_2").state == STATE_ON
    assert hass.states.get("switch.living_room_channel_1").state == STATE_UNKNOWN

    await _switch(hass, SERVICE_TURN_OFF, "switch.living_room_channel_2")
    assert mock_gateway.send_command.await_args.args == (
        EURID(DEVICE_ADDRESS),
        SetSwitchOutput(output_value=0, entity_id="ch2_switch_state"),
    )

    await _observe(hass, mock_gateway, "ch1_switch_state", True)
    assert hass.states.get("switch.living_room_channel_1").state == STATE_ON
    assert hass.states.get("switch.living_room_channel_2").state == STATE_OFF


@pytest.mark.usefixtures("mock_gateway")
async def test_measuring_actuator_has_its_sensors(hass: HomeAssistant) -> None:
    """Test that an actuator that measures gets sensors for power and energy."""
    await _setup_device(hass, "EEP/D2-01-0B", "eurid")

    assert hass.states.async_entity_ids(SWITCH_DOMAIN) == ["switch.living_room"]
    assert sorted(hass.states.async_entity_ids(SENSOR_DOMAIN)) == [
        "sensor.living_room_energy",
        "sensor.living_room_power",
    ]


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
    await _setup_device(hass, "ELTAKO/FSR61NP", "5")
    await _observe(hass, mock_gateway, "switch", False)
    mock_gateway.send_command.configure_mock(**failure)

    with pytest.raises(HomeAssistantError) as exc_info:
        await _switch(hass, SERVICE_TURN_ON, "switch.living_room")

    assert exc_info.value.translation_domain == DOMAIN
    assert exc_info.value.translation_key == "command_not_sent"
    assert hass.states.get("switch.living_room").state == STATE_OFF


@pytest.mark.usefixtures("mock_gateway")
@pytest.mark.parametrize(
    ("last_state", "expected_state"),
    [
        pytest.param(STATE_ON, STATE_ON, id="was_on"),
        pytest.param(STATE_OFF, STATE_OFF, id="was_off"),
        pytest.param("unavailable", STATE_UNKNOWN, id="was_unavailable"),
    ],
)
async def test_relay_restores_its_state(
    hass: HomeAssistant, last_state: str, expected_state: str
) -> None:
    """Test that a relay shows after a restart what it showed before.

    A relay only reports when it is switched.
    """
    mock_restore_cache(hass, [State("switch.living_room", last_state)])

    await _setup_device(hass, "ELTAKO/FSR61NP", "5")

    assert hass.states.get("switch.living_room").state == expected_state
