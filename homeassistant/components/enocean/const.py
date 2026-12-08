"""Constants for the EnOcean integration."""

import logging

from enocean_async import Observable

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import (
    PERCENTAGE,
    Platform,
    UnitOfEnergy,
    UnitOfPower,
    UnitOfTemperature,
)

DOMAIN = "enocean"

MANUFACTURER = "EnOcean"

CONF_PROTOCOL = "protocol"

ERROR_INVALID_DEVICE_ID = "invalid_device_id"
ERROR_INVALID_DONGLE_PATH = "invalid_dongle_path"

CONF_DEVICE_TYPE_ID = "device_type_id"

SUBENTRY_TYPE_DEVICE = "device"

# Device types of the enocean-async library
# The rocker switch as YAML knew it. Besides the event entities of its buttons, it
# has a binary sensor, which reads the telegrams itself and fires an event.
DEVICE_TYPE_ROCKER_SWITCH = "EEP/F6-02-01"
# The telegrams of these devices are decoded by the library
WATER_SENSOR_DEVICE_TYPES = ["ELTAKO/FWS81", "ELTAKO/FSM60B"]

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
}

SIGNAL_DEVICE_ADDED = "enocean.device_added"
# Formatted with the ID of the device's subentry
SIGNAL_DEVICE_UPDATED = "enocean.device_updated_{}"
SIGNAL_OBSERVATION = "enocean.observation"
SIGNAL_RECEIVE_MESSAGE = "enocean.receive_message"
SIGNAL_SEND_MESSAGE = "enocean.send_message"

LOGGER = logging.getLogger(__package__)

# Platforms set up from the config entry. The other platforms still read YAML.
PLATFORMS = [Platform.BINARY_SENSOR, Platform.EVENT, Platform.SENSOR]
