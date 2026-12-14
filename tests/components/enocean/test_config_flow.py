"""Tests for EnOcean config flow."""

import asyncio
from types import MappingProxyType
from typing import Any
from unittest.mock import AsyncMock, Mock, patch

from enocean_async import (
    DEVICE_TYPES,
    EEP_SPECIFICATIONS,
    EURID,
    BaseAddress,
    LearnTelegram,
    SerialProtocol,
)
from enocean_async.gateway import SendResult
from enocean_async.protocol.erp1.rorg import RORG
from enocean_async.protocol.erp1.telegram import ERP1Telegram
from enocean_async.protocol.esp3.response import ResponseCode, ResponseTelegram
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_capture_events
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.binary_sensor import DOMAIN as BINARY_SENSOR_DOMAIN
from homeassistant.components.button import DOMAIN as BUTTON_DOMAIN, ButtonService
from homeassistant.components.enocean.config_flow import (
    CONF_TEACH_IN_LATER,
    EnOceanFlowHandler,
)
from homeassistant.components.enocean.const import (
    CONF_DEVICE_TYPE_ID,
    CONF_LOWEST_SENDER_SLOT,
    CONF_PROTOCOL,
    CONF_SENDER_SLOT,
    DEVICE_TYPE_ROCKER_SWITCH,
    DOMAIN,
    MANUFACTURER,
    NAMED_ENTITY_KEYS,
    OBSERVED_BINARY_SENSORS,
    OBSERVED_SENSORS,
    SUBENTRY_TYPE_DEVICE,
)
from homeassistant.components.event import DOMAIN as EVENT_DOMAIN
from homeassistant.components.light import DOMAIN as LIGHT_DOMAIN
from homeassistant.components.sensor import DOMAIN as SENSOR_DOMAIN
from homeassistant.components.switch import DOMAIN as SWITCH_DOMAIN
from homeassistant.config_entries import (
    SOURCE_IMPORT,
    SOURCE_USB,
    SOURCE_USER,
    ConfigEntryState,
    ConfigSubentry,
    ConfigSubentryData,
    SubentryFlowResult,
)
from homeassistant.const import (
    ATTR_DEVICE_CLASS,
    CONF_DEVICE,
    CONF_DEVICE_CLASS,
    CONF_ID,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
    TargetKey,
)
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType, InvalidData
from homeassistant.helpers.service_info.usb import UsbServiceInfo
from homeassistant.setup import async_setup_component

from .conftest import GATEWAY_EURID

DETECT_METHOD = "homeassistant.components.enocean.config_flow.detect_serial_protocol"
GLOB_METHOD = "homeassistant.components.enocean.config_flow.glob.glob"
SETUP_ENTRY_METHOD = "homeassistant.components.enocean.async_setup_entry"


async def test_user_flow_cannot_create_multiple_instances(hass: HomeAssistant) -> None:
    """Test that the user flow aborts if an instance is already configured."""
    entry = MockConfigEntry(
        domain=DOMAIN, data={CONF_DEVICE: "/already/configured/path"}
    )
    entry.add_to_hass(hass)

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "single_instance_allowed"


async def test_user_flow_with_detected_dongle(hass: HomeAssistant) -> None:
    """Test the user flow with a detected EnOcean dongle."""
    FAKE_DONGLE_PATH = "/fake/dongle"

    with (
        patch(GLOB_METHOD, side_effect=[[FAKE_DONGLE_PATH], [], []]),
        patch(DETECT_METHOD, return_value=SerialProtocol.ESP3),
    ):
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": SOURCE_USER}
        )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "detect"
    devices = result["data_schema"].schema.get(CONF_DEVICE).config.get("options")
    assert FAKE_DONGLE_PATH in devices
    assert EnOceanFlowHandler.MANUAL_PATH_VALUE in devices


@pytest.mark.parametrize(
    ("found_paths", "expected_devices", "expected_probed_paths"),
    [
        pytest.param(
            [[], ["/fake/silent/port", "/fake/dongle"], []],
            ["/fake/dongle"],
            {"/fake/silent/port", "/fake/dongle"},
            id="port_without_dongle_is_hidden",
        ),
        pytest.param(
            [[], [], ["/dev/tty.usbserial-1234"]],
            ["/dev/tty.usbserial-1234"],
            set(),
            id="generic_serial_port_is_listed_without_probing",
        ),
    ],
)
async def test_user_flow_lists_answering_dongles(
    hass: HomeAssistant,
    found_paths: list[list[str]],
    expected_devices: list[str],
    expected_probed_paths: set[str],
) -> None:
    """Test that the user flow only probes and lists the right ports."""

    async def detect(port: str) -> SerialProtocol | None:
        return SerialProtocol.ESP2 if port == "/fake/dongle" else None

    with (
        patch(GLOB_METHOD, side_effect=found_paths),
        patch(DETECT_METHOD, side_effect=detect) as detect_mock,
    ):
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": SOURCE_USER}
        )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "detect"
    devices = result["data_schema"].schema.get(CONF_DEVICE).config.get("options")
    assert devices == [*expected_devices, EnOceanFlowHandler.MANUAL_PATH_VALUE]
    probed_paths = {detect_call.args[0] for detect_call in detect_mock.call_args_list}
    assert probed_paths == expected_probed_paths


async def test_user_flow_with_no_answering_dongle(hass: HomeAssistant) -> None:
    """Test the user flow when no dongle answers on the detected ports."""
    with (
        patch(GLOB_METHOD, side_effect=[["/fake/silent/port"], [], []]),
        patch(DETECT_METHOD, return_value=None),
    ):
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": SOURCE_USER}
        )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "manual"


async def test_user_flow_with_no_detected_dongle(hass: HomeAssistant) -> None:
    """Test the user flow with no detected EnOcean dongle."""
    with patch(GLOB_METHOD, return_value=[]):
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": SOURCE_USER}
        )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "manual"


async def test_detection_flow_with_valid_path(hass: HomeAssistant) -> None:
    """Test the detection flow with a valid path selected."""
    USER_PROVIDED_PATH = "/user/provided/path"

    with patch(DETECT_METHOD, return_value=SerialProtocol.ESP3):
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": "detect"}, data={CONF_DEVICE: USER_PROVIDED_PATH}
        )

    # pylint: disable-next=home-assistant-tests-config-flow-unique-id
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"][CONF_DEVICE] == USER_PROVIDED_PATH


async def test_detection_flow_with_custom_path(hass: HomeAssistant) -> None:
    """Test the detection flow with custom path selected."""
    USER_PROVIDED_PATH = EnOceanFlowHandler.MANUAL_PATH_VALUE

    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": "detect"},
        data={CONF_DEVICE: USER_PROVIDED_PATH},
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "manual"


async def test_detection_flow_with_invalid_path(hass: HomeAssistant) -> None:
    """Test the detection flow with an invalid path selected."""
    USER_PROVIDED_PATH = "/invalid/path"

    with patch(DETECT_METHOD, return_value=None):
        result = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={"source": "detect"},
            data={CONF_DEVICE: USER_PROVIDED_PATH},
        )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "manual"
    assert CONF_DEVICE in result["errors"]

    with (
        patch(DETECT_METHOD, return_value=SerialProtocol.ESP3),
        patch(SETUP_ENTRY_METHOD, AsyncMock(return_value=None)),
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_DEVICE: USER_PROVIDED_PATH}
        )

    # pylint: disable-next=home-assistant-tests-config-flow-unique-id
    assert result["type"] is FlowResultType.CREATE_ENTRY


async def test_manual_flow_with_valid_path(hass: HomeAssistant) -> None:
    """Test the manual flow with a valid path."""
    USER_PROVIDED_PATH = "/user/provided/path"

    with patch(DETECT_METHOD, return_value=SerialProtocol.ESP3):
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": "manual"}, data={CONF_DEVICE: USER_PROVIDED_PATH}
        )

    # pylint: disable-next=home-assistant-tests-config-flow-unique-id
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"][CONF_DEVICE] == USER_PROVIDED_PATH


@pytest.mark.parametrize(
    ("protocol", "expected_protocol"),
    [
        pytest.param(SerialProtocol.ESP3, "esp3", id="esp3_dongle"),
        pytest.param(SerialProtocol.ESP2, "esp2", id="esp2_dongle"),
    ],
)
async def test_manual_flow_stores_the_detected_protocol(
    hass: HomeAssistant, protocol: SerialProtocol, expected_protocol: str
) -> None:
    """Test that the flow stores the serial protocol of the dongle."""
    USER_PROVIDED_PATH = "/user/provided/path"

    with (
        patch(DETECT_METHOD, return_value=protocol) as detect_mock,
        patch(SETUP_ENTRY_METHOD, AsyncMock(return_value=None)),
    ):
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": "manual"}, data={CONF_DEVICE: USER_PROVIDED_PATH}
        )

    # pylint: disable-next=home-assistant-tests-config-flow-unique-id
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"] == {
        CONF_DEVICE: USER_PROVIDED_PATH,
        CONF_PROTOCOL: expected_protocol,
    }
    detect_mock.assert_awaited_once_with(USER_PROVIDED_PATH)


async def test_manual_flow_with_invalid_path(hass: HomeAssistant) -> None:
    """Test the manual flow with an invalid path."""
    USER_PROVIDED_PATH = "/user/provided/path"

    with patch(DETECT_METHOD, return_value=None):
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": "manual"}, data={CONF_DEVICE: USER_PROVIDED_PATH}
        )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "manual"
    assert CONF_DEVICE in result["errors"]

    with (
        patch(DETECT_METHOD, return_value=SerialProtocol.ESP3),
        patch(SETUP_ENTRY_METHOD, AsyncMock(return_value=None)),
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_DEVICE: USER_PROVIDED_PATH}
        )

    # pylint: disable-next=home-assistant-tests-config-flow-unique-id
    assert result["type"] is FlowResultType.CREATE_ENTRY


async def test_import_flow_with_valid_path(hass: HomeAssistant) -> None:
    """Test the import flow with a valid path."""
    DATA_TO_IMPORT = {CONF_DEVICE: "/valid/path/to/import"}

    with patch(DETECT_METHOD, return_value=SerialProtocol.ESP3):
        result = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={"source": SOURCE_IMPORT},
            data=DATA_TO_IMPORT,
        )

    # pylint: disable-next=home-assistant-tests-config-flow-unique-id
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"][CONF_DEVICE] == DATA_TO_IMPORT[CONF_DEVICE]


