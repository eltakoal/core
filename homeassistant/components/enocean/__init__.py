"""Support for EnOcean devices."""

from typing import TYPE_CHECKING

from enocean_async import (
    DEVICE_TYPES,
    DeviceAddress,
    DeviceType,
    Gateway,
    SerialProtocol,
)
import probatio

from homeassistant.config_entries import SOURCE_IMPORT, ConfigEntry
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
    CONF_PROTOCOL,
    DOMAIN,
    PLATFORMS,
    SIGNAL_DEVICE_ADDED,
    SIGNAL_DEVICE_UPDATED,
    SIGNAL_OBSERVATION,
    SIGNAL_RECEIVE_MESSAGE,
    SIGNAL_SEND_MESSAGE,
    SUBENTRY_TYPE_DEVICE,
)
from .entity import device_address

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


@callback
def _async_register_devices(config_entry: EnOceanConfigEntry) -> None:
    """Tell the gateway which devices of the entry it decodes the telegrams of.

    A device that was removed from the entry is removed from the gateway.
    """
    gateway = config_entry.runtime_data
    devices: dict[DeviceAddress, DeviceType] = {}
    for subentry in config_entry.get_subentries_of_type(SUBENTRY_TYPE_DEVICE):
        try:
            address = device_address(subentry.data[CONF_ID])
        except ValueError:
            # An ID from YAML which no device can have: nothing to decode
            continue
        devices[address] = DEVICE_TYPES[subentry.data[CONF_DEVICE_TYPE_ID]]
    for address in set(gateway.device_specs) - set(devices):
        gateway.remove_device(address)
    for address, device_type in devices.items():
        if gateway.device_spec(address) is None:
            gateway.add_device(address, device_type)


async def _async_update_listener(
    hass: HomeAssistant, config_entry: EnOceanConfigEntry
) -> None:
    """Tell the gateway and the platforms about the devices of the entry.

    A device that was added gets its entities without a reload, which would
    close and open the serial port. The platforms skip the devices they know;
    their entities take the new title of a renamed device.
    """
    _async_register_devices(config_entry)
    _async_rename_devices(hass, config_entry)
    for subentry in config_entry.get_subentries_of_type(SUBENTRY_TYPE_DEVICE):
        async_dispatcher_send(hass, SIGNAL_DEVICE_ADDED, subentry)
        async_dispatcher_send(
            hass, SIGNAL_DEVICE_UPDATED.format(subentry.subentry_id), subentry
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
            (DOMAIN, subentry.data[CONF_ID]), config_entry.entry_id
        )
        if device is not None and device.name != subentry.title:
            device_registry.async_update_device(device.id, name=subentry.title)


async def async_unload_entry(
    hass: HomeAssistant, config_entry: EnOceanConfigEntry
) -> None:
    """Unload EnOcean config entry; the gateway is stopped when it is unloaded."""
    await hass.config_entries.async_unload_platforms_or_raise(config_entry, PLATFORMS)
