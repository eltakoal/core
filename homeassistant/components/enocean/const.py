"""Constants for the EnOcean integration."""

import logging

from enocean_async import Instructable, Observable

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
from homeassistant.util.hass_dict import HassKey

DOMAIN = "enocean"

MANUFACTURER = "EnOcean"

CONF_PROTOCOL = "protocol"

ERROR_INVALID_DEVICE_ID = "invalid_device_id"
ERROR_INVALID_DONGLE_PATH = "invalid_dongle_path"

CONF_DEVICE_TYPE_ID = "device_type_id"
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
# The telegrams of a rocker switch are still decoded by this integration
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
# Formatted with the ID of the device's subentry
SIGNAL_DEVICE_UPDATED = "enocean.device_updated_{}"
SIGNAL_OBSERVATION = "enocean.observation"
SIGNAL_RECEIVE_MESSAGE = "enocean.receive_message"
SIGNAL_SEND_MESSAGE = "enocean.send_message"

LOGGER = logging.getLogger(__package__)

PLATFORMS = [
    Platform.BINARY_SENSOR,
    Platform.BUTTON,
    Platform.LIGHT,
    Platform.SENSOR,
    Platform.SWITCH,
]
