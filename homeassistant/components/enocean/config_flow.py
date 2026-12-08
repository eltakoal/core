"""Config flows for the EnOcean integration."""

import asyncio
import glob
from typing import Any, override

from enocean_async import (
    DEVICE_TYPES,
    EEP_SPECIFICATIONS,
    DeviceType,
    Gateway,
    Instructable,
    LearnTelegram,
    Observable,
    SerialProtocol,
    detect_serial_protocol,
)
import probatio

from homeassistant.components import usb
from homeassistant.components.binary_sensor import BinarySensorDeviceClass
from homeassistant.components.usb import (
    human_readable_device_name,
    usb_unique_id_from_service_info,
)
from homeassistant.config_entries import (
    ConfigEntryState,
    ConfigFlow,
    ConfigFlowResult,
    ConfigSubentryFlow,
    SubentryFlowResult,
)
from homeassistant.const import CONF_DEVICE, CONF_DEVICE_CLASS, CONF_ID
from homeassistant.core import HomeAssistant, callback
from homeassistant.data_entry_flow import Optional
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.selector import (
    BooleanSelector,
    SelectOptionDict,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
)
from homeassistant.helpers.service_info.usb import UsbServiceInfo

from . import EnOceanConfigEntry
from .const import (
    ACTIONS_WITHOUT_ENTITY,
    CONF_DEVICE_TYPE_ID,
    CONF_LOWEST_SENDER_SLOT,
    CONF_PROTOCOL,
    CONF_SENDER_SLOT,
    DATA_YAML_SENDERS,
    DEVICE_TYPE_ROCKER_SWITCH,
    DOMAIN,
    ERROR_INVALID_DEVICE_ID,
    ERROR_INVALID_DONGLE_PATH,
    LIGHT_ACTIONS,
    LOGGER,
    MANUFACTURER,
    OBSERVED_BINARY_SENSORS,
    OBSERVED_SENSORS,
    SENDER_SLOT_EURID,
    SUBENTRY_TYPE_DEVICE,
    SWITCH_ACTIONS,
    TEACH_IN_ACTIONS,
    TEACH_IN_SENDER_SLOTS,
    WATER_SENSOR_DEVICE_TYPES,
)
from .entity import async_send_command, device_address, sender_slots

# Room operating panels (A5-10-01 to A5-10-14) can be added as sensors for their
# temperature and humidity, which the YAML sensors read from them. Their other
# values have no entities yet.
ROOM_PANEL_DEVICE_TYPES = [
    f"EEP/A5-10-{eep_type:02X}" for eep_type in (*range(0x01, 0x0E), *range(0x10, 0x15))
]
# The library only has an entity for the temperature of this profile, not for
# its digital inputs
NOT_ONLY_A_SENSOR = {"EEP/A5-30-03"}
# In this mode the device sends no end of a motion, so its motion would never be
# cleared
NO_END_OF_MOTION = {"ELTAKO/F4USM61B/A5-07-01"}

# The profiles the products of the library's catalog use. A manufacturer's variant
# of a profile is offered through these products, which name the device and its
# operating mode, and on its own only when no product uses it.
PRODUCT_EEPS = {
    device_type.eep
    for device_type in DEVICE_TYPES.values()
    if device_type.manufacturer is not None
}

MANUAL_SCHEMA = probatio.Schema(
    {
        probatio.Required(CONF_DEVICE): cv.string,
    }
)

CONF_TEACH_IN_LATER = "teach_in_later"

TEACH_IN_SCHEMA = probatio.Schema(
    {probatio.Optional(CONF_TEACH_IN_LATER, default=False): BooleanSelector()}
)


def _device_type_name(device_type: DeviceType) -> str:
    """Return a short name of a device type of the library."""
    if device_type.manufacturer is not None:
        return f"{device_type.manufacturer.display_name} {device_type.model}"
    return str(device_type.eep)


def _device_type_label(device_type: DeviceType) -> str:
    """Return how a device type of the library is offered to the user.

    A product shows its manufacturer, model and description, a profile its EEP
    and name, so that a search in the list finds either.
    """
    if device_type.manufacturer is None:
        return f"EEP {device_type.eep} – {device_type.model}"
    name = _device_type_name(device_type)
    if not device_type.description:
        return name
    return f"{name} – {device_type.description}"