async def test_import_flow_with_invalid_path(hass: HomeAssistant) -> None:
    """Test the import flow with an invalid path."""
    DATA_TO_IMPORT = {CONF_DEVICE: "/invalid/path/to/import"}

    with patch(DETECT_METHOD, return_value=None):
        result = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={"source": SOURCE_IMPORT},
            data=DATA_TO_IMPORT,
        )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "invalid_dongle_path"


async def test_usb_discovery(
    hass: HomeAssistant,
) -> None:
    """Test usb discovery success path."""
    usb_discovery_info = UsbServiceInfo(
        device="/dev/enocean0",
        pid="6001",
        vid="0403",
        serial_number="1234",
        description="USB 300",
        manufacturer="EnOcean GmbH",
    )
    device = "/dev/enocean0"
    # test discovery step
    with patch(DETECT_METHOD, return_value=SerialProtocol.ESP3):
        result = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={"source": SOURCE_USB},
            data=usb_discovery_info,
        )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "usb_confirm"
    assert result["errors"] is None

    # test device path
    with (
        patch(DETECT_METHOD, return_value=SerialProtocol.ESP3),
        patch(SETUP_ENTRY_METHOD, AsyncMock(return_value=None)),
        patch(
            "homeassistant.components.usb.get_serial_by_id",
            side_effect=lambda x: x,
        ),
    ):
        result = await hass.config_entries.flow.async_configure(result["flow_id"], {})

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == MANUFACTURER
    assert result["data"] == {"device": device, "protocol": "esp3"}
    assert result["context"]["unique_id"] == "0403:6001_1234_EnOcean GmbH_USB 300"
    assert result["context"]["title_placeholders"] == {
        "name": "USB 300 - /dev/enocean0, s/n: 1234 - EnOcean GmbH - 0403:6001"
    }
    assert result["result"].state is ConfigEntryState.LOADED


async def test_usb_discovery_already_configured_updates_path(
    hass: HomeAssistant,
) -> None:
    """Test usb discovery aborts when already configured and updates device path."""
    # Existing entry with the same unique_id but an old device path
    existing_entry = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_DEVICE: "/dev/enocean-old"},
        unique_id="0403:6001_1234_EnOcean GmbH_USB 300",
    )
    existing_entry.add_to_hass(hass)

    # New USB discovery for the same dongle but with an updated device path
    usb_discovery_info = UsbServiceInfo(
        device="/dev/enocean-new",
        pid="6001",
        vid="0403",
        serial_number="1234",
        description="USB 300",
        manufacturer="EnOcean GmbH",
    )

    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": SOURCE_USB},
        data=usb_discovery_info,
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "single_instance_allowed"


FAM_USB_RADIO_PORT = "/dev/serial/by-id/usb-EnOcean_GmbH_EnOcean_Programmer-if01-port0"
FAM_USB_OTHER_PORT = "/dev/serial/by-id/usb-EnOcean_GmbH_EnOcean_Programmer-if00-port0"


def _fam_usb_discovery_info(device: str) -> UsbServiceInfo:
    """Return what the USB discovery reports for a port of an Eltako FAM-USB."""
    return UsbServiceInfo(
        device=device,
        pid="6010",
        vid="0403",
        serial_number="1234",
        description="EnOcean Programmer V3.2 - EnOcean Programmer V3.2",
        manufacturer="EnOcean GmbH",
    )


async def _detect_fam_usb(path: str) -> SerialProtocol | None:
    """Answer as a FAM-USB does: its dongle speaks ESP2 on one of its two ports."""
    return SerialProtocol.ESP2 if path == FAM_USB_RADIO_PORT else None


async def test_usb_discovery_of_a_dongle_with_two_ports(hass: HomeAssistant) -> None:
    """Test that the port on which the dongle answers is the one that is set up."""
    with (
        patch(DETECT_METHOD, side_effect=_detect_fam_usb),
        patch(SETUP_ENTRY_METHOD, AsyncMock(return_value=True)),
    ):
        other_port = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={"source": SOURCE_USB},
            data=_fam_usb_discovery_info(FAM_USB_OTHER_PORT),
        )
        radio_port = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={"source": SOURCE_USB},
            data=_fam_usb_discovery_info(FAM_USB_RADIO_PORT),
        )

        assert other_port["type"] is FlowResultType.ABORT
        assert other_port["reason"] == "invalid_dongle_path"
        assert radio_port["type"] is FlowResultType.FORM
        assert radio_port["step_id"] == "usb_confirm"

        result = await hass.config_entries.flow.async_configure(
            radio_port["flow_id"], {}
        )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"] == {"device": FAM_USB_RADIO_PORT, "protocol": "esp2"}
    assert (
        result["context"]["unique_id"]
        == "0403:6010_1234_EnOcean GmbH_EnOcean Programmer V3.2 - EnOcean Programmer V3.2"
    )


async def test_usb_discovery_without_an_answering_dongle(hass: HomeAssistant) -> None:
    """Test that a port on which no dongle answers is not offered."""
    with patch(DETECT_METHOD, return_value=None):
        result = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={"source": SOURCE_USB},
            data=_fam_usb_discovery_info(FAM_USB_OTHER_PORT),
        )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "invalid_dongle_path"
    assert not hass.config_entries.flow.async_progress()


async def _open_add_device_form(
    hass: HomeAssistant, config_entry: MockConfigEntry, kind: str
) -> SubentryFlowResult:
    """Start the flow that adds a device and choose the kind of device."""
    result = await hass.config_entries.subentries.async_init(
        (config_entry.entry_id, SUBENTRY_TYPE_DEVICE), context={"source": SOURCE_USER}
    )
    assert result["type"] is FlowResultType.MENU
    assert result["step_id"] == "user"
    assert result["menu_options"] == [
        "light",
        "rocker_switch",
        "sensor",
        "switch",
        "water_sensor",
    ]

    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {"next_step_id": kind}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == kind
    assert not result["errors"]
    return result


async def _start_add_device_flow(
    hass: HomeAssistant, config_entry: MockConfigEntry, kind: str = "rocker_switch"
) -> SubentryFlowResult:
    """Set up the entry and open the form that adds a device of the given kind."""
    config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    return await _open_add_device_form(hass, config_entry, kind)


@pytest.mark.parametrize(
    ("options", "device_class"),
    [
        pytest.param({}, None, id="without_device_class"),
        pytest.param({CONF_DEVICE_CLASS: "door"}, "door", id="with_device_class"),
    ],
)
async def test_add_device(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_gateway: Mock,
    options: dict[str, str],
    device_class: str | None,
) -> None:
    """Test that a rocker switch added in the UI gets its binary sensor."""
    result = await _start_add_device_flow(hass, mock_config_entry)

    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        user_input={CONF_ID: "de:ad:be:ef", **options},
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    (subentry,) = mock_config_entry.subentries.values()
    assert subentry.subentry_type == SUBENTRY_TYPE_DEVICE
    assert subentry.title == "Rocker switch DE:AD:BE:EF"
    assert subentry.unique_id == "DE:AD:BE:EF"
    assert subentry.data == {
        CONF_ID: "DE:AD:BE:EF",
        CONF_DEVICE_TYPE_ID: DEVICE_TYPE_ROCKER_SWITCH,
        **options,
    }

    state = hass.states.get("binary_sensor.rocker_switch_de_ad_be_ef")
    assert state is not None
    assert state.attributes.get(ATTR_DEVICE_CLASS) == device_class

    events = async_capture_events(hass, "button_pressed")
    mock_gateway.add_erp1_received_callback.call_args.args[0](
        ERP1Telegram(RORG.RORG_RPS, b"\x70", EURID("DE:AD:BE:EF"), 0x30)
    )
    await hass.async_block_till_done()
    assert len(events) == 1

    # the gateway keeps running: the serial port is not closed and opened again
    assert mock_gateway.start.call_count == 1
    mock_gateway.stop.assert_not_called()


@pytest.mark.usefixtures("mock_gateway")
async def test_add_several_devices(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> None:
    """Test that every added device gets one binary sensor."""
    result = await _start_add_device_flow(hass, mock_config_entry)
    await hass.config_entries.subentries.async_configure(
        result["flow_id"], user_input={CONF_ID: "DE:AD:BE:01"}
    )
    await hass.async_block_till_done()

    result = await _open_add_device_form(hass, mock_config_entry, "rocker_switch")
    await hass.config_entries.subentries.async_configure(
        result["flow_id"], user_input={CONF_ID: "DE:AD:BE:02"}
    )
    await hass.async_block_till_done()

    assert sorted(hass.states.async_entity_ids(BINARY_SENSOR_DOMAIN)) == [
        "binary_sensor.rocker_switch_de_ad_be_01",
        "binary_sensor.rocker_switch_de_ad_be_02",
    ]


@pytest.mark.parametrize(
    "device_id",
    [
        pytest.param("nonsense", id="no_address"),
        pytest.param("DE:AD:BE", id="three_bytes"),
        pytest.param("DE:AD:BE:EF:00", id="five_bytes"),
        pytest.param("GG:AD:BE:EF", id="no_hex"),
        pytest.param("DEADBEE", id="seven_digits"),
        pytest.param("DEADBEEF0", id="nine_digits"),
        pytest.param("DE.AD.BE.EF", id="dots"),
        pytest.param("DE::AD:BE:EF", id="two_separators"),
        pytest.param("D:EA:DB:EEF", id="separators_inside_a_byte"),
        pytest.param("DE\tAD\tBE\tEF", id="tabs"),
        pytest.param("0xDEADBEEF", id="hex_prefix"),
        pytest.param("0x:AD:BE:EF", id="hex_prefix_as_a_byte"),
        pytest.param("+D:AD:BE:EF", id="sign"),
        pytest.param("１２:３４:５６:７８", id="full_width_digits"),
        pytest.param("FF:FF:FF:FF", id="broadcast_address"),
        pytest.param("FFFFFFFF", id="broadcast_address_without_separators"),
    ],
)
@pytest.mark.usefixtures("mock_gateway")
async def test_add_device_with_invalid_id(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, device_id: str
) -> None:
    """Test that an ID no EnOcean device can have is refused and can be corrected."""
    result = await _start_add_device_flow(hass, mock_config_entry)

    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], user_input={CONF_ID: device_id}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {CONF_ID: "invalid_device_id"}
    assert not mock_config_entry.subentries

    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], user_input={CONF_ID: "DE:AD:BE:EF"}
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert hass.states.get("binary_sensor.rocker_switch_de_ad_be_ef") is not None


