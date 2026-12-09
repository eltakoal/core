"""Representation of an EnOcean device."""

import re
from typing import override

from enocean_async import (
    EURID,
    BaseAddress,
    DeviceAddress,
    DeviceType,
    Gateway,
    Instruction,
    Observable,
    Observation,
    SenderAddress,
)
from enocean_async.address import Address
from enocean_async.protocol.erp1.telegram import ERP1Telegram
from enocean_async.protocol.esp3.packet import ESP3Packet, ESP3PacketType
from enocean_async.protocol.esp3.response import ResponseCode

from homeassistant.core import callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.dispatcher import async_dispatcher_connect, dispatcher_send
from homeassistant.helpers.entity import Entity

from .const import (
    DOMAIN,
    LOGGER,
    NAMED_ENTITY_KEYS,
    SENDER_SLOT_EURID,
    SIGNAL_OBSERVATION,
    SIGNAL_RECEIVE_MESSAGE,
    SIGNAL_SEND_MESSAGE,
)

# A device ID as it can be typed: eight hexadecimal digits, with a colon, a dash, a
# space or nothing between its four bytes
_TYPED_DEVICE_ID = re.compile(
    r"([0-9A-Fa-f]{2})[ :-]?([0-9A-Fa-f]{2})[ :-]?([0-9A-Fa-f]{2})[ :-]?([0-9A-Fa-f]{2})"
)


def _with_colons(device_id: str) -> str:
    """Return a typed device ID with colons between its bytes, as the library reads it.

    Raise ValueError if it is not eight hexadecimal digits.
    """
    if (typed := _TYPED_DEVICE_ID.fullmatch(device_id.strip())) is None:
        raise ValueError(f"{device_id} is not a device ID")
    return ":".join(typed.groups())


def device_address(device_id: str | list[int]) -> DeviceAddress:
    """Return the address a device with this ID sends from.

    A typed ID can have a colon, a dash, a space or nothing between its bytes; an ID
    from YAML is a list of its bytes. Raise ValueError if no device can have this ID.
    """
    address = Address(
        _with_colons(device_id) if isinstance(device_id, str) else device_id
    )
    if address.is_eurid:
        return EURID(int(address))
    if address.is_base_address:
        return BaseAddress(int(address))
    raise ValueError(f"{address} is not the address of a device")


def sender_slots(gateway: Gateway) -> dict[str, SenderAddress]:
    """Return the addresses the dongle can send from, by the name of their slot.

    A slot is the offset of an address in the range of the base ID of the dongle,
    or SENDER_SLOT_EURID for the address of the dongle itself.
    """
    base_id = gateway.base_id
    return {
        (
            str(int(sender) - int(base_id))
            if isinstance(sender, BaseAddress) and base_id is not None
            else SENDER_SLOT_EURID
        ): sender
        for sender in gateway.sender_slots
    }


async def async_send_command(
    gateway: Gateway, address: DeviceAddress, command: Instruction
) -> bool:
    """Send a command to a device; return whether the dongle took it."""
    try:
        result = await gateway.send_command(address, command)
    except (ConnectionError, ValueError) as err:
        LOGGER.debug("Could not send %s to %s: %s", command.action, address, err)
        return False
    return (
        result.response is not None and result.response.return_code is ResponseCode.OK
    )


def combine_hex(dev_id: list[int]) -> int:
    """Combine list of integer values to one big integer.

    This function replaces the previously used function from the
    enocean library and is considered tech debt that will have
    to be replaced.
    """
    value = 0
    for byte in dev_id:
        value = (value << 8) | (byte & 0xFF)
    return value


class EnOceanEntity(Entity):
    """Parent class for all entities associated with the EnOcean component."""

    def __init__(self, dev_id: list[int]) -> None:
        """Initialize the device."""
        self.address: SenderAddress | None = None

        try:
            address = Address(dev_id)
            if address.is_eurid:
                self.address = EURID(int(address))
            elif address.is_base_address:
                self.address = BaseAddress(int(address))
        except ValueError:
            self.address = None

    @override
    async def async_added_to_hass(self) -> None:
        """Register callbacks."""
        self.async_on_remove(
            async_dispatcher_connect(
                self.hass, SIGNAL_RECEIVE_MESSAGE, self._message_received_callback
            )
        )

    def _message_received_callback(self, telegram: ERP1Telegram) -> None:
        """Handle incoming packets."""
        if not self.address:
            return

        if telegram.sender == self.address:
            self.value_changed(telegram)

    def value_changed(self, telegram: ERP1Telegram) -> None:
        """Update the internal state of the device when a packet arrives."""

    def send_command(
        self, data: list[int], optional: list[int], packet_type: ESP3PacketType
    ) -> None:
        """Send a command via the EnOcean dongle.

        If data and optional are valid bytes; otherwise, ignore.
        """
        try:
            packet = ESP3Packet(packet_type, data=bytes(data), optional=bytes(optional))
            dispatcher_send(self.hass, SIGNAL_SEND_MESSAGE, packet)
        except ValueError as err:
            LOGGER.warning(
                "Failed to send command: invalid data or optional bytes: %s", err
            )


class EnOceanObservedEntity(Entity):
    """Parent class of the entities whose telegrams the enocean-async library decodes.

    The library tells what it observed for an entity of a device; the entity
    does not look at telegrams.
    """

    _attr_has_entity_name = True
    _attr_should_poll = False

    def __init__(
        self,
        gateway: Gateway,
        address: DeviceAddress,
        device_type: DeviceType,
        device_name: str,
        entity_key: str,
    ) -> None:
        """Initialize the entity of a device the gateway decodes."""
        self._gateway = gateway
        self._address = address
        self._entity_key = entity_key
        # The entities of the device in the library that this entity follows
        self._observed_keys = {entity_key}
        self._attr_unique_id = f"{address}.{entity_key}"
        if entity_key in NAMED_ENTITY_KEYS:
            self._attr_translation_key = entity_key
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, str(address))},
            name=device_name,
            manufacturer=(
                device_type.manufacturer.display_name
                if device_type.manufacturer
                else None
            ),
            model=device_type.model,
            serial_number=str(address),
        )

    @override
    async def async_added_to_hass(self) -> None:
        """Start to follow what the gateway observes."""
        self._attr_available = self._gateway.is_connected
        self.async_on_remove(
            async_dispatcher_connect(
                self.hass, SIGNAL_OBSERVATION, self._async_handle_observation
            )
        )

    @callback
    def _async_handle_observation(self, observation: Observation) -> None:
        """Follow the connection of the gateway and the observations of this entity."""
        if Observable.CONNECTION_STATUS in observation.values:
            self._attr_available = (
                observation.values[Observable.CONNECTION_STATUS] == "connected"
            )
        elif (
            observation.device == self._address
            and observation.entity in self._observed_keys
        ):
            self._update_from_observation(observation)
        else:
            return
        self.async_write_ha_state()

    def _update_from_observation(self, observation: Observation) -> None:
        """Update the state from an observation of this entity."""

    async def _async_send_command(self, command: Instruction) -> None:
        """Send a command to the device; raise if the dongle did not take it."""
        if not await async_send_command(self._gateway, self._address, command):
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="command_not_sent"
            )
