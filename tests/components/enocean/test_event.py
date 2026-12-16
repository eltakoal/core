"""Tests for the EnOcean event platform."""

from types import MappingProxyType
from typing import Any
from unittest.mock import Mock, patch

from enocean_async import (
    DEVICE_TYPES,
    EURID,
    Observable,
    Observation,
    ObservationSource,
)
from enocean_async.protocol.erp1.rorg import RORG
from enocean_async.protocol.erp1.telegram import ERP1Telegram
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_capture_events

from homeassistant.components.binary_sensor import DOMAIN as BINARY_SENSOR_DOMAIN
from homeassistant.components.enocean import DOMAIN
from homeassistant.components.enocean.const import (
    CONF_DEVICE_TYPE_ID,
    CONF_FROM_YAML,
    DEVICE_TYPE_ROCKER_SWITCH,
    SUBENTRY_TYPE_DEVICE,
)
from homeassistant.components.enocean.event import BUTTON_EVENT_TYPES
from homeassistant.components.event import (
    DOMAIN as EVENT_DOMAIN,
    ButtonEventType,
    EventDeviceClass,
    EventEntityCapabilityAttribute,
    EventEntityStateAttribute,
)
from homeassistant.config_entries import (
    ConfigEntryState,
    ConfigSubentry,
    ConfigSubentryData,
)
from homeassistant.const import (
    ATTR_DEVICE_CLASS,
    ATTR_FRIENDLY_NAME,
    CONF_DEVICE,
    CONF_ID,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr, entity_registry as er

DEVICE_ADDRESS = "DE:AD:BE:EF"
BUTTONS = [
    "event.living_room_button_a0",
    "event.living_room_button_a1",
    "event.living_room_button_b0",
    "event.living_room_button_b1",
]


async def _setup_rocker_switch(
    hass: HomeAssistant, device_id: str = DEVICE_ADDRESS, **data: Any
) -> MockConfigEntry:
    """Set up a gateway with a stored rocker switch."""
    config_entry = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_DEVICE: "/dev/ttyUSB0"},
        subentries_data=[
            ConfigSubentryData(
                data={
                    CONF_ID: device_id,
                    CONF_DEVICE_TYPE_ID: DEVICE_TYPE_ROCKER_SWITCH,
                    **data,
                },
                subentry_type=SUBENTRY_TYPE_DEVICE,
                title="Living Room",
                unique_id=device_id,
            )
        ],
    )
    config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    return config_entry


async def _observe(
    hass: HomeAssistant,
    mock_gateway: Mock,
    entity: str,
    event: str,
    device: str = DEVICE_ADDRESS,
) -> None:
    """Let the library report what a button of a device did."""
    mock_gateway.add_observation_callback.call_args.args[0](
        Observation(
            device=EURID(device), entity=entity, values={Observable.BUTTON_EVENT: event}
        )
    )
    await hass.async_block_till_done()


@pytest.mark.parametrize(
    ("button", "entity_id"),
    [
        pytest.param("a0", "event.living_room_button_a0", id="a0"),
        pytest.param("a1", "event.living_room_button_a1", id="a1"),
        pytest.param("b0", "event.living_room_button_b0", id="b0"),
        pytest.param("b1", "event.living_room_button_b1", id="b1"),
    ],
)
async def test_button_reports_its_events(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_gateway: Mock,
    button: str,
    entity_id: str,
) -> None:
    """Test that each button of a rocker switch has an event entity of its own."""
    await _setup_rocker_switch(hass)

    mock_gateway.add_device.assert_called_once_with(
        EURID(DEVICE_ADDRESS), DEVICE_TYPES[DEVICE_TYPE_ROCKER_SWITCH]
    )
    assert sorted(hass.states.async_entity_ids()) == BUTTONS
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == STATE_UNKNOWN
    assert state.attributes[ATTR_DEVICE_CLASS] == EventDeviceClass.BUTTON
    assert (
        state.attributes[ATTR_FRIENDLY_NAME] == f"Living Room Button {button.upper()}"
    )
    assert state.attributes[EventEntityCapabilityAttribute.EVENT_TYPES] == [
        ButtonEventType.PRESS_START,
        ButtonEventType.SINGLE_PRESS,
        ButtonEventType.LONG_PRESS_START,
        ButtonEventType.LONG_PRESS_END,
    ]
    entity = entity_registry.async_get(entity_id)
    assert entity is not None
    assert entity.unique_id == f"{DEVICE_ADDRESS}.{button}"

    await _observe(hass, mock_gateway, button, "pressed")

    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state != STATE_UNKNOWN
    assert (
        state.attributes[EventEntityStateAttribute.EVENT_TYPE]
        == ButtonEventType.PRESS_START
    )
    # the other buttons were not pressed
    assert [
        hass.states.get(other).state for other in BUTTONS if other != entity_id
    ] == [STATE_UNKNOWN] * 3