def _is_offered(device_type: DeviceType) -> bool:
    """Return whether a device type is offered on its own in a list of devices."""
    return not (
        device_type.manufacturer is None
        and device_type.eep.manufacturer is not None
        and device_type.eep in PRODUCT_EEPS
    )


def _products_first(device_type_ids: list[str]) -> list[str]:
    """Return the device types ordered by label, the products before the profiles."""
    return sorted(
        device_type_ids,
        key=lambda device_type_id: (
            DEVICE_TYPES[device_type_id].manufacturer is None,
            _device_type_label(DEVICE_TYPES[device_type_id]).casefold(),
        ),
    )


def _is_sensor(device_type: DeviceType) -> bool:
    """Return whether a device only reports, and every value it reports has a sensor.

    A device that reports water is added as a water sensor.
    """
    if device_type.id in NOT_ONLY_A_SENSOR | NO_END_OF_MOTION:
        return False
    entities = EEP_SPECIFICATIONS[device_type.eep].entities
    observables = {
        observable for entity in entities for observable in entity.observables
    }
    return (
        bool(observables)
        and observables <= OBSERVED_SENSORS.keys() | OBSERVED_BINARY_SENSORS.keys()
        and Observable.WATER_DETECTED not in observables
        and not any(entity.actions for entity in entities)
    )


def _is_actuator(device_type: DeviceType, actions: frozenset[Instructable]) -> bool:
    """Return whether a device has entities for these commands, and for no others.

    A device with further commands, such as those of a cover, has no entities
    for them. A device may also be taught in, which its button does.
    """
    commands = [
        entity.actions
        for entity in EEP_SPECIFICATIONS[device_type.eep].entities
        if entity.actions
    ]
    return any(entity_actions <= actions for entity_actions in commands) and all(
        entity_actions <= actions
        or entity_actions <= TEACH_IN_ACTIONS
        or entity_actions <= ACTIONS_WITHOUT_ENTITY
        for entity_actions in commands
    )


def _is_switch(device_type: DeviceType) -> bool:
    """Return whether a device is an actuator whose outputs are switched on and off.

    An output that can also be dimmed is switched fully on or off, as the YAML
    switches do.
    """
    return _is_actuator(device_type, SWITCH_ACTIONS)


def _is_light(device_type: DeviceType) -> bool:
    """Return whether a device is a dimmer."""
    return _is_actuator(device_type, LIGHT_ACTIONS)


def _is_addressed(device_type: DeviceType) -> bool:
    """Return whether the telegrams for a device are addressed to its ID.

    Such a device is sent to from the address of the dongle. The other actuators
    react to a sender they have learned, so each of them is taught one of its own.
    """
    return EEP_SPECIFICATIONS[device_type.eep].uses_addressed_sending


def _next_sender_slot(
    hass: HomeAssistant, config_entry: EnOceanConfigEntry, gateway: Gateway
) -> int | None:
    """Return the sender slot for the next device that is taught in, if one is free.

    The slots are given out from the highest down. The slot of a removed device
    is only given out again when every slot was used, because that device may
    still be installed and react to its sender. A slot is not free while the
    gateway teaches a device in from it, or if a light configured in YAML sends
    from it.
    """
    stored = {
        subentry.data.get(CONF_SENDER_SLOT)
        for subentry in config_entry.subentries.values()
    }
    in_use = gateway.sender_slots
    yaml_senders = hass.data.get(DATA_YAML_SENDERS, set())
    free = sorted(
        (
            int(slot)
            for slot, sender in sender_slots(gateway).items()
            if slot.isdecimal()
            and int(slot) in TEACH_IN_SENDER_SLOTS
            and slot not in stored
            and not in_use[sender]
            and int(sender) not in yaml_senders
        ),
        reverse=True,
    )
    lowest = config_entry.data.get(CONF_LOWEST_SENDER_SLOT, TEACH_IN_SENDER_SLOTS.stop)
    return next((slot for slot in free if slot < lowest), free[0] if free else None)


def _is_button(device_type: DeviceType) -> bool:
    """Return whether a device has buttons, and reports nothing but what they do."""
    entities = EEP_SPECIFICATIONS[device_type.eep].entities
    observables = {
        observable for entity in entities for observable in entity.observables
    }
    return observables == {Observable.BUTTON_EVENT} and not any(
        entity.actions for entity in entities
    )