@pytest.mark.parametrize(
    "device_id",
    [
        pytest.param("DEADBEEF", id="no_separators"),
        pytest.param("deadbeef", id="lower_case"),
        pytest.param("DE-AD-BE-EF", id="dashes"),
        pytest.param("DE AD BE EF", id="spaces"),
        pytest.param("DE:AD-BE EF", id="mixed_separators"),
        pytest.param(" DE:AD:BE:EF ", id="spaces_around"),
    ],
)
@pytest.mark.usefixtures("mock_gateway")
async def test_add_device_with_id_in_another_notation(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, device_id: str
) -> None:
    """Test that an ID can be typed with dashes, spaces or nothing between its bytes."""
    result = await _start_add_device_flow(hass, mock_config_entry)

    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], user_input={CONF_ID: device_id}
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    (subentry,) = mock_config_entry.subentries.values()
    assert subentry.unique_id == "DE:AD:BE:EF"
    assert subentry.data[CONF_ID] == "DE:AD:BE:EF"
    assert hass.states.get("binary_sensor.rocker_switch_de_ad_be_ef") is not None


@pytest.mark.parametrize(
    "device_id",
    [
        pytest.param("DE:AD:BE:EF", id="same_spelling"),
        pytest.param("de:ad:be:ef", id="lower_case"),
        pytest.param("DEADBEEF", id="no_separators"),
        pytest.param("DE-AD-BE-EF", id="dashes"),
    ],
)
@pytest.mark.usefixtures("mock_gateway")
async def test_add_device_that_is_already_configured(
    hass: HomeAssistant, device_id: str
) -> None:
    """Test that a device cannot be added twice."""
    config_entry = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_DEVICE: "/dev/ttyUSB0"},
        subentries_data=[
            ConfigSubentryData(
                data={
                    CONF_ID: "DE:AD:BE:EF",
                    CONF_DEVICE_TYPE_ID: DEVICE_TYPE_ROCKER_SWITCH,
                },
                subentry_type=SUBENTRY_TYPE_DEVICE,
                title="Existing",
                unique_id="DE:AD:BE:EF",
            )
        ],
    )
    result = await _start_add_device_flow(hass, config_entry)

    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], user_input={CONF_ID: device_id}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {CONF_ID: "already_configured_device"}
    assert len(config_entry.subentries) == 1

    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], user_input={CONF_ID: "DE:AD:BE:01"}
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert sorted(hass.states.async_entity_ids(BINARY_SENSOR_DOMAIN)) == [
        "binary_sensor.existing",
        "binary_sensor.rocker_switch_de_ad_be_01",
    ]


@pytest.mark.parametrize(
    ("device_type_id", "title", "entity_id"),
    [
        pytest.param(
            "ELTAKO/FWS81",
            "Eltako FWS81 DE:AD:BE:EF",
            "binary_sensor.eltako_fws81_de_ad_be_ef_moisture",
            id="fws81",
        ),
        pytest.param(
            "ELTAKO/FSM60B",
            "Eltako FSM60B DE:AD:BE:EF",
            "binary_sensor.eltako_fsm60b_de_ad_be_ef_moisture",
            id="fsm60b",
        ),
        pytest.param(
            "ELTAKO/FSM60B/A5-30-01",
            "Eltako FSM60B DE:AD:BE:EF",
            "binary_sensor.eltako_fsm60b_de_ad_be_ef_moisture",
            id="fsm60b_jumper_position_4",
        ),
    ],
)
async def test_add_water_sensor(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_gateway: Mock,
    device_type_id: str,
    title: str,
    entity_id: str,
) -> None:
    """Test that a water sensor added in the UI gets its binary sensor."""
    result = await _start_add_device_flow(hass, mock_config_entry, "water_sensor")

    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        user_input={CONF_DEVICE_TYPE_ID: device_type_id, CONF_ID: "de:ad:be:ef"},
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    (subentry,) = mock_config_entry.subentries.values()
    assert subentry.subentry_type == SUBENTRY_TYPE_DEVICE
    assert subentry.title == title
    assert subentry.unique_id == "DE:AD:BE:EF"
    assert subentry.data == {
        CONF_ID: "DE:AD:BE:EF",
        CONF_DEVICE_TYPE_ID: device_type_id,
    }

    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == STATE_UNKNOWN
    assert state.attributes[ATTR_DEVICE_CLASS] == "moisture"

    # the library decodes the device, and the gateway keeps running
    mock_gateway.add_device.assert_called_once_with(
        EURID("DE:AD:BE:EF"), DEVICE_TYPES[device_type_id], signal_entities=[]
    )
    assert mock_gateway.start.call_count == 1
    mock_gateway.stop.assert_not_called()


@pytest.mark.parametrize(
    ("kind", "device_type_id"),
    [
        pytest.param("water_sensor", "ELTAKO/FWS81", id="water_sensor"),
        pytest.param("sensor", "EEP/A5-02-05", id="sensor"),
        pytest.param("switch", "NODON/SIN-2-1-01", id="switch"),
    ],
)
@pytest.mark.parametrize(
    "device_id",
    [
        pytest.param("nonsense", id="no_address"),
        pytest.param("DE:AD:BE", id="three_bytes"),
        pytest.param("FF:FF:FF:FF", id="broadcast_address"),
    ],
)
@pytest.mark.usefixtures("mock_gateway")
async def test_add_library_device_with_invalid_id(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    kind: str,
    device_type_id: str,
    device_id: str,
) -> None:
    """Test that an ID no EnOcean device can have is refused and can be corrected."""
    result = await _start_add_device_flow(hass, mock_config_entry, kind)

    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        user_input={CONF_DEVICE_TYPE_ID: device_type_id, CONF_ID: device_id},
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == kind
    assert result["errors"] == {CONF_ID: "invalid_device_id"}
    assert not mock_config_entry.subentries

    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        user_input={CONF_DEVICE_TYPE_ID: device_type_id, CONF_ID: "DE:AD:BE:EF"},
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert len(mock_config_entry.subentries) == 1


@pytest.mark.usefixtures("mock_gateway")
async def test_add_water_sensor_with_id_without_colons(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> None:
    """Test that the ID of a water sensor can be typed without colons."""
    result = await _start_add_device_flow(hass, mock_config_entry, "water_sensor")

    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        user_input={CONF_DEVICE_TYPE_ID: "ELTAKO/FWS81", CONF_ID: "DEADBEEF"},
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    (subentry,) = mock_config_entry.subentries.values()
    assert subentry.unique_id == "DE:AD:BE:EF"
    assert subentry.data[CONF_ID] == "DE:AD:BE:EF"


@pytest.mark.usefixtures("mock_gateway")
async def test_add_water_sensor_that_is_already_configured(hass: HomeAssistant) -> None:
    """Test that a water sensor cannot take the ID of another device."""
    config_entry = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_DEVICE: "/dev/ttyUSB0"},
        subentries_data=[
            ConfigSubentryData(
                data={
                    CONF_ID: "DE:AD:BE:EF",
                    CONF_DEVICE_TYPE_ID: DEVICE_TYPE_ROCKER_SWITCH,
                },
                subentry_type=SUBENTRY_TYPE_DEVICE,
                title="Existing",
                unique_id="DE:AD:BE:EF",
            )
        ],
    )
    result = await _start_add_device_flow(hass, config_entry, "water_sensor")

    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        user_input={CONF_DEVICE_TYPE_ID: "ELTAKO/FWS81", CONF_ID: "de:ad:be:ef"},
    )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {CONF_ID: "already_configured_device"}
    assert len(config_entry.subentries) == 1

    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        user_input={CONF_DEVICE_TYPE_ID: "ELTAKO/FWS81", CONF_ID: "DE:AD:BE:01"},
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert len(config_entry.subentries) == 2


async def test_add_water_sensor_that_sends_from_a_base_address(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, mock_gateway: Mock
) -> None:
    """Test that a device can have an address from the ID range of a gateway."""
    result = await _start_add_device_flow(hass, mock_config_entry, "water_sensor")

    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        user_input={CONF_DEVICE_TYPE_ID: "ELTAKO/FWS81", CONF_ID: "FF:D6:30:01"},
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    mock_gateway.add_device.assert_called_once_with(
        BaseAddress("FF:D6:30:01"), DEVICE_TYPES["ELTAKO/FWS81"], signal_entities=[]
    )
    assert hass.states.get("binary_sensor.eltako_fws81_ff_d6_30_01_moisture")


@pytest.mark.parametrize(
    ("device_type_id", "title", "entity_ids"),
    [
        pytest.param(
            "EEP/A5-02-05",
            "A5-02-05 DE:AD:BE:EF",
            ["sensor.a5_02_05_de_ad_be_ef_temperature"],
            id="temperature",
        ),
        pytest.param(
            "EEP/A5-04-01",
            "A5-04-01 DE:AD:BE:EF",
            [
                "sensor.a5_04_01_de_ad_be_ef_humidity",
                "sensor.a5_04_01_de_ad_be_ef_temperature",
            ],
            id="temperature_and_humidity",
        ),
        pytest.param(
            "EEP/A5-12-01",
            "A5-12-01 DE:AD:BE:EF",
            [
                "sensor.a5_12_01_de_ad_be_ef_energy",
                "sensor.a5_12_01_de_ad_be_ef_power",
            ],
            id="electricity_meter",
        ),
        pytest.param(
            "EEP/F6-10-00",
            "F6-10-00 DE:AD:BE:EF",
            ["sensor.f6_10_00_de_ad_be_ef_window_state"],
            id="window_handle",
        ),
        pytest.param(
            "NODON/STP-2-1-05",
            "NodOn STP-2-1-05 DE:AD:BE:EF",
            ["sensor.nodon_stp_2_1_05_de_ad_be_ef_temperature"],
            id="product_of_a_manufacturer",
        ),
        pytest.param(
            "EEP/A5-10-06",
            "A5-10-06 DE:AD:BE:EF",
            ["sensor.a5_10_06_de_ad_be_ef_temperature"],
            id="room_panel",
        ),
        pytest.param(
            "EEP/A5-10-12",
            "A5-10-12 DE:AD:BE:EF",
            [
                "sensor.a5_10_12_de_ad_be_ef_humidity",
                "sensor.a5_10_12_de_ad_be_ef_temperature",
            ],
            id="room_panel_with_humidity",
        ),
    ],
)
async def test_add_sensor(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_gateway: Mock,
    device_type_id: str,
    title: str,
    entity_ids: list[str],
) -> None:
    """Test that a device added as a sensor gets a sensor for each of its values.

    A room panel gets its temperature and humidity; its other values have no entity.
    """
    result = await _start_add_device_flow(hass, mock_config_entry, "sensor")

    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        user_input={CONF_DEVICE_TYPE_ID: device_type_id, CONF_ID: "de:ad:be:ef"},
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    (subentry,) = mock_config_entry.subentries.values()
    assert subentry.subentry_type == SUBENTRY_TYPE_DEVICE
    assert subentry.title == title
    assert subentry.unique_id == "DE:AD:BE:EF"
    assert subentry.data == {
        CONF_ID: "DE:AD:BE:EF",
        CONF_DEVICE_TYPE_ID: device_type_id,
    }

    assert sorted(hass.states.async_entity_ids(SENSOR_DOMAIN)) == entity_ids
    assert not hass.states.async_entity_ids(BINARY_SENSOR_DOMAIN)

    # the library decodes the device, and the gateway keeps running
    mock_gateway.add_device.assert_called_once_with(
        EURID("DE:AD:BE:EF"), DEVICE_TYPES[device_type_id], signal_entities=[]
    )
    assert mock_gateway.start.call_count == 1
    mock_gateway.stop.assert_not_called()


