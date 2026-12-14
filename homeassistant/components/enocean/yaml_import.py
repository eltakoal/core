"""Import of EnOcean devices configured in YAML into the config entry.

A device is stored once per ID. Its entry holds what the device is, and under the
name of a platform the entities of that platform which were configured one by one.
"""

from collections.abc import Mapping
from types import MappingProxyType
from typing import Any

from homeassistant.config_entries import ConfigSubentry
from homeassistant.const import CONF_DEVICE_CLASS, CONF_ID, CONF_NAME, Platform
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import issue_registry as ir

from . import EnOceanConfigEntry
from .const import CONF_DEVICE_TYPE_ID, CONF_FROM_YAML, DOMAIN, SUBENTRY_TYPE_DEVICE
from .entity import device_address

BREAKS_IN_HA_VERSION = "2027.7.0"

# Platforms whose entities are stored with their device one by one, under the
# name of the platform
ENTITY_PLATFORMS = [Platform.LIGHT, Platform.SENSOR, Platform.SWITCH]


@callback
def _async_create_issue(
    hass: HomeAssistant,
    issue_id: str,
    translation_key: str,
    translation_placeholders: dict[str, str],
) -> None:
    ir.async_create_issue(
        hass,
        DOMAIN,
        issue_id,
        breaks_in_ha_version=BREAKS_IN_HA_VERSION,
        is_fixable=False,
        severity=ir.IssueSeverity.WARNING,
        translation_key=translation_key,
        translation_placeholders=translation_placeholders,
    )


@callback
def _async_get_stored_device(
    hass: HomeAssistant, platform: Platform, dev_id: list[int], name: str
) -> tuple[EnOceanConfigEntry, str, ConfigSubentry | None] | None:
    """Return the entry to import into, the device's address and its stored device.

    Return None, after creating a repair issue, if nothing can be imported.
    """
    try:
        address = str(device_address(dev_id))
    except ValueError:
        _async_create_issue(
            hass,
            f"deprecated_yaml_import_issue_invalid_id_{platform}_{_yaml_id(dev_id)}",
            "deprecated_yaml_import_issue_invalid_id",
            {"platform": platform, "name": name},
        )
        return None

    entries = hass.config_entries.async_entries(DOMAIN, include_ignore=False)
    if not entries:
        _async_create_issue(
            hass,
            f"deprecated_yaml_import_issue_no_gateway_{platform}",
            "deprecated_yaml_import_issue_no_gateway",
            {"platform": platform},
        )
        return None

    entry = entries[0]
    stored = next(
        (
            subentry
            for subentry in entry.subentries.values()
            if subentry.unique_id == address
        ),
        None,
    )
    return entry, address, stored


def _yaml_id(dev_id: list[int]) -> str:
    """Return the ID of a YAML entry as a part of an issue ID."""
    return ":".join(f"{byte:02X}" for byte in dev_id)


def _settings_id(settings: Mapping[str, Any]) -> str:
    """Return the settings of a YAML entry as a part of an issue ID.

    It gives each YAML entry which was not imported its own issue.
    """
    return (
        "_".join(
            _yaml_id(value) if isinstance(value, list) else str(value)
            for _, value in sorted(settings.items())
        )
        or "none"
    )


