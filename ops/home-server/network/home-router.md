# Home router (TP-Link EX511)

Replaced the Cudy WR1300 on 2026-11-17. Secrets (admin and Wi-Fi passwords) are not
stored here.

On 2027-01-01 the line moved from RSAWEB to Afrihost (MetroFibre fibre), with the
same router. What changed is marked "since 2027-01-01" below. Those entries come
from the owner and from what the network shows; the router's pages were not re-read.

## Addressing

| Item | Value |
|---|---|
| LAN | `192.168.10.0/24`, gateway and DNS handed out by DHCP: `192.168.10.1` |
| DHCP pool | `192.168.10.100` to `192.168.10.199`, lease 120 minutes |
| WAN | Connection `dynamic-ip`, Internet Connection Type Dynamic IP, no VLAN, NAT on. The router ships with PPPoE, which did not work with RSAWEB. |
| WAN address | Since 2027-01-01 the line is behind carrier-grade NAT: the router gets a private `100.64.0.0/10` address and shares its public address with other customers. Nothing from the internet can reach a port forward. On RSAWEB the router had its own public dynamic address. |
| Port forward | `jellyfin-edge`, TCP 443 to `192.168.10.78:8920`. Receives nothing from outside while the line is behind carrier-grade NAT, and is not needed while `tv.klingbiel.org` uses [the relay](../jellyfin.md#relay-getting-past-carrier-grade-nat). UPnP off. |
| MAC Clone | Since 2027-01-01 "Clone Current Computer MAC Address", set with Afrihost support from the owner's MacBook (reported by the owner). Before that, the old Cudy's address. |
| Wi-Fi 2.4 GHz | SSID `B20-WV-24-GHZ`, WPA2-PSK (AES), OFDMA and TWT off |
| Wi-Fi 5 GHz | SSID `B20 Worlds View`, WPA2-PSK (AES) |
| Band Steering | **Off.** It merges both bands under one name, so `B20-WV-24-GHZ` disappears and the smart devices that only know that name drop off. Afrihost's setup turned it on. |

If the line stops getting an address, look at Advanced, Network, Internet, MAC
Clone first and call Afrihost support. Do not go back to the old Cudy address
`D4:0D:AB:10:77:FD`: that was for RSAWEB. Afrihost may expect the address that is
saved there now, so write it down privately before a factory reset or a new router.

## Address reservations

Set under Advanced, Network, DHCP Server, Address Reservation. The Lenovo addresses
are also static in `netplan/`, so the reservations only protect against a netplan
mistake.

| IP | Device | MAC |
|---|---|---|
| `192.168.10.78` | Lenovo, wired (primary) | `00:E0:4C:29:55:20` |
| `192.168.10.79` | Lenovo, Wi-Fi (backup) | `A0:51:0B:80:19:57` |
| `192.168.10.146` | Tapo P110 plug | `60:15:6F:28:3E:A3` |
| `192.168.10.165` | Tapo L530 bulb | `18:69:45:CD:99:43` |
| `192.168.10.19` | Tapo bulb | `18:69:45:CD:A9:85` |
| `192.168.10.207` | ESP/Sonoff | `EC:94:CB:9F:0E:2C` |

## Topology

ONT to EX511 WAN port. Lenovo ethernet (USB NIC) to an EX511 LAN port. Everything
else joins over Wi-Fi.

## Migration notes

- The Cudy backup file is encrypted and cannot be read or imported on another
  router, so settings were recreated by hand. Keep an export of the EX511 under
  System Tools, Backup & Restore, kept outside the repository.
- The Cudy firmware shows no DHCP pool or reservation pages, so those values were
  chosen rather than copied.
- Two routers must not share the `192.168.10.0/24` LAN or SSIDs at the same time.