@pytest.mark.parametrize(
    ("device_type_id", "title", "entity_ids"),
    [
        pytest.param(
            "ELTAKO/FBHT55ESB",
            "Eltako FBHT55ESB DE:AD:BE:EF",
            [
                "binary_sensor.eltako_fbht55esb_de_ad_be_ef_motion",
                "sensor.eltako_fbht55esb_de_ad_be_ef_illuminance",
                "sensor.eltako_fbht55esb_de_ad_be_ef_supply_voltage",
                "sensor.eltako_fbht55esb_de_ad_be_ef_temperature",
            ],
            id="motion_sensor",
        ),
        pytest.param(
            "ELTAKO/FFKB",
            "Eltako FFKB DE:AD:BE:EF",
            [
                "binary_sensor.eltako_ffkb_de_ad_be_ef_opening",
                "sensor.eltako_ffkb_de_ad_be_ef_battery_voltage",
                "sensor.eltako_ffkb_de_ad_be_ef_energy_storage_voltage",
            ],
            id="window_contact",
        ),
        pytest.param(
            "ELTAKO/FMS55ESB",
            "Eltako FMS55ESB DE:AD:BE:EF",
            [
                "binary_sensor.eltako_fms55esb_de_ad_be_ef_moving",
                "binary_sensor.eltako_fms55esb_de_ad_be_ef_opening",
                "sensor.eltako_fms55esb_de_ad_be_ef_humidity",
                "sensor.eltako_fms55esb_de_ad_be_ef_illuminance",
                "sensor.eltako_fms55esb_de_ad_be_ef_temperature",
            ],
            id="multi_sensor",
        ),
        pytest.param(
            "ELTAKO/FMS55ESB/D2-14-40",
            "Eltako FMS55ESB DE:AD:BE:EF",
            [
                "binary_sensor.eltako_fms55esb_de_ad_be_ef_moving",
                "sensor.eltako_fms55esb_de_ad_be_ef_humidity",
                "sensor.eltako_fms55esb_de_ad_be_ef_illuminance",
                "sensor.eltako_fms55esb_de_ad_be_ef_temperature",
            ],
            id="multi_sensor_without_its_contact",
        ),
    ],
)
async def test_add_sensor_with_binary_sensors(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_gateway: Mock,
    device_type_id: str,
    title: str,
    entity_ids: list[str],
) -> None:
    """Test that a device added as a sensor gets a binary sensor for an on/off value."""
    result = await _start_add_device_flow(hass, mock_config_entry, "sensor")

    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        user_input={CONF_DEVICE_TYPE_ID: device_type_id, CONF_ID: "de:ad:be:ef"},
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    (subentry,) = mock_config_entry.subentries.values()
    assert subentry.title == title
    assert subentry.data == {
        CONF_ID: "DE:AD:BE:EF",
        CONF_DEVICE_TYPE_ID: device_type_id,
    }
    assert sorted(hass.states.async_entity_ids()) == entity_ids
    mock_gateway.add_device.assert_called_once_with(
        EURID("DE:AD:BE:EF"), DEVICE_TYPES[device_type_id], signal_entities=[]
    )


@pytest.mark.parametrize(
    "device_type_id",
    [
        pytest.param("EEP/D2-01-07", id="actuator_that_also_measures"),
        pytest.param("EEP/A5-08-01", id="device_with_values_without_a_sensor"),
        pytest.param(DEVICE_TYPE_ROCKER_SWITCH, id="rocker_switch"),
        pytest.param("ELTAKO/FWS81", id="water_sensor"),
        pytest.param("ELTAKO/FSM60B/F6-02-01", id="water_sensor_not_offered"),
        pytest.param("ELTAKO/F2T55E", id="rocker_switch_of_the_catalog"),
        pytest.param("ELTAKO/FSSG", id="device_with_a_state_without_an_entity"),
        pytest.param("ELTAKO/F4USM61B/A5-07-01", id="motion_that_never_ends"),
        pytest.param("EEP/A5-10-15", id="room_panel_yaml_never_supported"),
        pytest.param(
            "EEP/A5-30-03", id="device_with_inputs_the_library_has_no_entity_for"
        ),
        # offered through its products FTKE, FFTE and FFG7B in window handle mode
        pytest.param("ELTAKO/F6-10-00", id="manufacturer_variant_with_products"),
    ],
)
@pytest.mark.usefixtures("mock_gateway")
async def test_sensor_form_offers_sensors_only(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, device_type_id: str
) -> None:
    """Test that only a device of which every value has a sensor can be chosen."""
    assert device_type_id in DEVICE_TYPES
    result = await _start_add_device_flow(hass, mock_config_entry, "sensor")

    with pytest.raises(InvalidData):
        await hass.config_entries.subentries.async_configure(
            result["flow_id"],
            user_input={CONF_DEVICE_TYPE_ID: device_type_id, CONF_ID: "DE:AD:BE:EF"},
        )

    assert not mock_config_entry.subentries


@pytest.mark.usefixtures("mock_gateway")
async def test_add_sensor_with_the_id_of_an_imported_device(
    hass: HomeAssistant,
) -> None:
    """Test that a device imported from YAML keeps its ID to itself.

    To become a device of the library's catalog, it has to be removed first.
    """
    config_entry = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_DEVICE: "/dev/ttyUSB0"},
        subentries_data=[
            ConfigSubentryData(
                data={
                    CONF_ID: "DE:AD:BE:EF",
                    SENSOR_DOMAIN: {"humidity": {"name": "Living Room"}},
                },
                subentry_type=SUBENTRY_TYPE_DEVICE,
                title="Living Room",
                unique_id="DE:AD:BE:EF",
            )
        ],
    )
    result = await _start_add_device_flow(hass, config_entry, "sensor")

    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        user_input={CONF_DEVICE_TYPE_ID: "EEP/A5-04-01", CONF_ID: "DE:AD:BE:EF"},
    )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {CONF_ID: "already_configured_device"}

    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        user_input={CONF_DEVICE_TYPE_ID: "EEP/A5-04-01", CONF_ID: "DE:AD:BE:01"},
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert len(config_entry.subentries) == 2


