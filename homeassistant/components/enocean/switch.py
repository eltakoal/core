"""Support for EnOcean switches."""

from typing import Any, override

from enocean_async import (
    EEP,
    EEP_SPECIFICATIONS,
    CentralSwitch,
    DeviceAddress,
    DeviceType,
    Gateway,
    Instructable,
    Observable,
    Observation,
    SetSwitchOutput,
)
from enocean_async.address import Address
from enocean_async.eep.handler import EEPHandler
from enocean_async.eep.message import EEPMessage
from enocean_async.protocol.erp1.telegram import ERP1Telegram
from enocean_async.protocol.esp3.packet import ESP3PacketType
import probatio

from homeassistant.components.switch import (
    PLATFORM_SCHEMA as SWITCH_PLATFORM_SCHEMA,
    SwitchEntity,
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

from . import EnOceanConfigEntry
from .const import (
    CONF_DEVICE_TYPE_ID,
    DEVICE_TYPE_ROCKER_SWITCH,
    DOMAIN,
    LOGGER,
    SIGNAL_DEVICE_ADDED,
    SUBENTRY_TYPE_DEVICE,
    SWITCH_ACTIONS,
)
from .entity import EnOceanEntity, EnOceanObservedEntity, combine_hex, device_address
from .yaml_import import async_import_yaml_entity

# The dongle sends one telegram after the other
PARALLEL_UPDATES = 1

CONF_CHANNEL = "channel"
DEFAULT_NAME = "EnOcean Switch"

PLATFORM_SCHEMA = SWITCH_PLATFORM_SCHEMA.extend(
    {
        probatio.Required(CONF_ID): probatio.All(
            probatio.EnsureList(), [probatio.Coerce(int)]
        ),
        probatio.Optional(CONF_NAME, default=DEFAULT_NAME): cv.string,
        probatio.Optional(CONF_CHANNEL, default=0): cv.positive_int,
    }
)


def generate_unique_id(dev_id: list[int], channel: int) -> str:
    """Generate a valid unique id."""
    return f"{combine_hex(dev_id)}-{channel}"


def _migrate_to_new_unique_id(hass: HomeAssistant, dev_id, channel) -> None:
    """Migrate old unique ids to new unique ids."""
    old_unique_id = f"{combine_hex(dev_id)}"

    ent_reg = er.async_get(hass)
    entity_id = ent_reg.async_get_entity_id(Platform.SWITCH, DOMAIN, old_unique_id)

    if entity_id is not None:
        new_unique_id = generate_unique_id(dev_id, channel)
        try:
            ent_reg.async_update_entity(entity_id, new_unique_id=new_unique_id)
        except ValueError:
            LOGGER.warning(
                "Skip migration of id [%s] to [%s] because it already exists",
                old_unique_id,
                new_unique_id,
            )
        else:
            LOGGER.debug(
                "Migrating unique_id from [%s] to [%s]",
                old_unique_id,
                new_unique_id,
            )


async def async_setup_platform(
    hass: HomeAssistant,
    config: ConfigType,
    async_add_entities: AddEntitiesCallback,
    discovery_info: DiscoveryInfoType | None = None,
) -> None:
    """Import a switch configured in YAML into the config entry."""
    channel: int = config[CONF_CHANNEL]
    dev_id: list[int] = config[CONF_ID]

    _migrate_to_new_unique_id(hass, dev_id, channel)
    async_import_yaml_entity(
        hass, Platform.SWITCH, dev_id, config[CONF_NAME], str(channel), {}
    )


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: EnOceanConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the switches of the configured devices."""
    added_subentry_ids: set[str] = set()
    added_channels: set[tuple[str, str]] = set()

    gateway = config_entry.runtime_data

    def observed_switches(subentry: ConfigSubentry) -> list[EnOceanObservedSwitch]:
        """Return the switches of a device the library decodes, once."""
        if subentry.subentry_id in added_subentry_ids or subentry.data.get(
            CONF_DEVICE_TYPE_ID
        ) in (None, DEVICE_TYPE_ROCKER_SWITCH):
            return []
        address = device_address(subentry.data[CONF_ID])
        if (device_spec := gateway.device_spec(address)) is None:
            return []
        added_subentry_ids.add(subentry.subentry_id)
        # an entity that also takes other commands, such as dimming, is no switch
        entities = [
            entity
            for entity in device_spec.entities
            if entity.actions and entity.actions <= SWITCH_ACTIONS
        ]
        return [
            EnOceanObservedSwitch(
                gateway,
                address,
                device_spec.device_type,
                subentry.title,
                entity.id,
                is_relay=Instructable.CENTRAL_SWITCH in entity.actions,
                # an only switch is named after its device
                channel=channel if len(entities) > 1 else None,
            )
            for channel, entity in enumerate(entities, start=1)
        ]

    def yaml_switches(subentry: ConfigSubentry) -> list[EnOceanSwitch]:
        """Return the switches of a device that came from YAML, each of them once."""
        channels = {
            channel: settings
            for channel, settings in subentry.data.get(Platform.SWITCH, {}).items()
            if (subentry.subentry_id, channel) not in added_channels
        }
        added_channels.update((subentry.subentry_id, channel) for channel in channels)
        dev_id = Address(subentry.data[CONF_ID]).bytelist
        return [
            EnOceanSwitch(dev_id, settings[CONF_NAME], int(channel))
            for channel, settings in channels.items()
        ]

    @callback
    def async_add_device(subentry: ConfigSubentry) -> None:
        """Add the switches of a device, unless they were added before."""
        entities = [*observed_switches(subentry), *yaml_switches(subentry)]
        if entities:
            async_add_entities(entities, config_subentry_id=subentry.subentry_id)

    for subentry in config_entry.get_subentries_of_type(SUBENTRY_TYPE_DEVICE):
        async_add_device(subentry)

    config_entry.async_on_unload(
        async_dispatcher_connect(hass, SIGNAL_DEVICE_ADDED, async_add_device)
    )


class EnOceanObservedSwitch(EnOceanObservedEntity, SwitchEntity, RestoreEntity):
    """A relay or an output of an actuator the enocean-async library decodes."""

    def __init__(
        self,
        gateway: Gateway,
        address: DeviceAddress,
        device_type: DeviceType,
        device_name: str,
        entity_key: str,
        *,
        is_relay: bool,
        channel: int | None,
    ) -> None:
        """Initialize the switch; the channel names one of several of a device."""
        super().__init__(gateway, address, device_type, device_name, entity_key)
        self._is_relay = is_relay
        if channel is None:
            self._attr_name = None
        else:
            self._attr_translation_key = "channel"
            self._attr_translation_placeholders = {"channel": str(channel)}

    @override
    async def async_added_to_hass(self) -> None:
        """Restore the last state: an actuator may report only when it is switched."""
        last_state = await self.async_get_last_state()
        if last_state is not None and last_state.state in (STATE_ON, STATE_OFF):
            self._attr_is_on = last_state.state == STATE_ON
        await super().async_added_to_hass()

    @override
    def _update_from_observation(self, observation: Observation) -> None:
        """Take the state the actuator reports."""
        if (value := observation.values.get(Observable.SWITCH_STATE)) is not None:
            self._attr_is_on = bool(value)

    @override
    async def async_turn_on(self, **kwargs: Any) -> None:
        """Turn on the switch."""
        await self._async_switch(True)

    @override
    async def async_turn_off(self, **kwargs: Any) -> None:
        """Turn off the switch."""
        await self._async_switch(False)

    async def _async_switch(self, is_on: bool) -> None:
        """Switch the actuator, and show the new state until it reports its own."""
        if self._is_relay:
            await self._async_send_command(
                CentralSwitch(switch_on=is_on, entity_id=self._entity_key)
            )
        else:
            await self._async_send_command(
                SetSwitchOutput(
                    output_value=100 if is_on else 0, entity_id=self._entity_key
                )
            )
        self._attr_is_on = is_on
        self.async_write_ha_state()


class EnOceanSwitch(EnOceanEntity, SwitchEntity):
    """Representation of an EnOcean switch device."""

    _attr_is_on = False

    def __init__(self, dev_id: list[int], dev_name: str, channel: int) -> None:
        """Initialize the EnOcean switch device."""
        super().__init__(dev_id)
        self._light = None
        self.channel: int = channel
        self._attr_unique_id = generate_unique_id(dev_id, channel)
        self._attr_name = dev_name

    @override
    def turn_on(self, **kwargs: Any) -> None:
        """Turn on the switch."""
        if not self.address:
            return

        optional = [0x03]
        optional.extend(self.address.bytelist)
        optional.extend([0xFF, 0x00])
        self.send_command(
            data=[0xD2, 0x01, self.channel & 0xFF, 0x64, 0x00, 0x00, 0x00, 0x00, 0x00],
            optional=optional,
            packet_type=ESP3PacketType(0x01),
        )
        self._attr_is_on = True

    @override
    def turn_off(self, **kwargs: Any) -> None:
        """Turn off the switch."""
        if not self.address:
            return
        optional = [0x03]
        optional.extend(self.address.bytelist)
        optional.extend([0xFF, 0x00])
        self.send_command(
            data=[0xD2, 0x01, self.channel & 0xFF, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00],
            optional=optional,
            packet_type=ESP3PacketType(0x01),
        )
        self._attr_is_on = False

    @override
    def value_changed(self, telegram: ERP1Telegram) -> None:
        """Update the internal state of the switch."""
        if telegram.rorg == 0xA5:
            # power meter telegram, turn on if > 1 watts
            if (eep := EEP_SPECIFICATIONS.get(EEP("A5-12-01"))) is None:
                LOGGER.warning("EEP A5-12-01 cannot be decoded")
                return

            msg: EEPMessage = EEPHandler(eep).decode(telegram)

            if "DT" in msg.raw and msg.raw["DT"] == 1:
                # this packet reports the current value
                raw_val = msg.raw["MR"]
                divisor = msg.raw["DIV"]
                watts = raw_val / (10**divisor)
                if watts > 1:
                    self._attr_is_on = True
                    self.schedule_update_ha_state()

        elif telegram.rorg == 0xD2:
            # actuator status telegram
            if (eep := EEP_SPECIFICATIONS.get(EEP("D2-01-01"))) is None:
                LOGGER.warning("EEP D2-01-01 cannot be decoded")
                return

            msg = EEPHandler(eep).decode(telegram)
            if msg.raw["CMD"] == 4:
                channel = msg.raw["I/O"]
                output = msg.raw["OV"]
                if channel == self.channel:
                    self._attr_is_on = output > 0
                    self.schedule_update_ha_state()
