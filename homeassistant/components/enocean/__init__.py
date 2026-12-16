"""Support for EnOcean devices."""

from functools import partial
from typing import TYPE_CHECKING

from enocean_async import (
    DEVICE_TYPES,
    DeviceAddress,
    Entity,
    Gateway,
    Observation,
    SerialProtocol,
)
import probatio

from homeassistant.config_entries import SOURCE_IMPORT, ConfigEntry, ConfigSubentry
from homeassistant.const import CONF_DEVICE, CONF_ID
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryNotReady
from homeassistant.helpers import config_validation as cv, device_registry as dr
from homeassistant.helpers.dispatcher import (
    async_dispatcher_connect,
    async_dispatcher_send,
)
from homeassistant.helpers.typing import ConfigType

from .const import (
    CONF_DEVICE_TYPE_ID,
    CONF_LOWEST_SENDER_SLOT,
    CONF_PROTOCOL,
    CONF_SENDER_SLOT,
    CONF_SIGNAL_ENTITIES,
    DOMAIN,
    PLATFORMS,
    SIGNAL_DEVICE_ADDED,
    SIGNAL_DEVICE_UPDATED,
    SIGNAL_ENTITY_ADDED,
    SIGNAL_OBSERVATION,
    SIGNAL_RECEIVE_MESSAGE,
    SIGNAL_SEND_MESSAGE,
    SUBENTRY_TYPE_DEVICE,
    TEACH_IN_SENDER_SLOTS,
)
from .entity import device_address, sender_slots

type EnOceanConfigEntry = ConfigEntry[Gateway]

