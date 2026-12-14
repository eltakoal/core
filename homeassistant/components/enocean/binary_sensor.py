"""Support for EnOcean binary sensors."""

from collections.abc import Callable
from typing import Any, override

from enocean_async import DeviceAddress, DeviceType, Gateway, Observable, Observation
from enocean_async.address import Address
from enocean_async.protocol.erp1.telegram import ERP1Telegram
import probatio

from homeassistant.components.binary_sensor import (
    DEVICE_CLASSES_SCHEMA,
    PLATFORM_SCHEMA as BINARY_SENSOR_PLATFORM_SCHEMA,
    BinarySensorDeviceClass,
    BinarySensorEntity,
)
from homeassistant.config_entries import ConfigSubentry
from homeassistant.const import (
    CONF_DEVICE_CLASS,
    CONF_ID,
    CONF_NAME,
    STATE_OFF,
    STATE_ON,
    Platform,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import config_validation as cv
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
    CONF_FROM_YAML,
    DEVICE_TYPE_ROCKER_SWITCH,
    OBSERVED_BINARY_SENSORS,
    SIGNAL_DEVICE_ADDED,
    SIGNAL_DEVICE_UPDATED,
    SUBENTRY_TYPE_DEVICE,
)
from .entity import EnOceanEntity, EnOceanObservedEntity, combine_hex, device_address
from .yaml_import import async_import_yaml_device

DEFAULT_NAME = "EnOcean binary sensor"
DEPENDENCIES = ["enocean"]
EVENT_BUTTON_PRESSED = "button_pressed"

# Whether a binary sensor is on, for observables whose value is not a bool
OBSERVED_IS_ON: dict[Observable, Callable[[Any], bool]] = {
    Observable.ACCELERATION_STATUS: lambda status: status != "periodic_update",
}

PLATFORM_SCHEMA = BINARY_SENSOR_PLATFORM_SCHEMA.extend(
    {
        probatio.Required(CONF_ID): probatio.All(
            probatio.EnsureList(), [probatio.Coerce(int)]
        ),
        probatio.Optional(CONF_NAME, default=DEFAULT_NAME): cv.string,
        probatio.Optional(CONF_DEVICE_CLASS): DEVICE_CLASSES_SCHEMA,
    }
)


