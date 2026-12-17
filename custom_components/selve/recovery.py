"""Recover a directly attached IPv4 gateway without replaying commands."""

import re
from ipaddress import IPv4Address

from homeassistant.const import CONF_HOST, CONF_PASSWORD

from .const import DOMAIN
from .server import SelveError, SelveHomeServer, neighbors

LAN_MAC = "lan_mac"


def normalize(value):
    raw = value.lower().replace("-", "").replace(":", "")
    if not re.fullmatch("[0-9a-f]{12}", raw) or raw == "0" * 12 or int(raw[:2], 16) & 1:
        return None
    return ":".join(raw[i : i + 2] for i in range(0, 12, 2))


def local_ip(value):
    try:
        ip = IPv4Address(value)
    except ValueError:
        return False
    return ip.is_private and not (
        ip.is_loopback or ip.is_unspecified or ip.is_reserved or ip.is_multicast
    )


def pin_if_direct(api, info):
    """Learn only a directly observed MAC. Never pin a router."""
    mac = normalize(info["mac"])
    if mac and local_ip(api.hostname) and neighbors().get(api.hostname) == {mac}:
        return mac
    return None


def verify(api):
    info = api.get_server_info()
    if api.expected_mac and normalize(info["mac"]) != api.expected_mac:
        raise SelveError("Gateway identity changed")
    return info


def find(data, hint=None):
    mac = data[LAN_MAC]
    old = SelveHomeServer(data[CONF_HOST], data[CONF_PASSWORD])
    if not local_ip(old.hostname) or normalize(mac) != mac:
        return None
    if hint == old.hostname:
        return None
    table = neighbors()
    addresses = {ip for ip, peers in table.items() if peers == {mac}}
    if hint:
        addresses.add(hint)
    addresses = {ip for ip in addresses if local_ip(ip) and ip != old.hostname}
    if len(addresses) != 1:
        return None
    ip = addresses.pop()
    # Ignore stale leases if the original gateway is still reachable.
    if hint and table.get(old.hostname) == {mac}:
        old.expected_mac = mac
        try:
            verify(old)
        except SelveError:
            pass
        else:
            return None
    host = data[CONF_HOST].replace(old.hostname, ip, 1)
    api = SelveHomeServer(host, data[CONF_PASSWORD])
    api.expected_mac = mac
    verify(api)
    if not api.get_states():
        raise SelveError("No receivers at new address")
    return host


async def recover(hass, entry, hint=None):
    """Commit only after a successful read and if the entry is unchanged."""
    data = entry.data
    if not data.get(LAN_MAC):
        return False
    try:
        host = await hass.async_add_executor_job(find, data, hint)
    except SelveError:
        return False
    entries = hass.config_entries
    if (
        not host
        or entry.data is not data
        or entries.async_get_entry(entry.entry_id) is not entry
        or entry.disabled_by
    ):
        return False
    if any(
        other is not entry and other.data.get(CONF_HOST) == host
        for other in entries.async_entries(DOMAIN)
    ):
        return False
    entries.async_update_entry(
        entry, data={**data, CONF_HOST: host}, unique_id=f"server_{host}"
    )
    return True
