"""Tests for EnOcean config flow."""

from unittest.mock import AsyncMock, Mock, patch

from enocean_async import (
    DEVICE_TYPES,
    EEP_SPECIFICATIONS,
    EURID,
    BaseAddress,
    SerialProtocol,
)
from enocean_async.protocol.erp1.rorg import RORG
from enocean_async.protocol.erp1.telegram import ERP1Telegram
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_capture_events
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.binary_sensor import DOMAIN as BINARY_SENSOR_DOMAIN
from homeassistant.components.enocean.config_flow import EnOceanFlowHandler
from homeassistant.components.enocean.const import (
    CONF_DEVICE_TYPE_ID,
    CONF_PROTOCOL,
    DEVICE_TYPE_ROCKER_SWITCH,
    DOMAIN,
    MANUFACTURER,
    NAMED_ENTITY_KEYS,
    OBSERVED_BINARY_SENSORS,
    OBSERVED_SENSORS,
    SUBENTRY_TYPE_DEVICE,
)
from homeassistant.components.sensor import DOMAIN as SENSOR_DOMAIN
from homeassistant.config_entries import (
    SOURCE_IMPORT,
    SOURCE_USB,
    SOURCE_USER,
    ConfigEntryState,
    ConfigSubentryData,
    SubentryFlowResult,
)
from homeassistant.const import (
    ATTR_DEVICE_CLASS,
    CONF_DEVICE,
    CONF_DEVICE_CLASS,
    CONF_ID,
    STATE_UNKNOWN,
)
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType, InvalidData
from homeassistant.helpers.service_info.usb import UsbServiceInfo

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
    assert result["menu_options"] == ["rocker_switch", "sensor", "water_sensor"]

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
