"""Support for EnOcean light sources."""

import math
from typing import Any, override

from enocean_async import (
    CentralDim,
    CentralDimOff,
    DeviceAddress,
    DeviceType,
    Gateway,
    Observable,
    Observation,
)
from enocean_async.address import Address
from enocean_async.protocol.erp1.telegram import ERP1Telegram
from enocean_async.protocol.esp3.packet import ESP3PacketType
import probatio

from homeassistant.components.light import (
    PLATFORM_SCHEMA as LIGHT_PLATFORM_SCHEMA,
    ColorMode,
    LightEntity,
    LightServiceArgument,
)
from homeassistant.config_entries import ConfigSubentry
from homeassistant.const import CONF_ID, CONF_NAME, STATE_OFF, STATE_ON, Platform
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import config_validation as cv, entity_registry as er
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import (
    AddConfigEntryEntitiesCallback,
    AddEntitiesCallback,
)
from homeassistant.helpers.restore_state import RestoreEntity
from homeassistant.helpers.typing import ConfigType, DiscoveryInfoType
from homeassistant.util.color import brightness_to_value, value_to_brightness

from . import EnOceanConfigEntry
from .const import (
    CONF_DEVICE_TYPE_ID,
    DATA_YAML_SENDERS,
    DEVICE_TYPE_ROCKER_SWITCH,
    DOMAIN,
    LIGHT_ACTIONS,
    SIGNAL_DEVICE_ADDED,
    SUBENTRY_TYPE_DEVICE,
)
from .entity import EnOceanEntity, EnOceanObservedEntity, combine_hex, device_address
from .yaml_import import async_import_yaml_entity, async_report_yaml_light_without_id

# The dongle sends one telegram after the other
PARALLEL_UPDATES = 1

CONF_SENDER_ID = "sender_id"

DEFAULT_NAME = "EnOcean Light"

# A device has one light; this is its key among the entities stored with the device
YAML_LIGHT = "light"

# A dimmer takes its dimming value in percent; 0 % is off
DIMMING_RANGE = (1, 100)

# The unique ID of the entity of a light that has no ID in YAML
UNIQUE_ID_WITHOUT_ID = str(combine_hex([]))

PLATFORM_SCHEMA = LIGHT_PLATFORM_SCHEMA.extend(
    {
        probatio.Optional(CONF_ID, default=[]): probatio.All(
            probatio.EnsureList(), [probatio.Coerce(int)]
        ),
        probatio.Required(CONF_SENDER_ID): probatio.All(
            probatio.EnsureList(), [probatio.Coerce(int)]
        ),
        probatio.Optional(CONF_NAME, default=DEFAULT_NAME): cv.string,
    }
)


@callback
def _async_create_yaml_light(
    hass: HomeAssistant, sender_id: list[int], dev_id: list[int], dev_name: str
) -> EnOceanLight:
    """Return a light that sends its telegrams itself, as configured in YAML.

    No device that is taught in gets the sender the dimmer of this light learned.
    """
    hass.data.setdefault(DATA_YAML_SENDERS, set()).add(combine_hex(sender_id))
    return EnOceanLight(sender_id, dev_id, dev_name)


@callback
def _async_keep_entity_of_light_without_id(
    hass: HomeAssistant, dev_id: list[int], dev_name: str
) -> None:
    """Give the entity of a light that had no ID in YAML the unique ID of its dimmer.

    A light whose YAML entry got the ID of its dimmer keeps its entity that way,
    instead of getting a new one. It is recognized by its name.
    """
    entity_registry = er.async_get(hass)
    unique_id = str(combine_hex(dev_id))
    if entity_registry.async_get_entity_id(Platform.LIGHT, DOMAIN, unique_id):
        return
    entity_id = entity_registry.async_get_entity_id(
        Platform.LIGHT, DOMAIN, UNIQUE_ID_WITHOUT_ID
    )
    if entity_id is None or (entity := entity_registry.async_get(entity_id)) is None:
        return
    if entity.config_entry_id is None and entity.original_name == dev_name:
        entity_registry.async_update_entity(entity_id, new_unique_id=unique_id)


