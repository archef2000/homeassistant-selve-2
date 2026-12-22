# Selve Home Server 2 Integration for Home Assistant

This custom integration is for the [Home Server 2](https://www.selve.de/home/produkte/smarthome/selve-home-server-2/sw10029/) from Selve.

Information from https://www.selve.de/service-downloads/software/

## Available entities
![Entities](entities.png)

### Native Commeo shutter groups

Motor groups defined on the server appear as additional covers. Open, close
and stop each send one command to the gateway group ID. No scene import or
individual command loop is involved. A receiver can belong to multiple groups.
Avoid targeting both a group and its members in the same automation.

The attributes `member_sids`, `member_count`, `closed_count` and `unknown_count`
summarize the receiver reports. The group is closed only when all known
members report a fully closed position. Movement, timeout or missing feedback
can leave the state unknown. Reload the integration after changing membership.
A group has no position slider. Switch groups and Iveo groups are excluded.

## Installation

Please follow [this guide](https://www.hacs.xyz/docs/faq/custom_repositories/) to add this repo as a custom repository to your Home Assistant Hacs installation.

For a manual installation, copy `custom_components/selve` into your Home Assistant
configuration directory under `custom_components/`. Remove any old
`custom_components/selve-2` copy instead of loading both. The domain remains
`selve`, so existing entries, devices and entities are kept.

After a restart, add **Selve Home Server 2** under Settings → Devices & services.

Enter a hostname or IP address, optionally with a port. Use an explicit
`https://` URL for a TLS endpoint with a trusted certificate. Bare hosts use HTTP.
Check the model and firmware before completing setup.

### Credentials and network

The gateway API used here sends the password in the `auth` query parameter.
URL encoding is **not encryption**. HTTP exposes the password on the network,
and even with TLS the endpoint or a reverse proxy may log request URLs.
Use a dedicated password on a trusted LAN and disable query logging.
The integration does not follow redirects or downgrade HTTPS to HTTP.

Leave 30-second polling enabled unless you have verified multicast reception
from the gateway (IPv4 239.255.255.250, UDP 1901). Push updates cover Commeo
state fields only. With polling disabled, lost updates can leave stale values.
Diagnostics include only counts and status flags.

### Development

On Python 3.14 install `requirements-test.txt` in a virtual environment and run
`python -m pytest`. The plugin pins Home Assistant 2026.10.4.
For a separate smoke test, install `homeassistant==2026.12.2` and `ftfy==6.2.3`
in another environment and run `python smoke.py` from the repository root.
Both use simulated devices. The smoke test uses a temporary configuration directory.


## Automatic IP address recovery

When using a private IPv4 address on the same LAN, the integration remembers
the gateway MAC after a successful connection if the Linux ARP table confirms
it. Let the integration connect once after upgrading. A DHCP reservation is
still recommended.

Home Assistant DHCP discovery can report a new address for the registered
gateway. On setup or polling failure, the integration also checks the local
ARP table. Recovery requires one unambiguous candidate, a matching TCP
peer MAC before sending credentials, matching SELVE server information
and a successful, nonempty receiver list. It keeps the protocol and port,
updates the existing entry and reconnects. Motor commands are never replayed.

Discovery can take time until the host learns the new address. With polling
disabled, recovery relies on DHCP notifications or a reload. Hostnames,
routed networks, IPv6 and hosts without a readable /proc/net/arp need DNS
or manual configuration. A MAC check helps avoid accidental address reuse.
It does not authenticate a device against spoofing or encrypt HTTP.
