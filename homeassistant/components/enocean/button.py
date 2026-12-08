"""Support for EnOcean buttons."""

from typing import override

from enocean_async import LearnTelegram

from homeassistant.components.button import ButtonEntity
from homeassistant.config_entries import ConfigSubentry
from homeassistant.const import CONF_ID, EntityCategory
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import EnOceanConfigEntry
from .const import (
    CONF_DEVICE_TYPE_ID,
    CONF_SENDER_SLOT,
    DEVICE_TYPE_ROCKER_SWITCH,
    SIGNAL_DEVICE_ADDED,
    SUBENTRY_TYPE_DEVICE,
    TEACH_IN_ACTIONS,
)
from .entity import EnOceanObservedEntity, device_address, sender_slots

# The dongle sends one telegram after the other
PARALLEL_UPDATES = 1


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: EnOceanConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the buttons of the configured devices."""
    added_subentry_ids: set[str] = set()

    gateway = config_entry.runtime_data

    @callback
    def async_add_device(subentry: ConfigSubentry) -> None:
        """Add the buttons of a device the library decodes, unless they were added."""
        if subentry.subentry_id in added_subentry_ids or subentry.data.get(
            CONF_DEVICE_TYPE_ID
        ) in (None, DEVICE_TYPE_ROCKER_SWITCH):
            return
        address = device_address(subentry.data[CONF_ID])
        if (device_spec := gateway.device_spec(address)) is None:
            return
        added_subentry_ids.add(subentry.subentry_id)
        # The button teaches a device in from the sender it was given. Without
        # one, the library would pick a sender that is stored nowhere.
        if sender_slots(gateway).get(subentry.data.get(CONF_SENDER_SLOT, "")) is None:
            return
        entities = [
            EnOceanTeachInButton(
                gateway, address, device_spec.device_type, subentry.title, entity.id
            )
            for entity in device_spec.entities
            if entity.actions and entity.actions <= TEACH_IN_ACTIONS
        ]
        if entities:
            async_add_entities(entities, config_subentry_id=subentry.subentry_id)

    for subentry in config_entry.get_subentries_of_type(SUBENTRY_TYPE_DEVICE):
        async_add_device(subentry)

    config_entry.async_on_unload(
        async_dispatcher_connect(hass, SIGNAL_DEVICE_ADDED, async_add_device)
    )


class EnOceanTeachInButton(EnOceanObservedEntity, ButtonEntity):
    """A button that teaches an actuator the sender it is sent to from.

    The actuator has to be in its learn mode. It needs this again after it was
    reset, or after the dongle was replaced by one with another base ID.
    """

    _attr_entity_category = EntityCategory.CONFIG
    _attr_translation_key = "teach_in"

    @override
    async def async_press(self) -> None:
        """Send the learn telegram of the actuator."""
        await self._async_send_command(LearnTelegram())