@pytest.mark.usefixtures("mock_gateway")
async def test_offered_devices_have_entities_with_different_names(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> None:
    """Test that no device of the sensor form gets two entities with the same name.

    An entity is named after its device class or translation key, unless the
    library's ID of the entity names it.
    """
    result = await _start_add_device_flow(hass, mock_config_entry, "sensor")
    selector = result["data_schema"].schema[CONF_DEVICE_TYPE_ID]

    for option in selector.config["options"]:
        device_type = DEVICE_TYPES[option["value"]]
        names = []
        for entity in EEP_SPECIFICATIONS[device_type.eep].entities:
            for observable in entity.observables:
                description = OBSERVED_SENSORS.get(
                    observable
                ) or OBSERVED_BINARY_SENSORS.get(observable)
                if description is None:
                    continue
                names.append(
                    entity.id
                    if entity.id in NAMED_ENTITY_KEYS
                    else description.translation_key or description.device_class
                )
        assert len(names) == len(set(names)), device_type.id


@pytest.mark.usefixtures("mock_gateway")
async def test_sensor_form_device_types(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    snapshot: SnapshotAssertion,
) -> None:
    """Test which device types of the library's catalog can be added as a sensor.

    The list is calculated from the catalog, so a new version of the library can
    change it.
    """
    result = await _start_add_device_flow(hass, mock_config_entry, "sensor")

    selector = result["data_schema"].schema[CONF_DEVICE_TYPE_ID]
    assert selector.config["options"] == snapshot
    # the products come first, then the profiles, each in the order of their labels
    labels = [option["label"] for option in selector.config["options"]]
    products = [label for label in labels if not label.startswith("EEP ")]
    profiles = [label for label in labels if label.startswith("EEP ")]
    assert labels == products + profiles
    assert products == sorted(products, key=str.casefold)
    assert profiles == sorted(profiles, key=str.casefold)
    assert selector.config["sort"] is False


RELAY = "ELTAKO/FSR61NP"


async def _choose_switch(
    hass: HomeAssistant,
    flow_id: str,
    device_type_id: str = RELAY,
    device_id: str = "de:ad:be:ef",
) -> SubentryFlowResult:
    """Fill in the form that asks for the type and the ID of a switch."""
    return await hass.config_entries.subentries.async_configure(
        flow_id, user_input={CONF_DEVICE_TYPE_ID: device_type_id, CONF_ID: device_id}
    )


async def _teach_in(hass: HomeAssistant, flow_id: str) -> SubentryFlowResult:
    """Confirm that the actuator is in its learn mode."""
    result = await hass.config_entries.subentries.async_configure(
        flow_id, user_input={}
    )
    await hass.async_block_till_done()
    return result


async def _add_relay(
    hass: HomeAssistant, config_entry: MockConfigEntry, device_id: str
) -> SubentryFlowResult:
    """Add a relay to a gateway that is set up, and teach it in."""
    result = await _open_add_device_form(hass, config_entry, "switch")
    result = await _choose_switch(hass, result["flow_id"], device_id=device_id)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "teach_in"
    return await _teach_in(hass, result["flow_id"])


def _sender_slot(config_entry: MockConfigEntry, address: str) -> str:
    """Return the sender slot stored for the device with an address."""
    (subentry,) = (
        subentry
        for subentry in config_entry.subentries.values()
        if subentry.unique_id == address
    )
    return subentry.data[CONF_SENDER_SLOT]


async def test_add_relay(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, mock_gateway: Mock
) -> None:
    """Test that a relay is taught a sender of its own before it is stored."""
    result = await _start_add_device_flow(hass, mock_config_entry, "switch")

    result = await _choose_switch(hass, result["flow_id"])

    # nothing is sent or stored until the user says the relay is in its learn mode
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "teach_in"
    assert not result["errors"]
    assert not mock_config_entry.subentries
    mock_gateway.add_device.assert_not_called()
    mock_gateway.send_command.assert_not_called()

    result = await _teach_in(hass, result["flow_id"])

    assert result["type"] is FlowResultType.CREATE_ENTRY
    (subentry,) = mock_config_entry.subentries.values()
    assert subentry.subentry_type == SUBENTRY_TYPE_DEVICE
    assert subentry.title == "Eltako FSR61NP DE:AD:BE:EF"
    assert subentry.unique_id == "DE:AD:BE:EF"
    assert subentry.data == {
        CONF_ID: "DE:AD:BE:EF",
        CONF_DEVICE_TYPE_ID: RELAY,
        CONF_SENDER_SLOT: "126",
    }
    assert mock_config_entry.data[CONF_LOWEST_SENDER_SLOT] == 126

    # the learn telegram came from the highest address that is given out
    mock_gateway.add_device.assert_called_once_with(
        EURID("DE:AD:BE:EF"),
        DEVICE_TYPES[RELAY],
        sender=BaseAddress("FF:80:00:7E"),
    )
    mock_gateway.send_command.assert_awaited_once_with(
        EURID("DE:AD:BE:EF"), LearnTelegram()
    )
    mock_gateway.remove_device.assert_not_called()

    state = hass.states.get("switch.eltako_fsr61np_de_ad_be_ef")
    assert state is not None
    assert state.state == STATE_UNKNOWN
    assert mock_gateway.start.call_count == 1
    mock_gateway.stop.assert_not_called()


async def test_relays_get_a_sender_each(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, mock_gateway: Mock
) -> None:
    """Test that two relays do not learn the same sender.

    A relay reacts to every telegram of a sender it has learned, so with a
    shared sender each would follow the commands for the other.
    """
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)

    for device_id in ("DE:AD:BE:01", "DE:AD:BE:02"):
        result = await _add_relay(hass, mock_config_entry, device_id)
        assert result["type"] is FlowResultType.CREATE_ENTRY
        assert result["unique_id"] == device_id

    assert _sender_slot(mock_config_entry, "DE:AD:BE:01") == "126"
    assert _sender_slot(mock_config_entry, "DE:AD:BE:02") == "125"
    assert mock_gateway.add_device.call_args.kwargs == {
        "sender": BaseAddress("FF:80:00:7D")
    }
    assert mock_config_entry.data[CONF_LOWEST_SENDER_SLOT] == 125


@pytest.mark.usefixtures("mock_gateway")
async def test_sender_of_a_removed_relay_is_not_given_to_the_next(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> None:
    """Test that a new relay does not learn the sender of a removed one.

    The removed relay may still be installed, and would be switched with the new one.
    """
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await _add_relay(hass, mock_config_entry, "DE:AD:BE:01")

    (subentry_id,) = mock_config_entry.subentries
    hass.config_entries.async_remove_subentry(mock_config_entry, subentry_id)
    await hass.async_block_till_done()
    result = await _add_relay(hass, mock_config_entry, "DE:AD:BE:02")

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["unique_id"] == "DE:AD:BE:02"
    assert _sender_slot(mock_config_entry, "DE:AD:BE:02") == "125"


def _entry_with_relay(sender_slot: str, **data: Any) -> MockConfigEntry:
    """Return a config entry with a stored relay that was taught in."""
    return MockConfigEntry(
        domain=DOMAIN,
        data={CONF_DEVICE: "/dev/ttyUSB0", **data},
        subentries_data=[
            ConfigSubentryData(
                data={
                    CONF_ID: "DE:AD:BE:01",
                    CONF_DEVICE_TYPE_ID: RELAY,
                    CONF_SENDER_SLOT: sender_slot,
                },
                subentry_type=SUBENTRY_TYPE_DEVICE,
                title="Existing",
                unique_id="DE:AD:BE:01",
            )
        ],
    )


@pytest.mark.usefixtures("mock_gateway")
async def test_senders_are_given_out_again_when_all_were_used(
    hass: HomeAssistant,
) -> None:
    """Test that a relay gets the highest free sender once the last one was used."""
    config_entry = _entry_with_relay("1", **{CONF_LOWEST_SENDER_SLOT: 1})
    result = await _start_add_device_flow(hass, config_entry, "switch")
    result = await _choose_switch(hass, result["flow_id"])

    result = await _teach_in(hass, result["flow_id"])

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["unique_id"] == "DE:AD:BE:EF"
    assert _sender_slot(config_entry, "DE:AD:BE:EF") == "126"
    assert config_entry.data[CONF_LOWEST_SENDER_SLOT] == 1


async def test_add_relay_without_a_free_sender(
    hass: HomeAssistant, mock_gateway: Mock
) -> None:
    """Test that no relay is taught in from a sender another relay has learned."""
    # leave the address of the dongle, its base ID and one address after it
    for sender in list(mock_gateway.sender_slots)[3:]:
        del mock_gateway.sender_slots[sender]
    config_entry = _entry_with_relay("1")
    result = await _start_add_device_flow(hass, config_entry, "switch")
    result = await _choose_switch(hass, result["flow_id"])

    result = await _teach_in(hass, result["flow_id"])

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "teach_in"
    assert result["errors"] == {"base": "no_free_sender_slot"}
    assert len(config_entry.subentries) == 1
    assert mock_gateway.device_spec(EURID("DE:AD:BE:EF")) is None
    mock_gateway.send_command.assert_not_called()

    # removing the other relay frees its sender
    (subentry_id,) = config_entry.subentries
    hass.config_entries.async_remove_subentry(config_entry, subentry_id)
    await hass.async_block_till_done()
    result = await _teach_in(hass, result["flow_id"])

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert _sender_slot(config_entry, "DE:AD:BE:EF") == "1"


async def test_add_relay_while_the_dongle_is_not_connected(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, mock_gateway: Mock
) -> None:
    """Test that the teach-in waits until the dongle is connected again."""
    result = await _start_add_device_flow(hass, mock_config_entry, "switch")
    result = await _choose_switch(hass, result["flow_id"])
    mock_gateway.is_connected = False

    result = await _teach_in(hass, result["flow_id"])

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "teach_in"
    assert result["errors"] == {"base": "not_connected"}
    assert not mock_config_entry.subentries
    mock_gateway.add_device.assert_not_called()
    mock_gateway.send_command.assert_not_called()

    mock_gateway.is_connected = True
    result = await _teach_in(hass, result["flow_id"])

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert _sender_slot(mock_config_entry, "DE:AD:BE:EF") == "126"


@pytest.mark.parametrize(
    "failure",
    [
        pytest.param({"side_effect": ConnectionError("no dongle")}, id="not_connected"),
        pytest.param({"side_effect": ValueError("no sender")}, id="cannot_be_sent"),
        pytest.param({"return_value": SendResult(None, 500.0)}, id="no_answer"),
        pytest.param(
            {
                "return_value": SendResult(
                    ResponseTelegram(return_code=ResponseCode.ERROR), 1.0
                )
            },
            id="refused_by_the_dongle",
        ),
    ],
)
async def test_add_relay_when_the_learn_telegram_is_not_sent(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_gateway: Mock,
    failure: dict[str, Any],
) -> None:
    """Test that a failed teach-in leaves nothing behind and can be repeated."""
    result = await _start_add_device_flow(hass, mock_config_entry, "switch")
    result = await _choose_switch(hass, result["flow_id"])
    mock_gateway.send_command.configure_mock(**failure)

    result = await _teach_in(hass, result["flow_id"])

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "teach_in"
    assert result["errors"] == {"base": "teach_in_failed"}
    assert not mock_config_entry.subentries
    assert CONF_LOWEST_SENDER_SLOT not in mock_config_entry.data
    # the gateway does not keep a device that is not stored
    assert mock_gateway.device_spec(EURID("DE:AD:BE:EF")) is None

    mock_gateway.send_command.configure_mock(
        side_effect=None, return_value=SendResult(ResponseTelegram(), 1.0)
    )
    result = await _teach_in(hass, result["flow_id"])

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert _sender_slot(mock_config_entry, "DE:AD:BE:EF") == "126"


@pytest.mark.usefixtures("mock_gateway")
@pytest.mark.parametrize(
    "light_id",
    [
        pytest.param({"id": [0xFF, 0xAA, 0x00, 0x01]}, id="imported_light"),
        pytest.param({}, id="light_without_id_that_stays_in_yaml"),
    ],
)
async def test_sender_of_a_yaml_light_is_not_given_to_a_relay(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, light_id: dict[str, Any]
) -> None:
    """Test that a relay does not learn the sender a dimmer has learned.

    A light configured in YAML sends from an address the user chose.
    """
    mock_config_entry.add_to_hass(hass)
    assert await async_setup_component(
        hass,
        LIGHT_DOMAIN,
        {
            LIGHT_DOMAIN: [
                {
                    "platform": DOMAIN,
                    "sender_id": [0xFF, 0x80, 0x00, 0x7E],
                    "name": "Dimmer",
                    **light_id,
                }
            ]
        },
    )
    await hass.async_block_till_done()

    result = await _add_relay(hass, mock_config_entry, "DE:AD:BE:EF")

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["unique_id"] == "DE:AD:BE:EF"
    assert _sender_slot(mock_config_entry, "DE:AD:BE:EF") == "125"


@pytest.mark.usefixtures("mock_gateway")
async def test_sender_of_a_stored_yaml_light_is_not_given_to_a_relay(
    hass: HomeAssistant,
) -> None:
    """Test that the sender of a light imported earlier stays with its dimmer."""
    config_entry = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_DEVICE: "/dev/ttyUSB0"},
        subentries_data=[
            ConfigSubentryData(
                data={
                    CONF_ID: "FF:AA:00:01",
                    LIGHT_DOMAIN: {
                        "light": {
                            "name": "Dimmer",
                            "sender_id": [0xFF, 0x80, 0x00, 0x7E],
                        }
                    },
                },
                subentry_type=SUBENTRY_TYPE_DEVICE,
                title="Dimmer",
                unique_id="FF:AA:00:01",
            )
        ],
    )
    result = await _start_add_device_flow(hass, config_entry, "switch")
    result = await _choose_switch(hass, result["flow_id"])

    result = await _teach_in(hass, result["flow_id"])

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["unique_id"] == "DE:AD:BE:EF"
    assert _sender_slot(config_entry, "DE:AD:BE:EF") == "125"