@pytest.mark.parametrize(
    ("event", "event_type"),
    [
        pytest.param("pressed", ButtonEventType.PRESS_START, id="pressed"),
        pytest.param("clicked", ButtonEventType.SINGLE_PRESS, id="clicked"),
        pytest.param("held", ButtonEventType.LONG_PRESS_START, id="held"),
        pytest.param("released", ButtonEventType.LONG_PRESS_END, id="released"),
    ],
)
async def test_event_types(
    hass: HomeAssistant, mock_gateway: Mock, event: str, event_type: str
) -> None:
    """Test that what the library tells of a button is a standard button event type."""
    await _setup_rocker_switch(hass)

    await _observe(hass, mock_gateway, "b0", event)

    state = hass.states.get("event.living_room_button_b0")
    assert state is not None
    assert state.attributes[EventEntityStateAttribute.EVENT_TYPE] == event_type


def test_every_event_of_the_library_has_an_event_type() -> None:
    """Test that no button event of the library is dropped."""
    assert set(BUTTON_EVENT_TYPES) == set(Observable.BUTTON_EVENT.possible_values)


async def test_event_the_library_does_not_know_yet_is_left_out(
    hass: HomeAssistant, mock_gateway: Mock
) -> None:
    """Test that an event without an event type does not break the entity."""
    await _setup_rocker_switch(hass)

    await _observe(hass, mock_gateway, "b0", "double_clicked")

    state = hass.states.get("event.living_room_button_b0")
    assert state is not None
    assert state.state == STATE_UNKNOWN


@pytest.mark.parametrize(
    ("entity", "device"),
    [
        pytest.param("b0", "DE:AD:BE:01", id="another_device"),
        pytest.param("rssi", DEVICE_ADDRESS, id="another_entity"),
    ],
)
async def test_button_ignores_other_observations(
    hass: HomeAssistant, mock_gateway: Mock, entity: str, device: str
) -> None:
    """Test that only the events of its own button reach an event entity."""
    await _setup_rocker_switch(hass)

    await _observe(hass, mock_gateway, entity, "pressed", device=device)

    assert [hass.states.get(button).state for button in BUTTONS] == [STATE_UNKNOWN] * 4


