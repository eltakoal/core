"""Constants for the EnOcean integration."""

import logging

from enocean_async import Instructable, Observable

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntityDescription,
)
from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import (
    LIGHT_LUX,
    PERCENTAGE,
    EntityCategory,
    Platform,
    UnitOfDensity,
    UnitOfElectricPotential,
    UnitOfEnergy,
    UnitOfPower,
    UnitOfRatio,
    UnitOfSpeed,
    UnitOfTemperature,
)
from homeassistant.util.hass_dict import HassKey

DOMAIN = "enocean"

MANUFACTURER = "EnOcean"

CONF_PROTOCOL = "protocol"

ERROR_INVALID_DEVICE_ID = "invalid_device_id"
ERROR_INVALID_DONGLE_PATH = "invalid_dongle_path"

CONF_DEVICE_TYPE_ID = "device_type_id"
# Set for a device that was imported from YAML: it keeps the binary sensor it had
CONF_FROM_YAML = "from_yaml"
# The entities a device got after it was added, for the readings it reports in
# SIGNAL telegrams, such as its energy level
CONF_SIGNAL_ENTITIES = "signal_entities"
# The sender a device is sent to from: SENDER_SLOT_EURID, or the offset of an
# address in the range of the base ID of the dongle
CONF_SENDER_SLOT = "sender_slot"
# In the data of the entry: the lowest sender slot a device was ever taught in from
CONF_LOWEST_SENDER_SLOT = "lowest_sender_slot"

# The sender slot of the address of the dongle itself, as the library calls it
SENDER_SLOT_EURID = "eurid"
# The sender slots devices are taught in from, the highest first: devices that
# were taught in by other means mostly learned the low ones. The base ID itself,
# slot 0, is left to them altogether. The last address of the range is left out:
# a dongle with the highest base ID does not have it.
TEACH_IN_SENDER_SLOTS = range(1, 127)

# The addresses the lights that were configured in YAML send from, which their
# dimmers have learned
DATA_YAML_SENDERS: HassKey[set[int]] = HassKey(f"{DOMAIN}_yaml_senders")

SUBENTRY_TYPE_DEVICE = "device"

# Device types of the enocean-async library
# The rocker switch as YAML knew it. One that was imported from YAML has, besides the
# event entities of its buttons, a binary sensor, which reads the telegrams itself and
# fires an event.
DEVICE_TYPE_ROCKER_SWITCH = "EEP/F6-02-01"
# The telegrams of these devices are decoded by the library
WATER_SENSOR_DEVICE_TYPES = ["ELTAKO/FWS81", "ELTAKO/FSM60B", "ELTAKO/FSM60B/A5-30-01"]