async def test_last_sender_of_the_dongle_is_not_given_out(
    hass: HomeAssistant, mock_gateway: Mock
) -> None:
    """Test that no relay learns the last address of the base ID range.

    A dongle with the highest base ID does not have that address, so a relay
    that learned it could not be switched after the dongle was replaced.
    """
    config_entry = _entry_with_relay("1", **{CONF_LOWEST_SENDER_SLOT: 1})
    result = await _start_add_device_flow(hass, config_entry, "switch")
    result = await _choose_switch(hass, result["flow_id"])
    for offset in range(2, 127):
        mock_gateway.sender_slots[BaseAddress(0xFF800000 + offset)].append(
            EURID("DE:AD:00:01")
        )

    result = await _teach_in(hass, result["flow_id"])

    assert not mock_gateway.sender_slots[BaseAddress("FF:80:00:7F")]
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "no_free_sender_slot"}

    mock_gateway.sender_slots[BaseAddress("FF:80:00:02")].clear()
    result = await _teach_in(hass, result["flow_id"])

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert _sender_slot(config_entry, "DE:AD:BE:EF") == "2"


async def test_relays_taught_in_at_the_same_time_get_a_sender_each(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, mock_gateway: Mock
) -> None:
    """Test that a sender is taken as soon as a relay is taught in from it."""

    async def send_slowly(*args: Any) -> SendResult:
        await asyncio.sleep(0)
        return SendResult(ResponseTelegram(), 1.0)

    mock_gateway.send_command.side_effect = send_slowly
    first = await _start_add_device_flow(hass, mock_config_entry, "switch")
    first = await _choose_switch(hass, first["flow_id"], device_id="DE:AD:BE:01")
    second = await _open_add_device_form(hass, mock_config_entry, "switch")
    second = await _choose_switch(hass, second["flow_id"], device_id="DE:AD:BE:02")

    results = await asyncio.gather(
        _teach_in(hass, first["flow_id"]), _teach_in(hass, second["flow_id"])
    )

    assert [result["type"] for result in results] == [FlowResultType.CREATE_ENTRY] * 2
    assert _sender_slot(mock_config_entry, "DE:AD:BE:01") == "126"
    assert _sender_slot(mock_config_entry, "DE:AD:BE:02") == "125"


async def test_add_relay_that_is_being_taught_in_already(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, mock_gateway: Mock
) -> None:
    """Test that a relay which another dialog teaches in is left to that dialog."""
    result = await _start_add_device_flow(hass, mock_config_entry, "switch")
    result = await _choose_switch(hass, result["flow_id"])
    mock_gateway.add_device(
        EURID("DE:AD:BE:EF"), DEVICE_TYPES[RELAY], BaseAddress("FF:80:00:01")
    )

    result = await _teach_in(hass, result["flow_id"])

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured_device"
    assert not mock_config_entry.subentries
    mock_gateway.send_command.assert_not_called()
    mock_gateway.remove_device.assert_not_called()


async def test_add_relay_after_the_gateway_was_unloaded(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, mock_gateway: Mock
) -> None:
    """Test that nothing is taught in while the gateway is not set up."""
    result = await _start_add_device_flow(hass, mock_config_entry, "switch")
    result = await _choose_switch(hass, result["flow_id"])
    await hass.config_entries.async_unload(mock_config_entry.entry_id)
    mock_gateway.add_device.reset_mock()

    result = await _teach_in(hass, result["flow_id"])

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "teach_in"
    assert result["errors"] == {"base": "not_connected"}
    assert not mock_config_entry.subentries
    mock_gateway.add_device.assert_not_called()
    mock_gateway.send_command.assert_not_called()

    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    result = await _teach_in(hass, result["flow_id"])

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert _sender_slot(mock_config_entry, "DE:AD:BE:EF") == "126"


@pytest.mark.usefixtures("mock_gateway")
async def test_add_switch_with_the_id_of_another_device(hass: HomeAssistant) -> None:
    """Test that a switch cannot take the ID of another device."""
    config_entry = _entry_with_relay("1")
    result = await _start_add_device_flow(hass, config_entry, "switch")

    result = await _choose_switch(hass, result["flow_id"], device_id="DE:AD:BE:01")

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "switch"
    assert result["errors"] == {CONF_ID: "already_configured_device"}
    assert len(config_entry.subentries) == 1

    result = await _choose_switch(hass, result["flow_id"], device_id="DE:AD:BE:02")

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "teach_in"

    result = await _teach_in(hass, result["flow_id"])

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert len(config_entry.subentries) == 2


async def test_add_relay_with_an_id_that_was_taken_meanwhile(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, mock_gateway: Mock
) -> None:
    """Test that the teach-in is not sent for an ID another device got meanwhile."""
    result = await _start_add_device_flow(hass, mock_config_entry, "switch")
    result = await _choose_switch(hass, result["flow_id"])
    hass.config_entries.async_add_subentry(
        mock_config_entry,
        ConfigSubentry(
            data=MappingProxyType(
                {CONF_ID: "DE:AD:BE:EF", CONF_DEVICE_TYPE_ID: "ELTAKO/FWS81"}
            ),
            subentry_type=SUBENTRY_TYPE_DEVICE,
            title="Water sensor",
            unique_id="DE:AD:BE:EF",
        ),
    )
    await hass.async_block_till_done()

    result = await _teach_in(hass, result["flow_id"])

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured_device"
    assert len(mock_config_entry.subentries) == 1
    mock_gateway.send_command.assert_not_called()


async def test_add_switch_that_is_addressed(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, mock_gateway: Mock
) -> None:
    """Test that an actuator which is addressed by its ID is stored without teach-in.

    It is sent to from the address of the dongle, as the YAML switches are.
    """
    result = await _start_add_device_flow(hass, mock_config_entry, "switch")

    result = await _choose_switch(hass, result["flow_id"], "NODON/SIN-2-2-01")
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    (subentry,) = mock_config_entry.subentries.values()
    assert subentry.title == "NodOn SIN-2-2-01 DE:AD:BE:EF"
    assert subentry.unique_id == "DE:AD:BE:EF"
    assert subentry.data == {
        CONF_ID: "DE:AD:BE:EF",
        CONF_DEVICE_TYPE_ID: "NODON/SIN-2-2-01",
        CONF_SENDER_SLOT: "eurid",
    }
    assert CONF_LOWEST_SENDER_SLOT not in mock_config_entry.data
    mock_gateway.add_device.assert_called_once_with(
        EURID("DE:AD:BE:EF"),
        DEVICE_TYPES["NODON/SIN-2-2-01"],
        sender=GATEWAY_EURID,
        signal_entities=[],
    )
    mock_gateway.send_command.assert_not_called()
    assert sorted(hass.states.async_entity_ids(SWITCH_DOMAIN)) == [
        "switch.nodon_sin_2_2_01_de_ad_be_ef_channel_1",
        "switch.nodon_sin_2_2_01_de_ad_be_ef_channel_2",
    ]


@pytest.mark.usefixtures("mock_gateway")
async def test_switch_form_of_an_esp2_dongle(hass: HomeAssistant) -> None:
    """Test that an ESP2 dongle only offers what it can send to.

    It can neither address a telegram to a device nor send a telegram of
    variable length, which the actuators of the profile D2-01 need.
    """
    config_entry = MockConfigEntry(
        domain=DOMAIN, data={CONF_DEVICE: "/dev/ttyUSB0", CONF_PROTOCOL: "esp2"}
    )
    result = await _start_add_device_flow(hass, config_entry, "switch")

    selector = result["data_schema"].schema[CONF_DEVICE_TYPE_ID]
    offered = [option["value"] for option in selector.config["options"]]
    assert RELAY in offered
    assert not [
        device_type_id
        for device_type_id in offered
        if EEP_SPECIFICATIONS[DEVICE_TYPES[device_type_id].eep].uses_addressed_sending
    ]

    with pytest.raises(InvalidData):
        await _choose_switch(hass, result["flow_id"], "NODON/SIN-2-1-01")

    assert not config_entry.subentries


@pytest.mark.parametrize(
    "device_type_id",
    [
        pytest.param("EEP/A5-38-08", id="light_and_cover_in_one_profile"),
        pytest.param("ELTAKO/FUD61NPN", id="dimmer"),
        pytest.param("ELTAKO/FSB61NP", id="cover"),
        pytest.param("EEP/D2-05-00", id="addressed_cover"),
        pytest.param("EEP/D2-20-02", id="fan"),
        pytest.param("ELTAKO/FWS81", id="water_sensor"),
        pytest.param("EEP/A5-02-05", id="sensor"),
        pytest.param(DEVICE_TYPE_ROCKER_SWITCH, id="rocker_switch"),
        # offered through its products, such as the FSR61NP
        pytest.param("ELTAKO/A5-38-08/FSR", id="manufacturer_variant_with_products"),
    ],
)
@pytest.mark.usefixtures("mock_gateway")
async def test_switch_form_offers_switches_only(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, device_type_id: str
) -> None:
    """Test that a device which is no switching actuator cannot be chosen."""
    assert device_type_id in DEVICE_TYPES
    result = await _start_add_device_flow(hass, mock_config_entry, "switch")

    with pytest.raises(InvalidData):
        await _choose_switch(hass, result["flow_id"], device_type_id)

    assert not mock_config_entry.subentries