@pytest.mark.usefixtures("mock_gateway")
async def test_buttons_belong_to_a_device(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test that the buttons of a rocker switch are the entities of one device."""
    config_entry = await _setup_rocker_switch(hass)

    (subentry_id,) = config_entry.subentries
    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, DEVICE_ADDRESS), config_entry.entry_id
    )
    assert device is not None
    assert device.identifiers == {(DOMAIN, DEVICE_ADDRESS)}
    assert device.name == "Living Room"
    assert device.model == "Light and blind control – application style 1"
    assert device.serial_number == DEVICE_ADDRESS
    assert device.config_entry_id == config_entry.entry_id
    assert device.config_subentry_id == subentry_id
    assert (
        sorted(
            entity.entity_id
            for entity in er.async_entries_for_device(entity_registry, device.id)
        )
        == BUTTONS
    )


async def test_rocker_switch_from_yaml_has_its_binary_sensor_as_well(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    mock_gateway: Mock,
) -> None:
    """Test that a rocker switch that was imported from YAML reports in both ways.

    Its binary sensor still fires the `button_pressed` event; besides, the
    library decodes it, so that it has the event entities of its buttons.
    """
    events = async_capture_events(hass, "button_pressed")
    config_entry = await _setup_rocker_switch(hass, **{CONF_FROM_YAML: True})

    assert hass.states.async_entity_ids(BINARY_SENSOR_DOMAIN) == [
        "binary_sensor.living_room"
    ]
    assert sorted(hass.states.async_entity_ids(EVENT_DOMAIN)) == BUTTONS
    # the buttons are a device; the binary sensor keeps its name and stays out of it
    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, DEVICE_ADDRESS), config_entry.entry_id
    )
    assert device is not None
    assert (
        sorted(
            entity.entity_id
            for entity in er.async_entries_for_device(entity_registry, device.id)
        )
        == BUTTONS
    )

    mock_gateway.add_erp1_received_callback.call_args.args[0](
        ERP1Telegram(RORG.RORG_RPS, b"\x70", EURID(DEVICE_ADDRESS), status=0x30)
    )
    await _observe(hass, mock_gateway, "b0", "pressed")

    assert [event.data for event in events] == [
        {"id": [0xDE, 0xAD, 0xBE, 0xEF], "pushed": 1, "which": 0, "onoff": 0}
    ]
    state = hass.states.get("event.living_room_button_b0")
    assert state is not None
    assert (
        state.attributes[EventEntityStateAttribute.EVENT_TYPE]
        == ButtonEventType.PRESS_START
    )


async def test_event_follows_the_gateway_connection(
    hass: HomeAssistant, mock_gateway: Mock
) -> None:
    """Test that a button is unavailable while the dongle is not connected."""
    await _setup_rocker_switch(hass)

    def connection(status: str) -> Observation:
        return Observation(
            device=EURID("01:02:03:04"),
            entity="connection_status",
            values={Observable.CONNECTION_STATUS: status},
            source=ObservationSource.GATEWAY,
        )

    observe = mock_gateway.add_observation_callback.call_args.args[0]
    observe(connection("disconnected"))
    await hass.async_block_till_done()
    assert [hass.states.get(button).state for button in BUTTONS] == [
        STATE_UNAVAILABLE
    ] * 4

    observe(connection("connected"))
    await hass.async_block_till_done()
    assert [hass.states.get(button).state for button in BUTTONS] == [STATE_UNKNOWN] * 4


async def test_button_of_a_gateway_that_is_not_connected(
    hass: HomeAssistant, mock_gateway: Mock
) -> None:
    """Test that a button is unavailable from the start if the dongle is not there."""
    mock_gateway.is_connected = False

    await _setup_rocker_switch(hass)

    assert [hass.states.get(button).state for button in BUTTONS] == [
        STATE_UNAVAILABLE
    ] * 4


async def test_device_added_before_the_platforms_are_set_up(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, mock_gateway: Mock
) -> None:
    """Test that a device added while the entry is set up gets its buttons once."""
    mock_config_entry.add_to_hass(hass)
    forward_entry_setups = hass.config_entries.async_forward_entry_setups

    async def add_device_then_forward(*args: Any) -> None:
        hass.config_entries.async_add_subentry(
            mock_config_entry,
            ConfigSubentry(
                data=MappingProxyType(
                    {
                        CONF_ID: DEVICE_ADDRESS,
                        CONF_DEVICE_TYPE_ID: DEVICE_TYPE_ROCKER_SWITCH,
                    }
                ),
                subentry_type=SUBENTRY_TYPE_DEVICE,
                title="Living Room",
                unique_id=DEVICE_ADDRESS,
            ),
        )
        await forward_entry_setups(*args)

    with patch.object(
        hass.config_entries,
        "async_forward_entry_setups",
        side_effect=add_device_then_forward,
    ):
        await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert sorted(hass.states.async_entity_ids(EVENT_DOMAIN)) == BUTTONS
    mock_gateway.add_device.assert_called_once_with(
        EURID(DEVICE_ADDRESS), DEVICE_TYPES[DEVICE_TYPE_ROCKER_SWITCH]
    )


async def test_device_the_library_learns_of_later(
    hass: HomeAssistant, mock_gateway: Mock
) -> None:
    """Test that a device the library does not know yet is not given up.

    The platform leaves it out and adds its buttons when it is announced again,
    after the library was told about it.
    """
    with patch("homeassistant.components.enocean._async_register_devices"):
        config_entry = await _setup_rocker_switch(hass)
    assert not hass.states.async_entity_ids(EVENT_DOMAIN)

    (subentry,) = config_entry.subentries.values()
    hass.config_entries.async_update_subentry(config_entry, subentry, title="Hall")
    await hass.async_block_till_done()

    assert len(hass.states.async_entity_ids(EVENT_DOMAIN)) == 4
    mock_gateway.add_device.assert_called_once()


async def test_reloading_the_entry_keeps_the_buttons(
    hass: HomeAssistant, mock_gateway: Mock
) -> None:
    """Test that the new gateway of a reloaded entry is told the devices again."""
    config_entry = await _setup_rocker_switch(hass)

    await hass.config_entries.async_reload(config_entry.entry_id)
    await hass.async_block_till_done()

    assert config_entry.state is ConfigEntryState.LOADED
    assert mock_gateway.add_device.call_count == 2
    assert sorted(hass.states.async_entity_ids(EVENT_DOMAIN)) == BUTTONS
    await _observe(hass, mock_gateway, "a0", "clicked")
    state = hass.states.get("event.living_room_button_a0")
    assert state is not None
    assert (
        state.attributes[EventEntityStateAttribute.EVENT_TYPE]
        == ButtonEventType.SINGLE_PRESS
    )


async def test_renaming_a_device_renames_its_buttons(
    hass: HomeAssistant, device_registry: dr.DeviceRegistry, mock_gateway: Mock
) -> None:
    """Test that a renamed device renames its entities without reloading the entry."""
    config_entry = await _setup_rocker_switch(hass)

    (subentry,) = config_entry.subentries.values()
    hass.config_entries.async_update_subentry(config_entry, subentry, title="Hall")
    await hass.async_block_till_done()

    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, DEVICE_ADDRESS), config_entry.entry_id
    )
    assert device is not None
    assert device.name == "Hall"
    assert sorted(
        state.attributes[ATTR_FRIENDLY_NAME]
        for state in hass.states.async_all(EVENT_DOMAIN)
    ) == ["Hall Button A0", "Hall Button A1", "Hall Button B0", "Hall Button B1"]
    # the library keeps the device, and the gateway keeps running
    mock_gateway.add_device.assert_called_once()
    mock_gateway.remove_device.assert_not_called()
    assert mock_gateway.start.call_count == 1
    mock_gateway.stop.assert_not_called()


async def test_removing_a_device_removes_its_buttons(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    mock_gateway: Mock,
) -> None:
    """Test that the buttons of a removed device go, and the library forgets it."""
    config_entry = await _setup_rocker_switch(hass)
    assert len(hass.states.async_entity_ids(EVENT_DOMAIN)) == 4

    (subentry_id,) = config_entry.subentries
    hass.config_entries.async_remove_subentry(config_entry, subentry_id)
    await hass.async_block_till_done()

    assert not hass.states.async_entity_ids(EVENT_DOMAIN)
    assert not er.async_entries_for_config_entry(entity_registry, config_entry.entry_id)
    # only the device of the dongle is left
    assert [
        device.identifiers
        for device in dr.async_entries_for_config_entry(
            device_registry, config_entry.entry_id
        )
    ] == [{(DOMAIN, config_entry.entry_id)}]
    mock_gateway.remove_device.assert_called_once_with(EURID(DEVICE_ADDRESS))
    assert mock_gateway.start.call_count == 1
    mock_gateway.stop.assert_not_called()


async def test_device_with_an_id_no_device_can_have(
    hass: HomeAssistant, mock_gateway: Mock
) -> None:
    """Test that a stored ID that is no device address does not stop the setup.

    YAML took any four bytes as the ID of a binary sensor. Such a device is
    not decoded by the library; its binary sensor is there as before.
    """
    config_entry = await _setup_rocker_switch(
        hass, "FF:FF:FF:FF", **{CONF_FROM_YAML: True}
    )

    assert config_entry.state is ConfigEntryState.LOADED
    mock_gateway.add_device.assert_not_called()
    assert not hass.states.async_entity_ids(EVENT_DOMAIN)
    assert hass.states.async_entity_ids(BINARY_SENSOR_DOMAIN) == [
        "binary_sensor.living_room"
    ]
