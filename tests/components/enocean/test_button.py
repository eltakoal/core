"""Tests for the EnOcean button platform."""

from typing import Any
from unittest.mock import Mock

from enocean_async import (
    EURID,
    LearnTelegram,
    Observable,
    Observation,
    ObservationSource,
)
from enocean_async.gateway import SendResult
from enocean_async.protocol.esp3.response import ResponseCode, ResponseTelegram
import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.button import DOMAIN as BUTTON_DOMAIN, ButtonService
from homeassistant.components.enocean import DOMAIN
from homeassistant.components.enocean.const import (
    CONF_DEVICE_TYPE_ID,
    CONF_SENDER_SLOT,
    DEVICE_TYPE_ROCKER_SWITCH,
    SUBENTRY_TYPE_DEVICE,
)
from homeassistant.components.light import DOMAIN as LIGHT_DOMAIN
from homeassistant.config_entries import ConfigSubentryData
from homeassistant.const import (
    CONF_DEVICE,
    CONF_ID,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
    EntityCategory,
    TargetKey,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er

DEVICE_ADDRESS = "DE:AD:BE:EF"
TEACH_IN = "button.living_room_teach_in"


async def _setup_device(hass: HomeAssistant, **data: Any) -> MockConfigEntry:
    """Set up a gateway with a stored device."""
    config_entry = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_DEVICE: "/dev/ttyUSB0"},
        subentries_data=[
            ConfigSubentryData(
                data={CONF_ID: DEVICE_ADDRESS, **data},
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


async def _setup_actuator(hass: HomeAssistant, device_type_id: str) -> MockConfigEntry:
    """Set up a gateway with a stored actuator that was given a sender slot."""
    return await _setup_device(
        hass, **{CONF_DEVICE_TYPE_ID: device_type_id, CONF_SENDER_SLOT: "5"}
    )


async def _press(hass: HomeAssistant) -> None:
    """Press the button that teaches the actuator in."""
    await hass.services.async_call(
        BUTTON_DOMAIN,
        ButtonService.PRESS,
        {TargetKey.ENTITY_ID: TEACH_IN},
        blocking=True,
    )


@pytest.mark.parametrize(
    "device_type_id",
    [
        pytest.param("ELTAKO/FSR61NP", id="relay"),
        pytest.param("ELTAKO/FUD61NPN", id="dimmer"),
    ],
)
async def test_actuator_is_taught_in_again(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_gateway: Mock,
    device_type_id: str,
) -> None:
    """Test that an actuator has a button that sends its learn telegram.

    The actuator has to learn its sender again after it was reset.
    """
    await _setup_actuator(hass, device_type_id)

    assert hass.states.async_entity_ids(BUTTON_DOMAIN) == [TEACH_IN]
    assert hass.states.get(TEACH_IN).state == STATE_UNKNOWN
    entity = entity_registry.async_get(TEACH_IN)
    assert entity.unique_id == f"{DEVICE_ADDRESS}.learn_telegram"
    assert entity.entity_category is EntityCategory.CONFIG

    await _press(hass)

    mock_gateway.send_command.assert_awaited_once_with(
        EURID(DEVICE_ADDRESS), LearnTelegram()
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
async def test_failed_teach_in_is_reported(
    hass: HomeAssistant, mock_gateway: Mock, failure: dict[str, Any]
) -> None:
    """Test that a learn telegram the dongle did not send raises."""
    await _setup_actuator(hass, "ELTAKO/FSR61NP")
    mock_gateway.send_command.configure_mock(**failure)

    with pytest.raises(HomeAssistantError) as exc_info:
        await _press(hass)

    assert exc_info.value.translation_domain == DOMAIN
    assert exc_info.value.translation_key == "command_not_sent"


@pytest.mark.usefixtures("mock_gateway")
@pytest.mark.parametrize(
    "device",
    [
        pytest.param(
            {CONF_DEVICE_TYPE_ID: "NODON/SIN-2-1-01", CONF_SENDER_SLOT: "eurid"},
            id="actuator_that_is_addressed",
        ),
        pytest.param({CONF_DEVICE_TYPE_ID: "EEP/A5-02-05"}, id="sensor"),
        pytest.param(
            {CONF_DEVICE_TYPE_ID: DEVICE_TYPE_ROCKER_SWITCH}, id="rocker_switch"
        ),
        # the library would teach it in from a sender that is stored nowhere
        pytest.param(
            {CONF_DEVICE_TYPE_ID: "ELTAKO/FSR61NP"}, id="relay_without_a_sender"
        ),
        pytest.param(
            {CONF_DEVICE_TYPE_ID: "ELTAKO/FSR61NP", CONF_SENDER_SLOT: "200"},
            id="relay_with_a_sender_the_dongle_does_not_have",
        ),
        pytest.param(
            {
                LIGHT_DOMAIN: {
                    "light": {"name": "Dimmer", "sender_id": [0xFF, 0x80, 0x00, 0x01]}
                }
            },
            id="light_imported_from_yaml",
        ),
    ],
)
async def test_device_without_learn_telegram_has_no_button(
    hass: HomeAssistant, device: dict[str, Any]
) -> None:
    """Test that only a device which learns a sender can be taught in."""
    await _setup_device(hass, **device)

    assert hass.states.async_entity_ids()
    assert not hass.states.async_entity_ids(BUTTON_DOMAIN)


async def test_button_follows_the_gateway_connection(
    hass: HomeAssistant, mock_gateway: Mock
) -> None:
    """Test that no teach-in is offered while the dongle is not connected."""
    await _setup_actuator(hass, "ELTAKO/FSR61NP")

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
    assert hass.states.get(TEACH_IN).state == STATE_UNAVAILABLE

    observe(connection("connected"))
    await hass.async_block_till_done()
    assert hass.states.get(TEACH_IN).state == STATE_UNKNOWN
