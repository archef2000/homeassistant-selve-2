"""Only include operational counters, never raw gateway or entry data."""

from . import SelveConfigEntry


async def async_get_config_entry_diagnostics(hass, entry: SelveConfigEntry):
    coordinator = entry.runtime_data
    return {
        "polling": coordinator.update_interval is not None,
        "last_update_success": coordinator.last_update_success,
        "udp_listening": coordinator.listening,
        "device_count": len(coordinator.data),
    }