# The sensors of the devices the library decodes, by what the library observes
OBSERVED_SENSORS = {
    Observable.TEMPERATURE: SensorEntityDescription(
        key=Observable.TEMPERATURE.value,
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        device_class=SensorDeviceClass.TEMPERATURE,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=1,
    ),
    Observable.HUMIDITY: SensorEntityDescription(
        key=Observable.HUMIDITY.value,
        native_unit_of_measurement=PERCENTAGE,
        device_class=SensorDeviceClass.HUMIDITY,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=1,
    ),
    Observable.POWER: SensorEntityDescription(
        key=Observable.POWER.value,
        native_unit_of_measurement=UnitOfPower.WATT,
        device_class=SensorDeviceClass.POWER,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    Observable.ENERGY: SensorEntityDescription(
        key=Observable.ENERGY.value,
        native_unit_of_measurement=UnitOfEnergy.WATT_HOUR,
        device_class=SensorDeviceClass.ENERGY,
        state_class=SensorStateClass.TOTAL_INCREASING,
    ),
    Observable.WINDOW_STATE: SensorEntityDescription(
        key=Observable.WINDOW_STATE.value,
        translation_key="window_state",
        device_class=SensorDeviceClass.ENUM,
        options=Observable.WINDOW_STATE.possible_values,
    ),
    Observable.ILLUMINATION: SensorEntityDescription(
        key=Observable.ILLUMINATION.value,
        native_unit_of_measurement=LIGHT_LUX,
        device_class=SensorDeviceClass.ILLUMINANCE,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=0,
    ),
    Observable.VOLTAGE: SensorEntityDescription(
        key=Observable.VOLTAGE.value,
        native_unit_of_measurement=UnitOfElectricPotential.VOLT,
        device_class=SensorDeviceClass.VOLTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        suggested_display_precision=2,
    ),
    Observable.CO2: SensorEntityDescription(
        key=Observable.CO2.value,
        native_unit_of_measurement=UnitOfRatio.PARTS_PER_MILLION,
        device_class=SensorDeviceClass.CO2,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    Observable.TVOC: SensorEntityDescription(
        key=Observable.TVOC.value,
        native_unit_of_measurement=UnitOfRatio.PARTS_PER_BILLION,
        device_class=SensorDeviceClass.VOLATILE_ORGANIC_COMPOUNDS_PARTS,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    Observable.TVOC_MASS: SensorEntityDescription(
        key=Observable.TVOC_MASS.value,
        native_unit_of_measurement=UnitOfDensity.MICROGRAMS_PER_CUBIC_METER,
        device_class=SensorDeviceClass.VOLATILE_ORGANIC_COMPOUNDS,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    Observable.VOC_INDEX: SensorEntityDescription(
        key=Observable.VOC_INDEX.value,
        translation_key="voc_index",
        state_class=SensorStateClass.MEASUREMENT,
    ),
    Observable.WIND_SPEED: SensorEntityDescription(
        key=Observable.WIND_SPEED.value,
        native_unit_of_measurement=UnitOfSpeed.METERS_PER_SECOND,
        device_class=SensorDeviceClass.WIND_SPEED,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    Observable.ENERGY_LEVEL: SensorEntityDescription(
        key=Observable.ENERGY_LEVEL.value,
        translation_key="energy_level",
        native_unit_of_measurement=PERCENTAGE,
        device_class=SensorDeviceClass.BATTERY,
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        suggested_display_precision=0,
    ),
    Observable.BACKUP_BATTERY_LEVEL: SensorEntityDescription(
        key=Observable.BACKUP_BATTERY_LEVEL.value,
        translation_key="backup_battery_level",
        native_unit_of_measurement=PERCENTAGE,
        device_class=SensorDeviceClass.BATTERY,
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        suggested_display_precision=0,
    ),
    Observable.HARVESTER_ENERGY: SensorEntityDescription(
        key=Observable.HARVESTER_ENERGY.value,
        translation_key="harvester_energy",
        device_class=SensorDeviceClass.ENUM,
        options=Observable.HARVESTER_ENERGY.possible_values,
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    # No state class: long-term statistics would take the unit "g" for grams
    Observable.ACCELERATION: SensorEntityDescription(
        key=Observable.ACCELERATION.value,
        native_unit_of_measurement="g",
        suggested_display_precision=2,
        entity_registry_enabled_default=False,
    ),
}

# The binary sensors of the devices the library decodes, by what the library observes
OBSERVED_BINARY_SENSORS = {
    Observable.WATER_DETECTED: BinarySensorEntityDescription(
        key=Observable.WATER_DETECTED.value,
        device_class=BinarySensorDeviceClass.MOISTURE,
    ),
    Observable.MOTION: BinarySensorEntityDescription(
        key=Observable.MOTION.value,
        device_class=BinarySensorDeviceClass.MOTION,
    ),
    Observable.CONTACT_STATE: BinarySensorEntityDescription(
        key=Observable.CONTACT_STATE.value,
        device_class=BinarySensorDeviceClass.OPENING,
    ),
    Observable.VIBRATION: BinarySensorEntityDescription(
        key=Observable.VIBRATION.value,
        device_class=BinarySensorDeviceClass.VIBRATION,
    ),
    Observable.RAIN: BinarySensorEntityDescription(
        key=Observable.RAIN.value,
        translation_key="rain",
        device_class=BinarySensorDeviceClass.MOISTURE,
    ),
    Observable.BATTERY_LOW: BinarySensorEntityDescription(
        key=Observable.BATTERY_LOW.value,
        device_class=BinarySensorDeviceClass.BATTERY,
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    # Whether the device was moved since its last report
    Observable.ACCELERATION_STATUS: BinarySensorEntityDescription(
        key=Observable.ACCELERATION_STATUS.value,
        device_class=BinarySensorDeviceClass.MOVING,
    ),
}

# The entities of the library that are named after their own ID, because a device
# can have more than one of them with the same kind of value
NAMED_ENTITY_KEYS = {
    "acceleration_x",
    "acceleration_y",
    "acceleration_z",
    "battery_voltage",
    "dawn",
    "energy_storage_voltage",
    "sun_east",
    "sun_south",
    "sun_west",
    "supply_voltage",
}

# The commands of the library that switch an entity of a device on and off
SWITCH_ACTIONS = frozenset(
    {Instructable.CENTRAL_SWITCH, Instructable.SET_SWITCH_OUTPUT}
)
# The commands of the library that dim an entity of a device
LIGHT_ACTIONS = frozenset({Instructable.CENTRAL_DIM, Instructable.CENTRAL_DIM_OFF})
# The command of the library that teaches a device the sender it is sent to from
TEACH_IN_ACTIONS = frozenset({Instructable.LEARN_TELEGRAM})
# The commands of a device that have no entity: the queries of its state
ACTIONS_WITHOUT_ENTITY = frozenset(
    {Instructable.QUERY_ACTUATOR_MEASUREMENT, Instructable.QUERY_ACTUATOR_STATUS}
)

SIGNAL_DEVICE_ADDED = "enocean.device_added"
SIGNAL_ENTITY_ADDED = "enocean.entity_added"
# Formatted with the ID of the device's subentry
SIGNAL_DEVICE_UPDATED = "enocean.device_updated_{}"
SIGNAL_OBSERVATION = "enocean.observation"
SIGNAL_RECEIVE_MESSAGE = "enocean.receive_message"
SIGNAL_SEND_MESSAGE = "enocean.send_message"

LOGGER = logging.getLogger(__package__)

PLATFORMS = [
    Platform.BINARY_SENSOR,
    Platform.BUTTON,
    Platform.EVENT,
    Platform.LIGHT,
    Platform.SENSOR,
    Platform.SWITCH,
]