@pytest.mark.usefixtures("mock_gateway")
async def test_switch_form_device_types(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    snapshot: SnapshotAssertion,
) -> None:
    """Test which device types of the library's catalog can be added as a switch.

    The list is calculated from the catalog, so a new version of the library can
    change it.
    """
    result = await _start_add_device_flow(hass, mock_config_entry, "switch")

    selector = result["data_schema"].schema[CONF_DEVICE_TYPE_ID]
    assert selector.config["options"] == snapshot
    # the products come first, then the profiles, each in the order of their labels
    labels = [option["label"] for option in selector.config["options"]]
    products = [label for label in labels if not label.startswith("EEP ")]
    profiles = [label for label in labels if label.startswith("EEP ")]
    assert labels == products + profiles
    assert products == sorted(products, key=str.casefold)
    assert profiles == sorted(profiles, key=str.casefold)
    assert selector.config["sort"] is False


DIMMER = "ELTAKO/FUD61NPN"


async def _choose_light(
    hass: HomeAssistant,
    flow_id: str,
    device_type_id: str = DIMMER,
    device_id: str = "de:ad:be:ef",
) -> SubentryFlowResult:
    """Fill in the form that asks for the type and the ID of a light."""
    return await hass.config_entries.subentries.async_configure(
        flow_id, user_input={CONF_DEVICE_TYPE_ID: device_type_id, CONF_ID: device_id}
    )


async def test_add_dimmer(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, mock_gateway: Mock
) -> None:
    """Test that a dimmer is taught a sender of its own before it is stored."""
    result = await _start_add_device_flow(hass, mock_config_entry, "light")

    result = await _choose_light(hass, result["flow_id"])

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "teach_in"
    assert not result["errors"]
    assert not mock_config_entry.subentries
    mock_gateway.add_device.assert_not_called()
    mock_gateway.send_command.assert_not_called()

    result = await _teach_in(hass, result["flow_id"])

    assert result["type"] is FlowResultType.CREATE_ENTRY
    (subentry,) = mock_config_entry.subentries.values()
    assert subentry.subentry_type == SUBENTRY_TYPE_DEVICE
    assert subentry.title == "Eltako FUD61NPN DE:AD:BE:EF"
    assert subentry.unique_id == "DE:AD:BE:EF"
    assert subentry.data == {
        CONF_ID: "DE:AD:BE:EF",
        CONF_DEVICE_TYPE_ID: DIMMER,
        CONF_SENDER_SLOT: "126",
    }
    mock_gateway.add_device.assert_called_once_with(
        EURID("DE:AD:BE:EF"),
        DEVICE_TYPES[DIMMER],
        sender=BaseAddress("FF:80:00:7E"),
    )
    mock_gateway.send_command.assert_awaited_once_with(
        EURID("DE:AD:BE:EF"), LearnTelegram()
    )

    state = hass.states.get("light.eltako_fud61npn_de_ad_be_ef")
    assert state is not None
    assert state.state == STATE_UNKNOWN
    assert sorted(hass.states.async_entity_ids()) == [
        "button.eltako_fud61npn_de_ad_be_ef_teach_in",
        "light.eltako_fud61npn_de_ad_be_ef",
    ]
    assert mock_gateway.start.call_count == 1
    mock_gateway.stop.assert_not_called()


async def test_add_dimmer_with_an_esp2_dongle(
    hass: HomeAssistant, mock_gateway: Mock
) -> None:
    """Test that an ESP2 dongle offers the dimmers: they need no addressed telegram."""
    config_entry = MockConfigEntry(
        domain=DOMAIN, data={CONF_DEVICE: "/dev/ttyUSB0", CONF_PROTOCOL: "esp2"}
    )
    result = await _start_add_device_flow(hass, config_entry, "light")

    result = await _choose_light(hass, result["flow_id"])
    result = await _teach_in(hass, result["flow_id"])

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["unique_id"] == "DE:AD:BE:EF"
    mock_gateway.send_command.assert_awaited_once_with(
        EURID("DE:AD:BE:EF"), LearnTelegram()
    )