async def async_setup_platform(
    hass: HomeAssistant,
    config: ConfigType,
    async_add_entities: AddEntitiesCallback,
    discovery_info: DiscoveryInfoType | None = None,
) -> None:
    """Import a light configured in YAML into the config entry.

    A light without the ID of its dimmer cannot be stored as a device. It only
    sends, and stays a YAML light.
    """
    sender_id: list[int] = config[CONF_SENDER_ID]
    dev_name: str = config[CONF_NAME]
    dev_id: list[int] = config[CONF_ID]

    try:
        device_address(dev_id)
    except ValueError:
        async_report_yaml_light_without_id(hass, sender_id, dev_name)
        async_add_entities(
            [_async_create_yaml_light(hass, sender_id, dev_id, dev_name)]
        )
        return
    _async_keep_entity_of_light_without_id(hass, dev_id, dev_name)
    async_import_yaml_entity(
        hass, Platform.LIGHT, dev_id, dev_name, YAML_LIGHT, {CONF_SENDER_ID: sender_id}
    )


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: EnOceanConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the lights of the configured devices."""
    added_subentry_ids: set[str] = set()
    added_yaml_lights: set[str] = set()

    gateway = config_entry.runtime_data

    def observed_lights(subentry: ConfigSubentry) -> list[EnOceanObservedLight]:
        """Return the lights of a device the library decodes, once."""
        if subentry.subentry_id in added_subentry_ids or subentry.data.get(
            CONF_DEVICE_TYPE_ID
        ) in (None, DEVICE_TYPE_ROCKER_SWITCH):
            return []
        address = device_address(subentry.data[CONF_ID])
        if (device_spec := gateway.device_spec(address)) is None:
            return []
        added_subentry_ids.add(subentry.subentry_id)
        # the entities through which a dimmer reports whether it is on
        state_keys = {
            entity.id
            for entity in device_spec.entities
            if Observable.SWITCH_STATE in entity.observables and not entity.actions
        }
        return [
            EnOceanObservedLight(
                gateway,
                address,
                device_spec.device_type,
                subentry.title,
                entity.id,
                state_keys,
            )
            for entity in device_spec.entities
            # an entity that also takes other commands, such as switching, is no light
            if entity.actions and entity.actions <= LIGHT_ACTIONS
        ]

    def yaml_lights(subentry: ConfigSubentry) -> list[EnOceanLight]:
        """Return the light of a device that came from YAML, once."""
        settings = subentry.data.get(Platform.LIGHT, {}).get(YAML_LIGHT)
        if settings is None or subentry.subentry_id in added_yaml_lights:
            return []
        added_yaml_lights.add(subentry.subentry_id)
        return [
            _async_create_yaml_light(
                hass,
                settings[CONF_SENDER_ID],
                Address(subentry.data[CONF_ID]).bytelist,
                settings[CONF_NAME],
            )
        ]

    @callback
    def async_add_device(subentry: ConfigSubentry) -> None:
        """Add the lights of a device, unless they were added before."""
        entities = [*observed_lights(subentry), *yaml_lights(subentry)]
        if entities:
            async_add_entities(entities, config_subentry_id=subentry.subentry_id)

    for subentry in config_entry.get_subentries_of_type(SUBENTRY_TYPE_DEVICE):
        async_add_device(subentry)

    config_entry.async_on_unload(
        async_dispatcher_connect(hass, SIGNAL_DEVICE_ADDED, async_add_device)
    )


class EnOceanObservedLight(EnOceanObservedEntity, LightEntity, RestoreEntity):
    """A dimmer the enocean-async library decodes."""

    _attr_color_mode = ColorMode.BRIGHTNESS
    _attr_supported_color_modes = {ColorMode.BRIGHTNESS}
    _attr_name = None

    def __init__(
        self,
        gateway: Gateway,
        address: DeviceAddress,
        device_type: DeviceType,
        device_name: str,
        entity_key: str,
        state_keys: set[str],
    ) -> None:
        """Initialize the light, which also follows the on/off state of its dimmer."""
        super().__init__(gateway, address, device_type, device_name, entity_key)
        self._observed_keys |= state_keys

    @override
    async def async_added_to_hass(self) -> None:
        """Restore the last state: a dimmer only reports when it is switched."""
        last_state = await self.async_get_last_state()
        if last_state is not None and last_state.state in (STATE_ON, STATE_OFF):
            self._attr_is_on = last_state.state == STATE_ON
            self._attr_brightness = last_state.attributes.get(
                LightServiceArgument.BRIGHTNESS
            )
        await super().async_added_to_hass()

    @override
    def _update_from_observation(self, observation: Observation) -> None:
        """Take what the dimmer reports: whether it is on, and its dimming value.

        A dimmer that is off may report the value 0; the light keeps its brightness.
        """
        if (is_on := observation.values.get(Observable.SWITCH_STATE)) is not None:
            self._attr_is_on = bool(is_on)
        if value := observation.values.get(Observable.OUTPUT_VALUE):
            self._attr_brightness = value_to_brightness(DIMMING_RANGE, value)

    @override
    async def async_turn_on(self, **kwargs: Any) -> None:
        """Dim the light to a brightness: the given one, its last one, or fully."""
        brightness: int = (
            kwargs.get(LightServiceArgument.BRIGHTNESS) or self._attr_brightness or 255
        )
        await self._async_send_command(
            CentralDim(
                dim_value=max(1, round(brightness_to_value(DIMMING_RANGE, brightness))),
                entity_id=self._entity_key,
            )
        )
        self._attr_brightness = brightness
        self._attr_is_on = True
        self.async_write_ha_state()

    @override
    async def async_turn_off(self, **kwargs: Any) -> None:
        """Turn the light off; the dimmer then reports that it is off."""
        await self._async_send_command(CentralDimOff(entity_id=self._entity_key))
        self._attr_is_on = False
        self.async_write_ha_state()


class EnOceanLight(EnOceanEntity, LightEntity):
    """Representation of an EnOcean light source."""

    _attr_color_mode = ColorMode.BRIGHTNESS
    _attr_supported_color_modes = {ColorMode.BRIGHTNESS}
    _attr_brightness = 50
    _attr_is_on = False

    def __init__(self, sender_id: list[int], dev_id: list[int], dev_name: str) -> None:
        """Initialize the EnOcean light source."""
        super().__init__(dev_id)
        self._sender_id = sender_id
        self._attr_unique_id = str(combine_hex(dev_id))
        self._attr_name = dev_name

    @override
    def turn_on(self, **kwargs: Any) -> None:
        """Turn the light source on or sets a specific dimmer value."""
        if (brightness := kwargs.get(LightServiceArgument.BRIGHTNESS)) is not None:
            self._attr_brightness = brightness

        bval = math.floor(self._attr_brightness / 256.0 * 100.0)
        if bval == 0:
            bval = 1
        command = [0xA5, 0x02, bval, 0x01, 0x09]
        command.extend(self._sender_id)
        command.extend([0x00])
        packet_type = ESP3PacketType(0x01)
        self.send_command(command, [], packet_type)
        self._attr_is_on = True

    @override
    def turn_off(self, **kwargs: Any) -> None:
        """Turn the light source off."""
        command = [0xA5, 0x02, 0x00, 0x01, 0x09]
        command.extend(self._sender_id)
        command.extend([0x00])
        packet_type = ESP3PacketType(0x01)
        self.send_command(command, [], packet_type)
        self._attr_is_on = False

    @override
    def value_changed(self, telegram: ERP1Telegram) -> None:
        """Update the internal state of this device.

        Dimmer devices like Eltako FUD61 send telegram in different RORGs.
        We only care about the 4BS (0xA5).
        """
        if telegram.rorg == 0xA5 and telegram.telegram_data[0] == 0x02:
            val = telegram.telegram_data[1]
            self._attr_brightness = math.floor(val / 100.0 * 256.0)
            self._attr_is_on = bool(val != 0)
            self.schedule_update_ha_state()
