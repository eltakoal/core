"""Support for EnOcean events."""

from typing import override

from enocean_async import DeviceAddress, DeviceType, Gateway, Observable, Observation

from homeassistant.components.event import (
    ButtonEventType,
    EventDeviceClass,
    EventEntity,
)
from homeassistant.config_entries import ConfigSubentry
from homeassistant.const import CONF_ID
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import EnOceanConfigEntry
from .const import CONF_DEVICE_TYPE_ID, SIGNAL_DEVICE_ADDED, SUBENTRY_TYPE_DEVICE
from .entity import EnOceanObservedEntity, device_address

# What the library tells of a button, as the standard event types of a button.
# It tells "clicked" when a button is let go before it counts as held, and
# "released" only after it was held.
BUTTON_EVENT_TYPES: dict[str, ButtonEventType] = {
    "pressed": ButtonEventType.PRESS_START,
    "clicked": ButtonEventType.SINGLE_PRESS,
    "held": ButtonEventType.LONG_PRESS_START,
    "released": ButtonEventType.LONG_PRESS_END,
}


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: EnOceanConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the event entities of the buttons of the configured devices."""
    added_subentry_ids: set[str] = set()

    gateway = config_entry.runtime_data

    @callback
    def async_add_device(subentry: ConfigSubentry) -> None:
        """Add the buttons of a device the library decodes, unless they were added."""
        if (
            subentry.subentry_id in added_subentry_ids
            or subentry.data.get(CONF_DEVICE_TYPE_ID) is None
        ):
            return
        address = device_address(subentry.data[CONF_ID])
        if (device_spec := gateway.device_spec(address)) is None:
            return
        added_subentry_ids.add(subentry.subentry_id)
        buttons = [
            entity.id
            for entity in device_spec.entities
            if Observable.BUTTON_EVENT in entity.observables
        ]
        if buttons:
            async_add_entities(
                [
                    EnOceanButtonEvent(
                        gateway,
                        address,
                        device_spec.device_type,
                        subentry.title,
                        button,
                        # an only button is named after its device
                        named=len(buttons) > 1,
                    )
                    for button in buttons
                ],
                config_subentry_id=subentry.subentry_id,
            )

    for subentry in config_entry.get_subentries_of_type(SUBENTRY_TYPE_DEVICE):
        async_add_device(subentry)

    config_entry.async_on_unload(
        async_dispatcher_connect(hass, SIGNAL_DEVICE_ADDED, async_add_device)
    )


class EnOceanButtonEvent(EnOceanObservedEntity, EventEntity):
    """A button of a pushbutton or rocker switch the enocean-async library decodes.

    The library tells whether the button was pressed, clicked, held or released.
    """

    _attr_device_class = EventDeviceClass.BUTTON
    _attr_event_types = list(BUTTON_EVENT_TYPES.values())
    _attr_translation_key = "button"

    def __init__(
        self,
        gateway: Gateway,
        address: DeviceAddress,
        device_type: DeviceType,
        device_name: str,
        entity_key: str,
        *,
        named: bool,
    ) -> None:
        """Initialize the button; it is named if its device has several."""
        super().__init__(gateway, address, device_type, device_name, entity_key)
        if named:
            self._attr_translation_placeholders = {"button": entity_key.upper()}
        else:
            self._attr_name = None

    @override
    def _update_from_observation(self, observation: Observation) -> None:
        """Report what the button did."""
        event = observation.values.get(Observable.BUTTON_EVENT)
        if (event_type := BUTTON_EVENT_TYPES.get(event)) is not None:
            self._trigger_event(event_type)
