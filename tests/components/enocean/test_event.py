"""Tests for the EnOcean event platform."""

from typing import Any
from unittest.mock import Mock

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
    EventEntityCapabilityAttribute,
    EventEntityStateAttribute,
)
from homeassistant.config_entries import ConfigSubentryData
from homeassistant.const import (
    ATTR_DEVICE_CLASS,
    CONF_DEVICE,
    CONF_ID,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr, entity_registry as er

DEVICE_ADDRESS = "DE:AD:BE:EF"
ROCKER = "ELTAKO/F4T55E"
PUSHBUTTON = "ELTAKO/F1T55E"
ROCKER_BUTTONS = [
    "event.living_room_button_a0",
    "event.living_room_button_a1",
    "event.living_room_button_b0",
    "event.living_room_button_b1",
]


async def _setup_device(
    hass: HomeAssistant, device_type_id: str, **data: Any
) -> MockConfigEntry:
    """Set up a gateway with a stored device."""
    config_entry = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_DEVICE: "/dev/ttyUSB0"},
        subentries_data=[
            ConfigSubentryData(
                data={
                    CONF_ID: DEVICE_ADDRESS,
                    CONF_DEVICE_TYPE_ID: device_type_id,
                    **data,
                },
                subentry_type=SUBENTRY_TYPE_DEVICE,
                title="Living Room",
                unique_id=DEVICE_ADDRESS,
            )
        ],
    )
    config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    return config_entry


