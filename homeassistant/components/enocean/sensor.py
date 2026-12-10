"""Support for EnOcean sensors."""

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any, override

from enocean_async import (
    EEP,
    EEP_SPECIFICATIONS,
    DeviceAddress,
    DeviceType,
    Entity,
    Gateway,
    Observable,
    Observation,
)
from enocean_async.address import Address
from enocean_async.eep.handler import EEPHandler
from enocean_async.eep.message import EEPMessage
from enocean_async.protocol.erp1.telegram import ERP1Telegram
import probatio

from homeassistant.components.sensor import (
    PLATFORM_SCHEMA as SENSOR_PLATFORM_SCHEMA,
    RestoreSensor,
    SensorDeviceClass,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.config_entries import ConfigSubentry
from homeassistant.const import (
    CONF_DEVICE_CLASS,
    CONF_ID,
    CONF_NAME,
    PERCENTAGE,
    STATE_CLOSED,
    STATE_OPEN,
    Platform,
    UnitOfPower,
    UnitOfTemperature,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import (
    AddConfigEntryEntitiesCallback,
    AddEntitiesCallback,
)
from homeassistant.helpers.typing import ConfigType, DiscoveryInfoType

from . import EnOceanConfigEntry
from .const import (
    CONF_DEVICE_TYPE_ID,
    DEVICE_TYPE_ROCKER_SWITCH,
    OBSERVED_SENSORS,
    SIGNAL_DEVICE_ADDED,
    SIGNAL_ENTITY_ADDED,
    SUBENTRY_TYPE_DEVICE,
)
from .entity import EnOceanEntity, EnOceanObservedEntity, combine_hex, device_address
from .yaml_import import async_import_yaml_entity, async_report_unusable_yaml_entity

CONF_MAX_TEMP = "max_temp"
CONF_MIN_TEMP = "min_temp"
CONF_RANGE_FROM = "range_from"
CONF_RANGE_TO = "range_to"

DEFAULT_NAME = "EnOcean sensor"

SENSOR_TYPE_HUMIDITY = "humidity"
SENSOR_TYPE_POWER = "powersensor"
SENSOR_TYPE_TEMPERATURE = "temperature"
SENSOR_TYPE_WINDOWHANDLE = "windowhandle"


@dataclass(frozen=True, kw_only=True)
class EnOceanSensorEntityDescription(SensorEntityDescription):
    """Describes EnOcean sensor entity."""

    unique_id: Callable[[list[int]], str | None]


SENSOR_DESC_TEMPERATURE = EnOceanSensorEntityDescription(
    key=SENSOR_TYPE_TEMPERATURE,
    name="Temperature",
    native_unit_of_measurement=UnitOfTemperature.CELSIUS,
    device_class=SensorDeviceClass.TEMPERATURE,
    state_class=SensorStateClass.MEASUREMENT,
    unique_id=lambda dev_id: f"{combine_hex(dev_id)}-{SENSOR_TYPE_TEMPERATURE}",
)

SENSOR_DESC_HUMIDITY = EnOceanSensorEntityDescription(
    key=SENSOR_TYPE_HUMIDITY,
    name="Humidity",
    native_unit_of_measurement=PERCENTAGE,
    device_class=SensorDeviceClass.HUMIDITY,
    state_class=SensorStateClass.MEASUREMENT,
    unique_id=lambda dev_id: f"{combine_hex(dev_id)}-{SENSOR_TYPE_HUMIDITY}",
)

SENSOR_DESC_POWER = EnOceanSensorEntityDescription(
    key=SENSOR_TYPE_POWER,
    name="Power",
    native_unit_of_measurement=UnitOfPower.WATT,
    device_class=SensorDeviceClass.POWER,
    state_class=SensorStateClass.MEASUREMENT,
    unique_id=lambda dev_id: f"{combine_hex(dev_id)}-{SENSOR_TYPE_POWER}",
)

SENSOR_DESC_WINDOWHANDLE = EnOceanSensorEntityDescription(
    key=SENSOR_TYPE_WINDOWHANDLE,
    name="WindowHandle",
    translation_key="window_handle",
    unique_id=lambda dev_id: f"{combine_hex(dev_id)}-{SENSOR_TYPE_WINDOWHANDLE}",
)

PLATFORM_SCHEMA = SENSOR_PLATFORM_SCHEMA.extend(
    {
        probatio.Required(CONF_ID): probatio.All(
            probatio.EnsureList(), [probatio.Coerce(int)]
        ),
        probatio.Optional(CONF_NAME, default=DEFAULT_NAME): cv.string,
        probatio.Optional(CONF_DEVICE_CLASS, default=SENSOR_TYPE_POWER): cv.string,
        probatio.Optional(CONF_MAX_TEMP, default=40): probatio.Coerce(int),
        probatio.Optional(CONF_MIN_TEMP, default=0): probatio.Coerce(int),
        probatio.Optional(CONF_RANGE_FROM, default=255): cv.positive_int,
        probatio.Optional(CONF_RANGE_TO, default=0): cv.positive_int,
    }
)


async def async_setup_platform(
    hass: HomeAssistant,
    config: ConfigType,
    async_add_entities: AddEntitiesCallback,
    discovery_info: DiscoveryInfoType | None = None,
) -> None:
    """Import a sensor configured in YAML into the config entry."""
    sensor_type: str = config[CONF_DEVICE_CLASS]
    settings: dict[str, int] = {}
    if sensor_type == SENSOR_TYPE_TEMPERATURE:
        settings = {key: config[key] for key in TEMPERATURE_SETTINGS}
    if sensor_type not in YAML_SENSORS or (
        # a temperature sensor cannot calculate with one value for both ends
        sensor_type == SENSOR_TYPE_TEMPERATURE
        and settings[CONF_RANGE_FROM] == settings[CONF_RANGE_TO]
    ):
        async_report_unusable_yaml_entity(
            hass, Platform.SENSOR, config[CONF_ID], config[CONF_NAME]
        )
        return
    async_import_yaml_entity(
        hass, Platform.SENSOR, config[CONF_ID], config[CONF_NAME], sensor_type, settings
    )


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: EnOceanConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the sensors of the configured devices."""
    added_subentry_ids: set[str] = set()
    added_sensors: set[tuple[str, str]] = set()
    # The entities of the library whose sensors were added, by subentry
    added_entities: set[tuple[str, str]] = set()

    gateway = config_entry.runtime_data

    def observed_sensors(subentry: ConfigSubentry) -> list[EnOceanObservedSensor]:
        """Return the sensors of a device the library decodes, once."""
        if subentry.subentry_id in added_subentry_ids or subentry.data.get(
            CONF_DEVICE_TYPE_ID
        ) in (None, DEVICE_TYPE_ROCKER_SWITCH):
            return []
        address = device_address(subentry.data[CONF_ID])
        if (device_spec := gateway.device_spec(address)) is None:
            return []
        added_subentry_ids.add(subentry.subentry_id)
        added_entities.update(
            (subentry.subentry_id, entity.id) for entity in device_spec.entities
        )
        return [
            EnOceanObservedSensor(
                gateway,
                address,
                device_spec.device_type,
                subentry.title,
                entity.id,
                observable,
            )
            for entity in device_spec.entities
            for observable in entity.observables
            if observable in OBSERVED_SENSORS
        ]

    def yaml_sensors(subentry: ConfigSubentry) -> list[EnOceanSensor]:
        """Return the sensors of a device that came from YAML, each of them once."""
        sensors = {
            sensor_type: settings
            for sensor_type, settings in subentry.data.get(Platform.SENSOR, {}).items()
            if (subentry.subentry_id, sensor_type) not in added_sensors
        }
        added_sensors.update((subentry.subentry_id, key) for key in sensors)
        dev_id = Address(subentry.data[CONF_ID]).bytelist
        return [
            _create_sensor(dev_id, sensor_type, settings)
            for sensor_type, settings in sensors.items()
        ]

    @callback
    def async_add_device(subentry: ConfigSubentry) -> None:
        """Add the sensors of a device, unless they were added before."""
        entities = [*observed_sensors(subentry), *yaml_sensors(subentry)]
        if entities:
            async_add_entities(entities, config_subentry_id=subentry.subentry_id)

    @callback
    def async_add_entity(
        subentry: ConfigSubentry, entity: Entity, observation: Observation
    ) -> None:
        """Add the sensor of a reading a device of the entry reported the first time."""
        key = (subentry.subentry_id, entity.id)
        # A sensor the device already has came from its device spec at startup
        if subentry.subentry_id not in added_subentry_ids or key in added_entities:
            return
        added_entities.add(key)
        address = device_address(subentry.data[CONF_ID])
        if (device_spec := gateway.device_spec(address)) is None:
            return
        sensors = [
            EnOceanObservedSensor(
                gateway,
                address,
                device_spec.device_type,
                subentry.title,
                entity.id,
                observable,
                observation,
            )
            for observable in entity.observables
            if observable in OBSERVED_SENSORS
        ]
        if sensors:
            async_add_entities(sensors, config_subentry_id=subentry.subentry_id)

    for subentry in config_entry.get_subentries_of_type(SUBENTRY_TYPE_DEVICE):
        async_add_device(subentry)

    config_entry.async_on_unload(
        async_dispatcher_connect(hass, SIGNAL_DEVICE_ADDED, async_add_device)
    )
    config_entry.async_on_unload(
        async_dispatcher_connect(hass, SIGNAL_ENTITY_ADDED, async_add_entity)
    )


class EnOceanObservedSensor(EnOceanObservedEntity, RestoreSensor):
    """A value of a device the enocean-async library decodes."""

    def __init__(
        self,
        gateway: Gateway,
        address: DeviceAddress,
        device_type: DeviceType,
        device_name: str,
        entity_key: str,
        observable: Observable,
        observation: Observation | None = None,
    ) -> None:
        """Initialize the sensor, with its first value if it is added for it."""
        super().__init__(gateway, address, device_type, device_name, entity_key)
        self.entity_description = OBSERVED_SENSORS[observable]
        self._observable = observable
        if observation is not None:
            self._update_from_observation(observation)

    @override
    async def async_added_to_hass(self) -> None:
        """Restore the last value: a device may send only when its value changes."""
        if (
            self._attr_native_value is None
            and (last_sensor_data := await self.async_get_last_sensor_data())
            is not None
        ):
            self._attr_native_value = last_sensor_data.native_value
        await super().async_added_to_hass()

    @override
    def _update_from_observation(self, observation: Observation) -> None:
        """Take the value the observation has for this sensor."""
        if (value := observation.values.get(self._observable)) is not None:
            self._attr_native_value = value


class EnOceanSensor(EnOceanEntity, RestoreSensor):
    """Representation of an EnOcean sensor device such as a power meter."""

    def __init__(
        self,
        dev_id: list[int],
        dev_name: str,
        description: EnOceanSensorEntityDescription,
    ) -> None:
        """Initialize the EnOcean sensor device."""
        super().__init__(dev_id)
        self.entity_description = description
        self._attr_name = f"{description.name} {dev_name}"
        self._attr_unique_id = description.unique_id(dev_id)

    @override
    async def async_added_to_hass(self) -> None:
        """Call when entity about to be added to hass."""
        # If not None, we got an initial value.
        await super().async_added_to_hass()
        if self._attr_native_value is not None:
            return

        if (sensor_data := await self.async_get_last_sensor_data()) is not None:
            self._attr_native_value = sensor_data.native_value

    @override
    def value_changed(self, telegram: ERP1Telegram) -> None:
        """Update the internal state of the sensor."""


class EnOceanPowerSensor(EnOceanSensor):
    """Representation of an EnOcean power sensor.

    EEPs (EnOcean Equipment Profiles):
    - A5-12-01 (Automated Meter Reading, Electricity)
    """

    @override
    def value_changed(self, telegram: ERP1Telegram) -> None:
        """Update the internal state of the sensor."""
        if telegram.rorg != 0xA5:
            return

        if (eep := EEP_SPECIFICATIONS.get(EEP("A5-12-01"))) is None:
            return
        msg: EEPMessage = EEPHandler(eep).decode(telegram)

        if "DT" in msg.raw and msg.raw["DT"] == 1:
            # this packet reports the current value
            raw_val = msg.raw["MR"]
            divisor = msg.raw["DIV"]
            self._attr_native_value = raw_val / (10**divisor)
            self.schedule_update_ha_state()


class EnOceanTemperatureSensor(EnOceanSensor):
    """Representation of an EnOcean temperature sensor device.

    EEPs (EnOcean Equipment Profiles):
    - A5-02-01 to A5-02-1B All 8 Bit Temperature Sensors of A5-02
    - A5-10-01 to A5-10-14 (Room Operating Panels)
    - A5-04-01 (Temp. and Humidity Sensor, Range 0°C to +40°C and 0% to 100%)
    - A5-04-02 (Temp. and Humidity Sensor, Range -20°C to +60°C and 0% to 100%)
    - A5-10-10 (Temp. and Humidity Sensor and Set Point)
    - A5-10-12 (Temp. and Humidity Sensor, Set Point and Occupancy Control)
    - 10 Bit Temp. Sensors are not supported (A5-02-20, A5-02-30)

    For the following EEPs the scales must be set to "0 to 250":
    - A5-04-01
    - A5-04-02
    - A5-10-10 to A5-10-14
    """

    def __init__(
        self,
        dev_id: list[int],
        dev_name: str,
        description: EnOceanSensorEntityDescription,
        *,
        scale_min: int,
        scale_max: int,
        range_from: int,
        range_to: int,
    ) -> None:
        """Initialize the EnOcean temperature sensor device."""
        super().__init__(dev_id, dev_name, description)
        self._scale_min = scale_min
        self._scale_max = scale_max
        self.range_from = range_from
        self.range_to = range_to

    @override
    def value_changed(self, telegram: ERP1Telegram) -> None:
        """Update the internal state of the sensor."""
        if telegram.rorg != 0xA5:
            return
        temp_scale = self._scale_max - self._scale_min
        temp_range = self.range_to - self.range_from
        raw_val = telegram.telegram_data[2]
        temperature = temp_scale / temp_range * (raw_val - self.range_from)
        temperature += self._scale_min
        self._attr_native_value = round(temperature, 1)
        self.schedule_update_ha_state()


class EnOceanHumiditySensor(EnOceanSensor):
    """Representation of an EnOcean humidity sensor device.

    EEPs (EnOcean Equipment Profiles):
    - A5-04-01 (Temp. and Humidity Sensor, Range 0°C to +40°C and 0% to 100%)
    - A5-04-02 (Temp. and Humidity Sensor, Range -20°C to +60°C and 0% to 100%)
    - A5-10-10 to A5-10-14 (Room Operating Panels)
    """

    @override
    def value_changed(self, telegram: ERP1Telegram) -> None:
        """Update the internal state of the sensor."""
        if telegram.rorg != 0xA5:
            return
        humidity = telegram.telegram_data[1] * 100 / 250
        self._attr_native_value = round(humidity, 1)
        self.schedule_update_ha_state()


class EnOceanWindowHandle(EnOceanSensor):
    """Representation of an EnOcean window handle device.

    EEPs (EnOcean Equipment Profiles):
    - F6-10-00 (Mechanical handle / Hoppe AG)
    """

    @override
    def value_changed(self, telegram: ERP1Telegram) -> None:
        """Update the internal state of the sensor."""
        action = (telegram.telegram_data[0] & 0x70) >> 4

        if action == 0x07:
            self._attr_native_value = STATE_CLOSED
        if action in (0x04, 0x06):
            self._attr_native_value = STATE_OPEN
        if action == 0x05:
            self._attr_native_value = "tilt"

        self.schedule_update_ha_state()


# The sensors YAML could configure, by the `device_class` of a YAML entry
YAML_SENSORS: dict[str, tuple[type[EnOceanSensor], EnOceanSensorEntityDescription]] = {
    SENSOR_TYPE_HUMIDITY: (EnOceanHumiditySensor, SENSOR_DESC_HUMIDITY),
    SENSOR_TYPE_POWER: (EnOceanPowerSensor, SENSOR_DESC_POWER),
    SENSOR_TYPE_TEMPERATURE: (EnOceanTemperatureSensor, SENSOR_DESC_TEMPERATURE),
    SENSOR_TYPE_WINDOWHANDLE: (EnOceanWindowHandle, SENSOR_DESC_WINDOWHANDLE),
}
# How a YAML temperature sensor scales the byte it receives
TEMPERATURE_SETTINGS = (CONF_MIN_TEMP, CONF_MAX_TEMP, CONF_RANGE_FROM, CONF_RANGE_TO)


def _create_sensor(
    dev_id: list[int], sensor_type: str, settings: Mapping[str, Any]
) -> EnOceanSensor:
    """Return the sensor of a device for one of the sensor types of YAML."""
    sensor_class, description = YAML_SENSORS[sensor_type]
    if sensor_type == SENSOR_TYPE_TEMPERATURE:
        return EnOceanTemperatureSensor(
            dev_id,
            settings[CONF_NAME],
            description,
            scale_min=settings[CONF_MIN_TEMP],
            scale_max=settings[CONF_MAX_TEMP],
            range_from=settings[CONF_RANGE_FROM],
            range_to=settings[CONF_RANGE_TO],
        )
    return sensor_class(dev_id, settings[CONF_NAME], description)