@callback
def async_import_yaml_device(
    hass: HomeAssistant,
    platform: Platform,
    dev_id: list[int],
    name: str,
    device_type_id: str,
    options: dict[str, Any],
) -> bool:
    """Add a device configured in YAML to the config entry.

    A repair issue tells the user to remove the YAML, or why the device could
    not be imported.

    Return True if the YAML entry has to keep its own entity: a device with its
    ID is already stored with other settings, so the entry was not imported.
    """
    if (target := _async_get_stored_device(hass, platform, dev_id, name)) is None:
        return False
    entry, address, stored = target

    device = {CONF_DEVICE_TYPE_ID: device_type_id, CONF_FROM_YAML: True, **options}
    if stored is None:
        subentry = ConfigSubentry(
            data=MappingProxyType({CONF_ID: address, **device}),
            subentry_type=SUBENTRY_TYPE_DEVICE,
            title=name,
            unique_id=address,
        )
        hass.config_entries.async_add_subentry(entry, subentry)
    elif CONF_DEVICE_TYPE_ID not in stored.data:
        # So far the device only has entities that were configured one by one,
        # and it is named after one of them
        hass.config_entries.async_update_subentry(
            entry, stored, data={**stored.data, **device, CONF_NAME: name}
        )
    elif {
        key: value
        for key, value in stored.data.items()
        if key not in (CONF_ID, CONF_NAME, *ENTITY_PLATFORMS)
    } != device:
        _async_create_issue(
            hass,
            "deprecated_yaml_import_issue_already_configured_"
            f"{platform}_{address}_{_settings_id(options)}",
            "deprecated_yaml_import_issue_already_configured",
            {
                "platform": platform,
                "name": name,
                "id": address,
                "device_class": options.get(CONF_DEVICE_CLASS, "none"),
            },
        )
        return True

    _async_create_issue(
        hass, f"deprecated_yaml_{platform}", "deprecated_yaml", {"platform": platform}
    )
    return False


@callback
def async_import_yaml_entity(
    hass: HomeAssistant,
    platform: Platform,
    dev_id: list[int],
    name: str,
    key: str,
    settings: dict[str, Any],
) -> None:
    """Add an entity configured in YAML to its device in the config entry.

    The device is created if this is its first entity. A repair issue tells the
    user to remove the YAML, or why the entity could not be imported.
    """
    if (target := _async_get_stored_device(hass, platform, dev_id, name)) is None:
        return
    entry, address, stored = target

    entity = {CONF_NAME: name, **settings}
    if stored is None:
        subentry = ConfigSubentry(
            data=MappingProxyType({CONF_ID: address, platform: {key: entity}}),
            subentry_type=SUBENTRY_TYPE_DEVICE,
            title=name,
            unique_id=address,
        )
        hass.config_entries.async_add_subentry(entry, subentry)
    elif (known := stored.data.get(platform, {}).get(key)) is None:
        hass.config_entries.async_update_subentry(
            entry,
            stored,
            data={
                **stored.data,
                platform: {**stored.data.get(platform, {}), key: entity},
            },
        )
    elif {**known, CONF_NAME: name} != entity:
        _async_create_issue(
            hass,
            "deprecated_yaml_import_issue_entity_already_configured_"
            f"{platform}_{address}_{key}_{_settings_id(settings)}",
            "deprecated_yaml_import_issue_entity_already_configured",
            {"platform": platform, "name": name, "id": address},
        )
        return

    _async_create_issue(
        hass, f"deprecated_yaml_{platform}", "deprecated_yaml", {"platform": platform}
    )


@callback
def async_report_unusable_yaml_entity(
    hass: HomeAssistant, platform: Platform, dev_id: list[int], name: str
) -> None:
    """Tell the user about a YAML entry whose entity could never have a value.

    Such an entry is not imported; the repair issue asks the user to remove it.
    """
    _async_create_issue(
        hass,
        f"deprecated_yaml_import_issue_unusable_{platform}_{_yaml_id(dev_id)}",
        "deprecated_yaml_import_issue_unusable",
        {"platform": platform, "name": name},
    )


@callback
def async_report_yaml_light_without_id(
    hass: HomeAssistant, sender_id: list[int], name: str
) -> None:
    """Tell the user about a YAML light that lacks the ID of its dimmer.

    A stored device needs that ID, so such a light is not imported; it stays a
    YAML light, and the repair issue asks the user to add the ID.
    """
    _async_create_issue(
        hass,
        f"deprecated_yaml_light_without_id_{_yaml_id(sender_id)}",
        "deprecated_yaml_light_without_id",
        {"name": name},
    )