async def async_setup_platform(
    hass: HomeAssistant,
    config: ConfigType,
    async_add_entities: AddEntitiesCallback,
    discovery_info: DiscoveryInfoType | None = None,
) -> None:
    """Import a binary sensor configured in YAML into the config entry.

    An entry that cannot be imported, because a device with its ID is already
    stored with other settings, keeps its entity until the YAML support is
    removed.
    """
    device_class: BinarySensorDeviceClass | None = config.get(CONF_DEVICE_CLASS)
    keep_yaml_entity = async_import_yaml_device(
        hass,
        Platform.BINARY_SENSOR,
        config[CONF_ID],
        config[CONF_NAME],
        DEVICE_TYPE_ROCKER_SWITCH,
        {CONF_DEVICE_CLASS: device_class.value} if device_class else {},
    )
    if keep_yaml_entity:
        async_add_entities(
            [EnOceanBinarySensor(config[CONF_ID], config[CONF_NAME], device_class)]
        )


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: EnOceanConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the binary sensors of the configured devices."""
    added_subentry_ids: set[str] = set()

    gateway = config_entry.runtime_data

    @callback
    def async_add_device(subentry: ConfigSubentry) -> None:
        """Add the binary sensors of a device, unless they were added before."""
        if subentry.subentry_id in added_subentry_ids:
            return
        device_type_id = subentry.data.get(CONF_DEVICE_TYPE_ID)
        if device_type_id is None:
            # So far the device only has entities that were configured one by one
            return
        added_subentry_ids.add(subentry.subentry_id)
        if device_type_id == DEVICE_TYPE_ROCKER_SWITCH:
            if not subentry.data.get(CONF_FROM_YAML):
                # A rocker switch that was added in the UI has event entities only
                return
            device_class = subentry.data.get(CONF_DEVICE_CLASS)
            async_add_entities(
                [
                    EnOceanBinarySensor(
                        Address(subentry.data[CONF_ID]).bytelist,
                        _binary_sensor_name(subentry),
                        BinarySensorDeviceClass(device_class) if device_class else None,
                        subentry.subentry_id,
                    )
                ],
                config_subentry_id=subentry.subentry_id,
            )
            return
        address = device_address(subentry.data[CONF_ID])
        if (device_spec := gateway.device_spec(address)) is None:
            return
        async_add_entities(
            [
                EnOceanObservedBinarySensor(
                    gateway,
                    address,
                    device_spec.device_type,
                    subentry.title,
                    entity.id,
                    observable,
                )
                for entity in device_spec.entities
                for observable in entity.observables
                if observable in OBSERVED_BINARY_SENSORS
            ],
            config_subentry_id=subentry.subentry_id,
        )

    for subentry in config_entry.get_subentries_of_type(SUBENTRY_TYPE_DEVICE):
        async_add_device(subentry)

    config_entry.async_on_unload(
        async_dispatcher_connect(hass, SIGNAL_DEVICE_ADDED, async_add_device)
    )


def _binary_sensor_name(subentry: ConfigSubentry) -> str:
    """Return the name of a rocker switch's binary sensor.

    A YAML binary sensor that joined a device named after a YAML sensor keeps its own name.
    """
    return subentry.data.get(CONF_NAME, subentry.title)


class EnOceanBinarySensor(EnOceanEntity, BinarySensorEntity):
    """Representation of EnOcean binary sensors such as wall switches.

    Supported EEPs (EnOcean Equipment Profiles):
    - F6-02-01 (Light and Blind Control - Application Style 2)
    - F6-02-02 (Light and Blind Control - Application Style 1)
    """

    def __init__(
        self,
        dev_id: list[int],
        dev_name: str,
        device_class: BinarySensorDeviceClass | None,
        subentry_id: str | None = None,
    ) -> None:
        """Initialize the EnOcean binary sensor.

        A binary sensor that is still set up from YAML has no subentry.
        """
        super().__init__(dev_id)
        self._attr_device_class = device_class
        self.which = -1
        self.onoff = -1
        self._attr_unique_id = f"{combine_hex(dev_id)}-{device_class}"
        self._attr_name = dev_name
        self._subentry_id = subentry_id

    @override
    async def async_added_to_hass(self) -> None:
        """Register callbacks, also for a renamed device."""
        await super().async_added_to_hass()
        if self._subentry_id is None:
            return
        self.async_on_remove(
            async_dispatcher_connect(
                self.hass,
                SIGNAL_DEVICE_UPDATED.format(self._subentry_id),
                self._async_device_updated,
            )
        )

    @callback
    def _async_device_updated(self, subentry: ConfigSubentry) -> None:
        """Take the new title of a renamed device, unless the entity has its own name."""
        name = _binary_sensor_name(subentry)
        if name != self._attr_name:
            self._attr_name = name
            self.async_write_ha_state()

    @override
    def value_changed(self, telegram: ERP1Telegram) -> None:
        """Fire an event with the data that have changed.

        This method is called when there is an incoming packet associated
        with this platform.
        """
        if not self.address:
            return
        # Energy Bow
        pushed = None

        if telegram.status == 0x30:
            pushed = 1
        elif telegram.status == 0x20:
            pushed = 0

        self.schedule_update_ha_state()

        action = telegram.telegram_data[0]
        if action == 0x70:
            self.which = 0
            self.onoff = 0
        elif action == 0x50:
            self.which = 0
            self.onoff = 1
        elif action == 0x30:
            self.which = 1
            self.onoff = 0
        elif action == 0x10:
            self.which = 1
            self.onoff = 1
        elif action == 0x37:
            self.which = 10
            self.onoff = 0
        elif action == 0x15:
            self.which = 10
            self.onoff = 1
        self.hass.bus.fire(
            EVENT_BUTTON_PRESSED,
            {
                "id": self.address.bytelist,
                "pushed": pushed,
                "which": self.which,
                "onoff": self.onoff,
            },
        )


class EnOceanObservedBinarySensor(
    EnOceanObservedEntity, BinarySensorEntity, RestoreEntity
):
    """A two-state value of a device the enocean-async library decodes."""

    def __init__(
        self,
        gateway: Gateway,
        address: DeviceAddress,
        device_type: DeviceType,
        device_name: str,
        entity_key: str,
        observable: Observable,
    ) -> None:
        """Initialize the binary sensor."""
        super().__init__(gateway, address, device_type, device_name, entity_key)
        self.entity_description = OBSERVED_BINARY_SENSORS[observable]
        self._observable = observable
        self._is_on = OBSERVED_IS_ON.get(observable, bool)

    @override
    async def async_added_to_hass(self) -> None:
        """Restore the last state: a device may send only when its state changes."""
        last_state = await self.async_get_last_state()
        if last_state is not None and last_state.state in (STATE_ON, STATE_OFF):
            self._attr_is_on = last_state.state == STATE_ON
        await super().async_added_to_hass()

    @override
    def _update_from_observation(self, observation: Observation) -> None:
        """Take the value the observation has for this binary sensor."""
        if (value := observation.values.get(self._observable)) is not None:
            self._attr_is_on = self._is_on(value)