def _device_type_selector(
    device_type_ids: list[str], mode: SelectSelectorMode, *, sort: bool
) -> SelectSelector:
    """Return the selector that asks for one of the device types."""
    return SelectSelector(
        SelectSelectorConfig(
            options=[
                SelectOptionDict(
                    value=device_type_id,
                    label=_device_type_label(DEVICE_TYPES[device_type_id]),
                )
                for device_type_id in device_type_ids
            ],
            mode=mode,
            sort=sort,
        )
    )


def _device_schema(
    device_type_ids: list[str], mode: SelectSelectorMode, *, sort: bool
) -> probatio.Schema:
    """Return the form that asks for one of the device types and the ID of a device."""
    return probatio.Schema(
        {
            probatio.Required(CONF_DEVICE_TYPE_ID): _device_type_selector(
                device_type_ids, mode, sort=sort
            ),
            probatio.Required(CONF_ID): cv.string,
        }
    )


# A pushbutton or rocker switch: the rocker switch as YAML knew it unless another
# type is chosen. Only that one has a binary sensor, which can have a device class.
ROCKER_SWITCH_SCHEMA = probatio.Schema(
    {
        probatio.Required(
            CONF_DEVICE_TYPE_ID, default=DEVICE_TYPE_ROCKER_SWITCH
        ): _device_type_selector(
            _products_first(
                [
                    device_type_id
                    for device_type_id, device_type in DEVICE_TYPES.items()
                    if _is_button(device_type) and _is_offered(device_type)
                ]
            ),
            SelectSelectorMode.DROPDOWN,
            sort=False,
        ),
        probatio.Required(CONF_ID): cv.string,
        Optional(
            CONF_DEVICE_CLASS,
            visible={"field": CONF_DEVICE_TYPE_ID, "value": DEVICE_TYPE_ROCKER_SWITCH},
        ): SelectSelector(
            SelectSelectorConfig(
                options=[cls.value for cls in BinarySensorDeviceClass],
                mode=SelectSelectorMode.DROPDOWN,
                translation_key="binary_sensor_device_class",
                sort=True,
            )
        ),
    }
)
WATER_SENSOR_SCHEMA = _device_schema(
    WATER_SENSOR_DEVICE_TYPES, SelectSelectorMode.LIST, sort=False
)
SENSOR_SCHEMA = _device_schema(
    _products_first(
        list(
            dict.fromkeys(
                [
                    *(
                        device_type_id
                        for device_type_id, device_type in DEVICE_TYPES.items()
                        if _is_sensor(device_type) and _is_offered(device_type)
                    ),
                    *ROOM_PANEL_DEVICE_TYPES,
                ]
            )
        )
    ),
    SelectSelectorMode.DROPDOWN,
    sort=False,
)
LIGHT_SCHEMA = _device_schema(
    _products_first(
        [
            device_type_id
            for device_type_id, device_type in DEVICE_TYPES.items()
            if _is_light(device_type) and _is_offered(device_type)
        ]
    ),
    SelectSelectorMode.DROPDOWN,
    sort=False,
)
SWITCH_DEVICE_TYPES = _products_first(
    [
        device_type_id
        for device_type_id, device_type in DEVICE_TYPES.items()
        if _is_switch(device_type) and _is_offered(device_type)
    ]
)
SWITCH_SCHEMA = _device_schema(
    SWITCH_DEVICE_TYPES, SelectSelectorMode.DROPDOWN, sort=False
)
# An ESP2 dongle can neither address a telegram to a device nor send a telegram of
# variable length, which the addressed actuators need
ESP2_SWITCH_SCHEMA = _device_schema(
    [
        device_type_id
        for device_type_id in SWITCH_DEVICE_TYPES
        if not _is_addressed(DEVICE_TYPES[device_type_id])
    ],
    SelectSelectorMode.DROPDOWN,
    sort=False,
)


ENOCEAN_DONGLE_GLOBS = ["/dev/tty*FTOA2PV*", "/dev/serial/by-id/*EnOcean*"]
# Matches any USB serial adapter, so these ports are listed without probing them
GENERIC_SERIAL_GLOBS = ["/dev/tty.usbserial-*"]