async def _observe(
    hass: HomeAssistant, mock_gateway: Mock, entity: str, event: str, **kwargs: Any
) -> None:
    """Let the library report what a button of the device did."""
    mock_gateway.add_observation_callback.call_args.args[0](
        Observation(
            device=kwargs.pop("device", EURID(DEVICE_ADDRESS)),
            entity=entity,
            values={Observable.BUTTON_EVENT: event},
            **kwargs,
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
async def test_rocker_button_reports_its_events(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_gateway: Mock,
    button: str,
    entity_id: str,
) -> None:
    """Test that each button of a rocker switch has an event entity of its own."""
    await _setup_device(hass, ROCKER)

    assert sorted(hass.states.async_entity_ids(EVENT_DOMAIN)) == ROCKER_BUTTONS
    state = hass.states.get(entity_id)
    assert state.state == STATE_UNKNOWN
    assert state.attributes[ATTR_DEVICE_CLASS] == "button"
    assert state.attributes[EventEntityCapabilityAttribute.EVENT_TYPES] == [
        ButtonEventType.PRESS_START,
        ButtonEventType.SINGLE_PRESS,
        ButtonEventType.LONG_PRESS_START,
        ButtonEventType.LONG_PRESS_END,
    ]
    assert entity_registry.async_get(entity_id).unique_id == (
        f"{DEVICE_ADDRESS}.{button}"
    )

    await _observe(hass, mock_gateway, button, "pressed")

    state = hass.states.get(entity_id)
    assert state.state != STATE_UNKNOWN
    assert (
        state.attributes[EventEntityStateAttribute.EVENT_TYPE]
        == ButtonEventType.PRESS_START
    )
    # the other buttons were not pressed
    assert [
        hass.states.get(other).state for other in ROCKER_BUTTONS if other != entity_id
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
    await _setup_device(hass, ROCKER)

    await _observe(hass, mock_gateway, "b0", event)

    state = hass.states.get("event.living_room_button_b0")
    assert state.attributes[EventEntityStateAttribute.EVENT_TYPE] == event_type


def test_every_event_of_the_library_has_an_event_type() -> None:
    """Test that no button event of the library is dropped."""
    assert set(BUTTON_EVENT_TYPES) == set(Observable.BUTTON_EVENT.possible_values)


async def test_event_the_library_does_not_know_yet_is_left_out(
    hass: HomeAssistant, mock_gateway: Mock
) -> None:
    """Test that an event without an event type does not break the entity."""
    await _setup_device(hass, ROCKER)

    await _observe(hass, mock_gateway, "b0", "double_clicked")

    assert hass.states.get("event.living_room_button_b0").state == STATE_UNKNOWN


async def test_pushbutton_is_named_after_its_device(
    hass: HomeAssistant, entity_registry: er.EntityRegistry, mock_gateway: Mock
) -> None:
    """Test that a device with one button has one event entity."""
    await _setup_device(hass, PUSHBUTTON)

    assert hass.states.async_entity_ids() == ["event.living_room"]
    assert entity_registry.async_get("event.living_room").unique_id == (
        f"{DEVICE_ADDRESS}.button"
    )

    await _observe(hass, mock_gateway, "button", "clicked")

    state = hass.states.get("event.living_room")
    assert (
        state.attributes[EventEntityStateAttribute.EVENT_TYPE]
        == ButtonEventType.SINGLE_PRESS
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
    config_entry = await _setup_device(
        hass, DEVICE_TYPE_ROCKER_SWITCH, **{CONF_FROM_YAML: True}
    )

    assert hass.states.async_entity_ids(BINARY_SENSOR_DOMAIN) == [
        "binary_sensor.living_room"
    ]
    assert sorted(hass.states.async_entity_ids(EVENT_DOMAIN)) == ROCKER_BUTTONS
    mock_gateway.add_device.assert_called_once_with(
        EURID(DEVICE_ADDRESS),
        DEVICE_TYPES[DEVICE_TYPE_ROCKER_SWITCH],
        signal_entities=[],
    )
    # the buttons are a device; the binary sensor keeps its name and stays out of it
    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, DEVICE_ADDRESS), config_entry.entry_id
    )
    assert device is not None
    assert device.name == "Living Room"
    assert (
        sorted(
            entity.entity_id
            for entity in er.async_entries_for_device(entity_registry, device.id)
        )
        == ROCKER_BUTTONS
    )

    mock_gateway.add_erp1_received_callback.call_args.args[0](
        ERP1Telegram(RORG.RORG_RPS, b"\x70", EURID(DEVICE_ADDRESS), status=0x30)
    )
    await _observe(hass, mock_gateway, "b0", "pressed")

    assert [event.data for event in events] == [
        {"id": [0xDE, 0xAD, 0xBE, 0xEF], "pushed": 1, "which": 0, "onoff": 0}
    ]
    state = hass.states.get("event.living_room_button_b0")
    assert (
        state.attributes[EventEntityStateAttribute.EVENT_TYPE]
        == ButtonEventType.PRESS_START
    )


@pytest.mark.parametrize(
    "device_type_id",
    [
        pytest.param(ROCKER, id="rocker_of_the_catalog"),
        pytest.param(DEVICE_TYPE_ROCKER_SWITCH, id="generic_rocker_added_in_the_ui"),
    ],
)
async def test_rocker_switch_added_in_the_ui_has_no_binary_sensor(
    hass: HomeAssistant, mock_gateway: Mock, device_type_id: str
) -> None:
    """Test that only a rocker switch that came from YAML has the binary sensor.

    Without it, nothing fires the `button_pressed` event either.
    """
    events = async_capture_events(hass, "button_pressed")
    await _setup_device(hass, device_type_id)

    assert not hass.states.async_entity_ids(BINARY_SENSOR_DOMAIN)
    assert sorted(hass.states.async_entity_ids(EVENT_DOMAIN)) == ROCKER_BUTTONS
    mock_gateway.add_erp1_received_callback.call_args.args[0](
        ERP1Telegram(RORG.RORG_RPS, b"\x70", EURID(DEVICE_ADDRESS), status=0x30)
    )
    await hass.async_block_till_done()
    assert not events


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
    await _setup_device(hass, ROCKER)

    await _observe(hass, mock_gateway, entity, "pressed", device=EURID(device))

    assert [hass.states.get(button).state for button in ROCKER_BUTTONS] == [
        STATE_UNKNOWN
    ] * 4


@pytest.mark.usefixtures("mock_gateway")
@pytest.mark.parametrize(
    "device_type_id",
    [
        pytest.param("EEP/A5-02-05", id="sensor"),
        pytest.param("ELTAKO/FWS81", id="water_sensor"),
    ],
)
async def test_device_without_buttons_has_no_event_entity(
    hass: HomeAssistant, device_type_id: str
) -> None:
    """Test that only buttons get event entities."""
    await _setup_device(hass, device_type_id)

    assert hass.states.async_entity_ids()
    assert not hass.states.async_entity_ids(EVENT_DOMAIN)


async def test_event_follows_the_gateway_connection(
    hass: HomeAssistant, mock_gateway: Mock
) -> None:
    """Test that a button is unavailable while the dongle is not connected."""
    await _setup_device(hass, PUSHBUTTON)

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
    assert hass.states.get("event.living_room").state == STATE_UNAVAILABLE

    observe(connection("connected"))
    await hass.async_block_till_done()
    assert hass.states.get("event.living_room").state == STATE_UNKNOWN


async def test_removing_a_device_removes_its_event_entities(
    hass: HomeAssistant, entity_registry: er.EntityRegistry, mock_gateway: Mock
) -> None:
    """Test that the buttons of a removed device go, and the library forgets it."""
    config_entry = await _setup_device(hass, ROCKER)
    assert len(hass.states.async_entity_ids(EVENT_DOMAIN)) == 4

    (subentry_id,) = config_entry.subentries
    hass.config_entries.async_remove_subentry(config_entry, subentry_id)
    await hass.async_block_till_done()

    assert not hass.states.async_entity_ids(EVENT_DOMAIN)
    assert not er.async_entries_for_config_entry(entity_registry, config_entry.entry_id)
    mock_gateway.remove_device.assert_called_once_with(EURID(DEVICE_ADDRESS))