@pytest.mark.usefixtures("mock_gateway")
async def test_dimmer_and_relay_get_a_sender_each(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> None:
    """Test that a dimmer does not learn the sender a relay has learned."""
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await _add_relay(hass, mock_config_entry, "DE:AD:BE:01")

    result = await _open_add_device_form(hass, mock_config_entry, "light")
    result = await _choose_light(hass, result["flow_id"], device_id="DE:AD:BE:02")
    result = await _teach_in(hass, result["flow_id"])

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["unique_id"] == "DE:AD:BE:02"
    assert _sender_slot(mock_config_entry, "DE:AD:BE:01") == "126"
    assert _sender_slot(mock_config_entry, "DE:AD:BE:02") == "125"


@pytest.mark.parametrize(
    ("device_id", "error"),
    [
        pytest.param("nonsense", "invalid_device_id", id="no_address"),
        pytest.param("FF:FF:FF:FF", "invalid_device_id", id="broadcast_address"),
        pytest.param("DE:AD:BE:01", "already_configured_device", id="id_in_use"),
    ],
)
@pytest.mark.usefixtures("mock_gateway")
async def test_add_light_with_an_id_that_cannot_be_used(
    hass: HomeAssistant, device_id: str, error: str
) -> None:
    """Test that an ID a light cannot have is refused and can be corrected."""
    config_entry = _entry_with_relay("1")
    result = await _start_add_device_flow(hass, config_entry, "light")

    result = await _choose_light(hass, result["flow_id"], device_id=device_id)

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "light"
    assert result["errors"] == {CONF_ID: error}
    assert len(config_entry.subentries) == 1

    result = await _choose_light(hass, result["flow_id"], device_id="DE:AD:BE:02")
    assert result["step_id"] == "teach_in"
    result = await _teach_in(hass, result["flow_id"])

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert len(config_entry.subentries) == 2


@pytest.mark.parametrize(
    "device_type_id",
    [
        pytest.param("EEP/A5-38-08", id="light_and_cover_in_one_profile"),
        pytest.param(RELAY, id="relay"),
        pytest.param("NODON/SIN-2-1-01", id="addressed_switch"),
        pytest.param("EEP/D2-01-02", id="addressed_output_that_can_dim"),
        pytest.param("ELTAKO/FSB61NP", id="cover"),
        pytest.param("ELTAKO/FWS81", id="water_sensor"),
        pytest.param("EEP/A5-02-05", id="sensor"),
        pytest.param(DEVICE_TYPE_ROCKER_SWITCH, id="rocker_switch"),
        # offered through its products, such as the FUD61NPN
        pytest.param("ELTAKO/A5-38-08", id="manufacturer_variant_with_products"),
    ],
)
@pytest.mark.usefixtures("mock_gateway")
async def test_light_form_offers_dimmers_only(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, device_type_id: str
) -> None:
    """Test that a device which is no dimmer cannot be chosen."""
    assert device_type_id in DEVICE_TYPES
    result = await _start_add_device_flow(hass, mock_config_entry, "light")

    with pytest.raises(InvalidData):
        await _choose_light(hass, result["flow_id"], device_type_id)

    assert not mock_config_entry.subentries


@pytest.mark.usefixtures("mock_gateway")
async def test_light_form_device_types(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    snapshot: SnapshotAssertion,
) -> None:
    """Test which device types of the library's catalog can be added as a light.

    The list is calculated from the catalog, so a new version of the library can
    change it.
    """
    result = await _start_add_device_flow(hass, mock_config_entry, "light")

    selector = result["data_schema"].schema[CONF_DEVICE_TYPE_ID]
    assert selector.config["options"] == snapshot
    labels = [option["label"] for option in selector.config["options"]]
    assert labels == sorted(labels, key=str.casefold)
    assert selector.config["sort"] is False


async def _teach_in_later(hass: HomeAssistant, flow_id: str) -> SubentryFlowResult:
    """Choose to teach the actuator in later, with its button."""
    result = await hass.config_entries.subentries.async_configure(
        flow_id, user_input={CONF_TEACH_IN_LATER: True}
    )
    await hass.async_block_till_done()
    return result


async def test_add_relay_that_is_taught_in_later(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, mock_gateway: Mock
) -> None:
    """Test that a relay can be stored first and taught in with its button later.

    It gets its sender at once, so that nothing it is sent before it is taught in
    reaches another actuator.
    """
    result = await _start_add_device_flow(hass, mock_config_entry, "switch")
    result = await _choose_switch(hass, result["flow_id"])

    result = await _teach_in_later(hass, result["flow_id"])

    assert result["type"] is FlowResultType.CREATE_ENTRY
    (subentry,) = mock_config_entry.subentries.values()
    assert subentry.unique_id == "DE:AD:BE:EF"
    assert subentry.data == {
        CONF_ID: "DE:AD:BE:EF",
        CONF_DEVICE_TYPE_ID: RELAY,
        CONF_SENDER_SLOT: "126",
    }
    assert mock_config_entry.data[CONF_LOWEST_SENDER_SLOT] == 126
    mock_gateway.add_device.assert_called_once_with(
        EURID("DE:AD:BE:EF"),
        DEVICE_TYPES[RELAY],
        sender=BaseAddress("FF:80:00:7E"),
    )
    mock_gateway.send_command.assert_not_called()
    assert hass.states.async_entity_ids(SWITCH_DOMAIN) == [
        "switch.eltako_fsr61np_de_ad_be_ef"
    ]
    assert hass.states.async_entity_ids(BUTTON_DOMAIN) == [
        "button.eltako_fsr61np_de_ad_be_ef_teach_in"
    ]


async def test_actuators_taught_in_later_get_a_sender_each(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, mock_gateway: Mock
) -> None:
    """Test that a sender is kept for each actuator that is not taught in yet."""
    result = await _start_add_device_flow(hass, mock_config_entry, "switch")
    result = await _choose_switch(hass, result["flow_id"], device_id="DE:AD:BE:01")
    result = await _teach_in_later(hass, result["flow_id"])
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["unique_id"] == "DE:AD:BE:01"

    result = await _open_add_device_form(hass, mock_config_entry, "light")
    result = await _choose_light(hass, result["flow_id"], device_id="DE:AD:BE:02")
    result = await _teach_in_later(hass, result["flow_id"])

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["unique_id"] == "DE:AD:BE:02"
    assert _sender_slot(mock_config_entry, "DE:AD:BE:01") == "126"
    assert _sender_slot(mock_config_entry, "DE:AD:BE:02") == "125"
    mock_gateway.send_command.assert_not_called()


async def test_teach_in_later_while_the_dongle_is_not_connected(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, mock_gateway: Mock
) -> None:
    """Test that an actuator can be stored while the dongle is away: nothing is sent."""
    result = await _start_add_device_flow(hass, mock_config_entry, "switch")
    result = await _choose_switch(hass, result["flow_id"])
    mock_gateway.is_connected = False

    result = await _teach_in_later(hass, result["flow_id"])

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["unique_id"] == "DE:AD:BE:EF"
    assert _sender_slot(mock_config_entry, "DE:AD:BE:EF") == "126"
    mock_gateway.add_device.assert_called_once_with(
        EURID("DE:AD:BE:EF"),
        DEVICE_TYPES[RELAY],
        sender=BaseAddress("FF:80:00:7E"),
    )
    mock_gateway.send_command.assert_not_called()
    # it cannot be taught in either until the dongle is back
    button = hass.states.get("button.eltako_fsr61np_de_ad_be_ef_teach_in")
    assert button.state == STATE_UNAVAILABLE


async def test_actuator_added_for_later_is_taught_in_with_its_button(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, mock_gateway: Mock
) -> None:
    """Test that the button sends the learn telegram the add flow left out."""
    result = await _start_add_device_flow(hass, mock_config_entry, "light")
    result = await _choose_light(hass, result["flow_id"])
    result = await _teach_in_later(hass, result["flow_id"])
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["unique_id"] == "DE:AD:BE:EF"
    mock_gateway.send_command.assert_not_called()

    await hass.services.async_call(
        BUTTON_DOMAIN,
        ButtonService.PRESS,
        {TargetKey.ENTITY_ID: "button.eltako_fud61npn_de_ad_be_ef_teach_in"},
        blocking=True,
    )

    mock_gateway.send_command.assert_awaited_once_with(
        EURID("DE:AD:BE:EF"), LearnTelegram()
    )


async def test_teach_in_later_without_a_free_sender(
    hass: HomeAssistant, mock_gateway: Mock
) -> None:
    """Test that an actuator is not stored without a sender of its own."""
    # leave the address of the dongle, its base ID and one address after it
    for sender in list(mock_gateway.sender_slots)[3:]:
        del mock_gateway.sender_slots[sender]
    config_entry = _entry_with_relay("1")
    result = await _start_add_device_flow(hass, config_entry, "switch")
    result = await _choose_switch(hass, result["flow_id"])

    result = await _teach_in_later(hass, result["flow_id"])

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "teach_in"
    assert result["errors"] == {"base": "no_free_sender_slot"}
    assert len(config_entry.subentries) == 1
    assert mock_gateway.device_spec(EURID("DE:AD:BE:EF")) is None

    # removing the other relay frees its sender
    (subentry_id,) = config_entry.subentries
    hass.config_entries.async_remove_subentry(config_entry, subentry_id)
    await hass.async_block_till_done()
    result = await _teach_in_later(hass, result["flow_id"])

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert _sender_slot(config_entry, "DE:AD:BE:EF") == "1"


async def test_teach_in_later_after_the_gateway_was_unloaded(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, mock_gateway: Mock
) -> None:
    """Test that no sender is given out while the gateway is not set up."""
    result = await _start_add_device_flow(hass, mock_config_entry, "switch")
    result = await _choose_switch(hass, result["flow_id"])
    await hass.config_entries.async_unload(mock_config_entry.entry_id)
    mock_gateway.add_device.reset_mock()

    result = await _teach_in_later(hass, result["flow_id"])

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "teach_in"
    assert result["errors"] == {"base": "not_connected"}
    assert not mock_config_entry.subentries
    mock_gateway.add_device.assert_not_called()

    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    result = await _teach_in_later(hass, result["flow_id"])

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert _sender_slot(mock_config_entry, "DE:AD:BE:EF") == "126"


@pytest.mark.parametrize(
    ("device_type_id", "title", "entity_ids"),
    [
        pytest.param(
            "ELTAKO/F4T55E",
            "Eltako F4T55E DE:AD:BE:EF",
            [
                "event.eltako_f4t55e_de_ad_be_ef_button_a0",
                "event.eltako_f4t55e_de_ad_be_ef_button_a1",
                "event.eltako_f4t55e_de_ad_be_ef_button_b0",
                "event.eltako_f4t55e_de_ad_be_ef_button_b1",
            ],
            id="rocker_switch",
        ),
        pytest.param(
            "ELTAKO/F1T55E",
            "Eltako F1T55E DE:AD:BE:EF",
            ["event.eltako_f1t55e_de_ad_be_ef"],
            id="pushbutton",
        ),
        # the library knows from its catalog that its card stays in for long
        pytest.param(
            "ELTAKO/FKF65",
            "Eltako FKF65 DE:AD:BE:EF",
            ["event.eltako_fkf65_de_ad_be_ef"],
            id="key_card_switch",
        ),
    ],
)
async def test_add_button_of_the_catalog(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_gateway: Mock,
    device_type_id: str,
    title: str,
    entity_ids: list[str],
) -> None:
    """Test that a pushbutton or rocker switch of the catalog gets its event entities."""
    result = await _start_add_device_flow(hass, mock_config_entry)

    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        user_input={CONF_DEVICE_TYPE_ID: device_type_id, CONF_ID: "de:ad:be:ef"},
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    (subentry,) = mock_config_entry.subentries.values()
    assert subentry.title == title
    assert subentry.unique_id == "DE:AD:BE:EF"
    assert subentry.data == {
        CONF_ID: "DE:AD:BE:EF",
        CONF_DEVICE_TYPE_ID: device_type_id,
    }
    assert sorted(hass.states.async_entity_ids()) == entity_ids
    mock_gateway.add_device.assert_called_once_with(
        EURID("DE:AD:BE:EF"), DEVICE_TYPES[device_type_id], signal_entities=[]
    )
    assert mock_gateway.start.call_count == 1
    mock_gateway.stop.assert_not_called()


async def test_add_generic_rocker_switch_gets_event_entities_too(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, mock_gateway: Mock
) -> None:
    """Test that the rocker switch YAML knew is the default, and gets both.

    It has its binary sensor, and the event entities of its buttons.
    """
    result = await _start_add_device_flow(hass, mock_config_entry)

    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], user_input={CONF_ID: "de:ad:be:ef"}
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    (subentry,) = mock_config_entry.subentries.values()
    assert subentry.unique_id == "DE:AD:BE:EF"
    assert subentry.data == {
        CONF_ID: "DE:AD:BE:EF",
        CONF_DEVICE_TYPE_ID: DEVICE_TYPE_ROCKER_SWITCH,
    }
    assert hass.states.async_entity_ids(BINARY_SENSOR_DOMAIN) == [
        "binary_sensor.rocker_switch_de_ad_be_ef"
    ]
    assert sorted(hass.states.async_entity_ids(EVENT_DOMAIN)) == [
        "event.rocker_switch_de_ad_be_ef_button_a0",
        "event.rocker_switch_de_ad_be_ef_button_a1",
        "event.rocker_switch_de_ad_be_ef_button_b0",
        "event.rocker_switch_de_ad_be_ef_button_b1",
    ]
    mock_gateway.add_device.assert_called_once_with(
        EURID("DE:AD:BE:EF"),
        DEVICE_TYPES[DEVICE_TYPE_ROCKER_SWITCH],
        signal_entities=[],
    )


@pytest.mark.usefixtures("mock_gateway")
async def test_device_class_is_only_taken_for_the_generic_rocker_switch(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> None:
    """Test that a device without a binary sensor is stored without a device class.

    The form only shows the device class for the rocker switch that has one.
    """
    result = await _start_add_device_flow(hass, mock_config_entry)

    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        user_input={
            CONF_DEVICE_TYPE_ID: "ELTAKO/F4T55E",
            CONF_ID: "DE:AD:BE:EF",
            CONF_DEVICE_CLASS: "door",
        },
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    (subentry,) = mock_config_entry.subentries.values()
    assert subentry.unique_id == "DE:AD:BE:EF"
    assert subentry.data == {
        CONF_ID: "DE:AD:BE:EF",
        CONF_DEVICE_TYPE_ID: "ELTAKO/F4T55E",
    }
    assert not hass.states.async_entity_ids(BINARY_SENSOR_DOMAIN)


@pytest.mark.parametrize(
    "device_type_id",
    [
        pytest.param("EEP/A5-02-05", id="sensor"),
        pytest.param("ELTAKO/FWS81", id="water_sensor"),
        pytest.param("EEP/D2-01-07", id="actuator"),
        # its pushbutton telegrams are read as motion, not as buttons
        pytest.param("ELTAKO/FABH130", id="motion_sensor_on_a_rocker_profile"),
    ],
)
@pytest.mark.usefixtures("mock_gateway")
async def test_rocker_switch_form_offers_buttons_only(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, device_type_id: str
) -> None:
    """Test that a device which reports no button events cannot be chosen."""
    assert device_type_id in DEVICE_TYPES
    result = await _start_add_device_flow(hass, mock_config_entry)

    with pytest.raises(InvalidData):
        await hass.config_entries.subentries.async_configure(
            result["flow_id"],
            user_input={CONF_DEVICE_TYPE_ID: device_type_id, CONF_ID: "DE:AD:BE:EF"},
        )

    assert not mock_config_entry.subentries


@pytest.mark.usefixtures("mock_gateway")
async def test_rocker_switch_form_device_types(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    snapshot: SnapshotAssertion,
) -> None:
    """Test which device types of the library's catalog can be added as a button.

    The list is calculated from the catalog, so a new version of the library can
    change it.
    """
    result = await _start_add_device_flow(hass, mock_config_entry)

    selector = result["data_schema"].schema[CONF_DEVICE_TYPE_ID]
    assert selector.config["options"] == snapshot
    # the products come first, then the profiles, each in the order of their labels
    labels = [option["label"] for option in selector.config["options"]]
    products = [label for label in labels if not label.startswith("EEP ")]
    profiles = [label for label in labels if label.startswith("EEP ")]
    assert labels == products + profiles
    assert products == sorted(products, key=str.casefold)
    assert profiles == sorted(profiles, key=str.casefold)
    assert DEVICE_TYPE_ROCKER_SWITCH in [
        option["value"] for option in selector.config["options"]
    ]