def _detect_usb_dongle(globs_to_test: list[str]) -> list[str]:
    """Return a list of candidate paths for USB EnOcean dongles.

    This method is currently a bit simplistic, it may need to be
    improved to support more configurations and OS.
    """
    found_paths = []
    for current_glob in globs_to_test:
        found_paths.extend(glob.glob(current_glob))

    return found_paths


class EnOceanFlowHandler(ConfigFlow, domain=DOMAIN):
    """Handle the enOcean config flows."""

    VERSION = 1
    MANUAL_PATH_VALUE = "manual"

    def __init__(self) -> None:
        """Initialize the EnOcean config flow."""
        self.data: dict[str, Any] = {}

    @classmethod
    @callback
    @override
    def async_get_supported_subentry_types(
        cls, config_entry: EnOceanConfigEntry
    ) -> dict[str, type[ConfigSubentryFlow]]:
        """Return the subentries a gateway can have."""
        return {SUBENTRY_TYPE_DEVICE: EnOceanDeviceSubentryFlowHandler}

    @override
    async def async_step_usb(self, discovery_info: UsbServiceInfo) -> ConfigFlowResult:
        """Handle usb discovery."""
        discovery_info.device = await self.hass.async_add_executor_job(
            usb.get_serial_by_id, discovery_info.device
        )

        # A dongle can show up as several serial ports with the same USB identity: a
        # FAM-USB has two, of which one is connected to the radio module. Only the
        # port on which a dongle answers may claim that identity.
        if await detect_serial_protocol(discovery_info.device) is None:
            return self.async_abort(reason="invalid_dongle_path")

        unique_id = usb_unique_id_from_service_info(discovery_info)

        await self.async_set_unique_id(unique_id)
        self._abort_if_unique_id_configured(
            updates={CONF_DEVICE: discovery_info.device}
        )

        self.data[CONF_DEVICE] = discovery_info.device
        self.context["title_placeholders"] = {
            "name": human_readable_device_name(
                discovery_info.device,
                discovery_info.serial_number,
                discovery_info.manufacturer,
                discovery_info.description,
                discovery_info.vid,
                discovery_info.pid,
            )
        }
        return await self.async_step_usb_confirm()

    async def async_step_usb_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle USB Discovery confirmation."""
        if user_input is not None:
            return await self.async_step_manual({CONF_DEVICE: self.data[CONF_DEVICE]})
        return self.async_show_form(
            step_id="usb_confirm",
            description_placeholders={
                "manufacturer": MANUFACTURER,
                "device": self.data.get(CONF_DEVICE, ""),
            },
        )

    async def async_step_import(self, import_data: dict[str, Any]) -> ConfigFlowResult:
        """Import a yaml configuration."""

        protocol = await detect_serial_protocol(import_data[CONF_DEVICE])
        if protocol is None:
            LOGGER.warning(
                "Cannot import yaml configuration: %s is not a valid dongle path",
                import_data[CONF_DEVICE],
            )
            return self.async_abort(reason="invalid_dongle_path")

        return self.create_enocean_entry(import_data, protocol)

    @override
    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle an EnOcean config flow start."""
        return await self.async_step_detect()

    async def async_step_detect(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Propose a list of detected dongles."""
        if user_input is not None:
            if user_input[CONF_DEVICE] == self.MANUAL_PATH_VALUE:
                return await self.async_step_manual()
            return await self.async_step_manual(user_input)

        candidates = await self.hass.async_add_executor_job(
            _detect_usb_dongle, ENOCEAN_DONGLE_GLOBS
        )
        # Only a port with a dongle is listed: a FAM-USB, for example, shows up as
        # two serial ports, of which one is connected to the radio module.
        protocols = await asyncio.gather(
            *(detect_serial_protocol(path) for path in candidates)
        )
        devices = [
            path
            for path, protocol in zip(candidates, protocols, strict=True)
            if protocol is not None
        ]
        devices.extend(
            await self.hass.async_add_executor_job(
                _detect_usb_dongle, GENERIC_SERIAL_GLOBS
            )
        )
        if len(devices) == 0:
            return await self.async_step_manual()
        devices.append(self.MANUAL_PATH_VALUE)

        return self.async_show_form(
            step_id="detect",
            data_schema=probatio.Schema(
                {
                    probatio.Required(CONF_DEVICE): SelectSelector(
                        SelectSelectorConfig(
                            options=devices,
                            translation_key="devices",
                            mode=SelectSelectorMode.LIST,
                        )
                    )
                }
            ),
        )

    async def async_step_manual(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Request manual USB dongle path."""
        errors = {}
        if user_input is not None:
            protocol = await detect_serial_protocol(user_input[CONF_DEVICE])
            if protocol is not None:
                return self.create_enocean_entry(user_input, protocol)
            errors = {CONF_DEVICE: ERROR_INVALID_DONGLE_PATH}

        return self.async_show_form(
            step_id="manual",
            data_schema=self.add_suggested_values_to_schema(MANUAL_SCHEMA, user_input),
            errors=errors,
        )

    def create_enocean_entry(
        self, user_input: dict[str, Any], protocol: SerialProtocol
    ) -> ConfigFlowResult:
        """Create an entry for the provided configuration."""
        return self.async_create_entry(
            title=MANUFACTURER, data={**user_input, CONF_PROTOCOL: protocol.value}
        )


class EnOceanDeviceSubentryFlowHandler(ConfigSubentryFlow):
    """Handle adding an EnOcean device to a gateway."""

    def __init__(self) -> None:
        """Initialize the flow."""
        # The device that is stored once it was taught in
        self._device: dict[str, str] = {}

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Let the user choose the kind of device to add."""
        return self.async_show_menu(
            step_id="user",
            menu_options=[
                "light",
                "rocker_switch",
                "sensor",
                "switch",
                "water_sensor",
            ],
        )

    def _is_configured(self, address: str) -> bool:
        """Return whether the gateway has a device with this address."""
        return any(
            subentry.unique_id == address
            for subentry in self._get_entry().subentries.values()
        )

    async def async_step_rocker_switch(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Add a pushbutton or a rocker switch."""
        errors: dict[str, str] = {}
        if user_input is not None:
            try:
                address = str(device_address(user_input[CONF_ID]))
            except ValueError:
                errors[CONF_ID] = ERROR_INVALID_DEVICE_ID
            else:
                if self._is_configured(address):
                    errors[CONF_ID] = "already_configured_device"
                else:
                    device_type_id: str = user_input[CONF_DEVICE_TYPE_ID]
                    data = {CONF_ID: address, CONF_DEVICE_TYPE_ID: device_type_id}
                    if CONF_DEVICE_CLASS in user_input:
                        data[CONF_DEVICE_CLASS] = user_input[CONF_DEVICE_CLASS]
                    name = (
                        "Rocker switch"
                        if device_type_id == DEVICE_TYPE_ROCKER_SWITCH
                        else _device_type_name(DEVICE_TYPES[device_type_id])
                    )
                    return self.async_create_entry(
                        title=f"{name} {address}", data=data, unique_id=address
                    )

        return self.async_show_form(
            step_id="rocker_switch",
            data_schema=self.add_suggested_values_to_schema(
                ROCKER_SWITCH_SCHEMA, user_input
            ),
            errors=errors,
        )

    async def async_step_sensor(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Add a device that reports values, such as a temperature sensor."""
        return await self._async_step_library_device(
            "sensor", SENSOR_SCHEMA, user_input
        )

    async def async_step_water_sensor(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Add a water sensor."""
        return await self._async_step_library_device(
            "water_sensor", WATER_SENSOR_SCHEMA, user_input
        )

    async def async_step_light(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Add a dimmer."""
        return await self._async_step_actuator("light", LIGHT_SCHEMA, user_input)

    async def async_step_switch(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Add an actuator that switches, such as a relay."""
        protocol = self._get_entry().data.get(CONF_PROTOCOL, SerialProtocol.ESP3)
        return await self._async_step_actuator(
            "switch",
            ESP2_SWITCH_SCHEMA if protocol == SerialProtocol.ESP2 else SWITCH_SCHEMA,
            user_input,
        )

    async def _async_step_actuator(
        self,
        step_id: str,
        schema: probatio.Schema,
        user_input: dict[str, Any] | None,
    ) -> SubentryFlowResult:
        """Add a device that Home Assistant sends commands to.

        A device that is addressed by its ID is stored at once. Any other one
        first has to learn a sender.
        """
        errors: dict[str, str] = {}
        if user_input is not None:
            try:
                address = str(device_address(user_input[CONF_ID]))
            except ValueError:
                errors[CONF_ID] = ERROR_INVALID_DEVICE_ID
            else:
                if self._is_configured(address):
                    errors[CONF_ID] = "already_configured_device"
                else:
                    device_type_id = user_input[CONF_DEVICE_TYPE_ID]
                    self._device = {
                        CONF_ID: address,
                        CONF_DEVICE_TYPE_ID: device_type_id,
                    }
                    if _is_addressed(DEVICE_TYPES[device_type_id]):
                        return self._async_create_device(SENDER_SLOT_EURID)
                    return await self.async_step_teach_in()

        return self.async_show_form(
            step_id=step_id,
            data_schema=self.add_suggested_values_to_schema(schema, user_input),
            errors=errors,
        )

    async def async_step_teach_in(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Give the actuator a sender of its own, and teach it in now or later.

        An actuator that is taught in later, with its button, gets its sender at
        once: nothing it is sent before then can reach another actuator.
        """
        errors: dict[str, str] = {}
        if user_input is not None:
            if self._is_configured(self._device[CONF_ID]):
                return self.async_abort(reason="already_configured_device")
            entry = self._get_entry()
            address = device_address(self._device[CONF_ID])
            later: bool = user_input[CONF_TEACH_IN_LATER]
            if entry.state is not ConfigEntryState.LOADED or not (
                later or entry.runtime_data.is_connected
            ):
                errors["base"] = "not_connected"
            elif (gateway := entry.runtime_data).device_spec(address) is not None:
                # it is being taught in from another dialog
                return self.async_abort(reason="already_configured_device")
            elif (slot := _next_sender_slot(self.hass, entry, gateway)) is None:
                errors["base"] = "no_free_sender_slot"
            else:
                # The gateway only sends to a device it knows, and a slot is taken
                # once a device has it. The gateway keeps the device, which is
                # stored next, unless its learn telegram could not be sent.
                gateway.add_device(
                    address,
                    DEVICE_TYPES[self._device[CONF_DEVICE_TYPE_ID]],
                    sender=sender_slots(gateway)[str(slot)],
                )
                if later or await async_send_command(gateway, address, LearnTelegram()):
                    return self._async_create_device(str(slot))
                if gateway.device_spec(address) is not None:
                    gateway.remove_device(address)
                errors["base"] = "teach_in_failed"

        return self.async_show_form(
            step_id="teach_in",
            data_schema=self.add_suggested_values_to_schema(
                TEACH_IN_SCHEMA, user_input
            ),
            errors=errors,
        )

    @callback
    def _async_create_device(self, sender_slot: str) -> SubentryFlowResult:
        """Store the actuator with the sender it is sent to from."""
        address = self._device[CONF_ID]
        name = _device_type_name(DEVICE_TYPES[self._device[CONF_DEVICE_TYPE_ID]])
        return self.async_create_entry(
            title=f"{name} {address}",
            data={**self._device, CONF_SENDER_SLOT: sender_slot},
            unique_id=address,
        )

    async def _async_step_library_device(
        self,
        step_id: str,
        schema: probatio.Schema,
        user_input: dict[str, Any] | None,
    ) -> SubentryFlowResult:
        """Add a device of a type which the enocean-async library decodes."""
        errors: dict[str, str] = {}
        if user_input is not None:
            try:
                address = str(device_address(user_input[CONF_ID]))
            except ValueError:
                errors[CONF_ID] = ERROR_INVALID_DEVICE_ID
            else:
                if self._is_configured(address):
                    errors[CONF_ID] = "already_configured_device"
                else:
                    device_type_id = user_input[CONF_DEVICE_TYPE_ID]
                    name = _device_type_name(DEVICE_TYPES[device_type_id])
                    return self.async_create_entry(
                        title=f"{name} {address}",
                        data={CONF_ID: address, CONF_DEVICE_TYPE_ID: device_type_id},
                        unique_id=address,
                    )

        return self.async_show_form(
            step_id=step_id,
            data_schema=self.add_suggested_values_to_schema(schema, user_input),
            errors=errors,
        )