CONFIG_SCHEMA = probatio.Schema(
    {DOMAIN: probatio.Schema({probatio.Required(CONF_DEVICE): cv.string})},
    extra=probatio.ALLOW_EXTRA,
)


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Set up the EnOcean component."""
    # support for text-based configuration (legacy)
    if DOMAIN not in config:
        return True

    if hass.config_entries.async_entries(DOMAIN):
        # We can only have one gateway. If there is already one in the config,
        # there is no need to import the yaml based config.
        return True

    hass.async_create_task(
        hass.config_entries.flow.async_init(
            DOMAIN, context={"source": SOURCE_IMPORT}, data=config[DOMAIN]
        )
    )

    return True


async def async_setup_entry(
    hass: HomeAssistant, config_entry: EnOceanConfigEntry
) -> None:
    """Set up an EnOcean gateway for the given entry."""
    gateway = Gateway(
        port=config_entry.data[CONF_DEVICE],
        protocol=SerialProtocol(
            config_entry.data.get(CONF_PROTOCOL, SerialProtocol.ESP3)
        ),
    )

    gateway.add_erp1_received_callback(
        lambda packet: async_dispatcher_send(hass, SIGNAL_RECEIVE_MESSAGE, packet)
    )
    gateway.add_observation_callback(
        lambda observation: async_dispatcher_send(hass, SIGNAL_OBSERVATION, observation)
    )
    gateway.add_device_entity_added_callback(
        partial(_async_remember_entity, hass, config_entry)
    )

    try:
        await gateway.start()
    except ConnectionError as err:
        await gateway.stop()
        raise ConfigEntryNotReady(f"Failed to start EnOcean gateway: {err}") from err

    config_entry.runtime_data = gateway
    # Also stops the gateway if the rest of the setup fails
    config_entry.async_on_unload(gateway.stop)
    _async_register_devices(config_entry)

    # Identified by the entry, so a replaced module updates the same device
    version_info = gateway.version_info
    if TYPE_CHECKING:
        assert version_info is not None
    eurid = version_info.eurid
    dr.async_get(hass).async_get_or_create(
        config_entry_id=config_entry.entry_id,
        identifiers={(DOMAIN, config_entry.entry_id)},
        name=config_entry.title,
        serial_number=str(eurid) if eurid is not None else None,
        sw_version=version_info.app_version.version_string,
    )

    config_entry.async_on_unload(
        async_dispatcher_connect(hass, SIGNAL_SEND_MESSAGE, gateway.send_esp3_packet)
    )
    # Before the platforms are set up: a device added in the meantime is announced
    config_entry.async_on_unload(
        config_entry.add_update_listener(_async_update_listener)
    )

    await hass.config_entries.async_forward_entry_setups(config_entry, PLATFORMS)


def _decoded_devices(
    config_entry: EnOceanConfigEntry,
) -> dict[DeviceAddress, ConfigSubentry]:
    """Return the devices of the entry whose telegrams the gateway decodes."""
    return {
        device_address(subentry.data[CONF_ID]): subentry
        for subentry in config_entry.get_subentries_of_type(SUBENTRY_TYPE_DEVICE)
        if subentry.data.get(CONF_DEVICE_TYPE_ID) is not None
    }


@callback
def _async_register_devices(config_entry: EnOceanConfigEntry) -> None:
    """Tell the gateway which devices of the entry it decodes the telegrams of.

    A device that was removed from the entry is removed from the gateway.
    """
    gateway = config_entry.runtime_data
    devices = _decoded_devices(config_entry)
    for address in set(gateway.device_specs) - set(devices):
        gateway.remove_device(address)
    senders = sender_slots(gateway)
    for address, subentry in devices.items():
        if gateway.device_spec(address) is not None:
            continue
        device_type = DEVICE_TYPES[subentry.data[CONF_DEVICE_TYPE_ID]]
        signal_entities = subentry.data.get(CONF_SIGNAL_ENTITIES, [])
        # An actuator is sent to from the sender it was added with. The dongle
        # does not have that sender if it was replaced by one with fewer senders.
        if (sender := senders.get(subentry.data.get(CONF_SENDER_SLOT, ""))) is None:
            gateway.add_device(address, device_type, signal_entities=signal_entities)
        else:
            gateway.add_device(
                address, device_type, sender=sender, signal_entities=signal_entities
            )


@callback
def _async_remember_entity(
    hass: HomeAssistant,
    config_entry: EnOceanConfigEntry,
    address: DeviceAddress,
    entity: Entity,
    observation: Observation,
) -> None:
    """Store an entity a device got after it was added, and announce it.

    A device gets one the first time it reports a reading such as its energy
    level. The observation is that reading: the entity is only added later.
    """
    if (subentry := _decoded_devices(config_entry).get(address)) is None:
        return
    signal_entities = {*subentry.data.get(CONF_SIGNAL_ENTITIES, []), entity.id}
    hass.config_entries.async_update_subentry(
        config_entry,
        subentry,
        data={**subentry.data, CONF_SIGNAL_ENTITIES: sorted(signal_entities)},
    )
    async_dispatcher_send(hass, SIGNAL_ENTITY_ADDED, subentry, entity, observation)


async def _async_update_listener(
    hass: HomeAssistant, config_entry: EnOceanConfigEntry
) -> None:
    """Tell the gateway and the platforms about the devices of the entry.

    A device that was added gets its entities without a reload, which would
    close and open the serial port. The platforms skip the devices they know;
    entities named after their device take its new title.
    """
    _async_register_devices(config_entry)
    _async_remember_sender_slots(hass, config_entry)
    _async_rename_devices(hass, config_entry)
    for subentry in config_entry.get_subentries_of_type(SUBENTRY_TYPE_DEVICE):
        async_dispatcher_send(hass, SIGNAL_DEVICE_ADDED, subentry)
        async_dispatcher_send(
            hass, SIGNAL_DEVICE_UPDATED.format(subentry.subentry_id), subentry
        )


@callback
def _async_remember_sender_slots(
    hass: HomeAssistant, config_entry: EnOceanConfigEntry
) -> None:
    """Remember the lowest sender slot a device of the entry was taught in from.

    The slots are given out from the highest down. A device that was removed may
    still be installed and react to the sender it learned, so its slot is not
    given to another device while slots are left that were never used.
    """
    lowest = min(
        (
            int(slot)
            for subentry in config_entry.get_subentries_of_type(SUBENTRY_TYPE_DEVICE)
            if (slot := subentry.data.get(CONF_SENDER_SLOT, "")).isdecimal()
        ),
        default=TEACH_IN_SENDER_SLOTS.stop,
    )
    if lowest < config_entry.data.get(
        CONF_LOWEST_SENDER_SLOT, TEACH_IN_SENDER_SLOTS.stop
    ):
        hass.config_entries.async_update_entry(
            config_entry, data={**config_entry.data, CONF_LOWEST_SENDER_SLOT: lowest}
        )


@callback
def _async_rename_devices(
    hass: HomeAssistant, config_entry: EnOceanConfigEntry
) -> None:
    """Give each device in the device registry the title of its subentry.

    Entities with a device take their name from it, so a renamed subentry
    renames them without a reload.
    """
    device_registry = dr.async_get(hass)
    for subentry in config_entry.get_subentries_of_type(SUBENTRY_TYPE_DEVICE):
        device = device_registry.async_get_device_by_identifier(
            (DOMAIN, str(device_address(subentry.data[CONF_ID]))),
            config_entry.entry_id,
        )
        if device is not None and device.name != subentry.title:
            device_registry.async_update_device(device.id, name=subentry.title)


async def async_unload_entry(
    hass: HomeAssistant, config_entry: EnOceanConfigEntry
) -> None:
    """Unload EnOcean config entry; the gateway is stopped when it is unloaded."""
    await hass.config_entries.async_unload_platforms_or_raise(config_entry, PLATFORMS)
