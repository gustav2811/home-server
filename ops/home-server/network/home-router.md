# Home router (TP-Link EX511)

Replaced the Cudy WR1300 on 2026-11-17. Secrets (admin and Wi-Fi passwords) are not
stored here.

## Addressing

| Item | Value |
|---|---|
| LAN | `192.168.10.0/24`, gateway and DNS handed out by DHCP: `192.168.10.1` |
| DHCP pool | `192.168.10.100` to `192.168.10.199`, lease 120 minutes |
| WAN | Connection `dynamic-ip`, Internet Connection Type Dynamic IP, no VLAN, NAT on. The router ships with PPPoE, which does not work with this ISP. |
| Wi-Fi 2.4 GHz | SSID `B20-WV-24-GHZ`, WPA2-PSK (AES), OFDMA and TWT off |
| Wi-Fi 5 GHz | SSID `B20 Worlds View`, WPA2-PSK (AES) |

If the ISP stops handing out a lease, clone the old Cudy WAN MAC
`D4:0D:AB:10:77:FD` under the WAN connection's Advanced, MAC Clone section.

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
