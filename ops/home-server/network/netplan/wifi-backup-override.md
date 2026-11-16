Wi-Fi backup (not committed as YAML because the SSID password lives in the
root-only /etc/netplan/99-home-wifi.yaml). On the Lenovo that file keeps its
access point and sets:

    wlp107s0:
      dhcp4: false
      addresses: [192.168.10.79/24]
      routes: [{to: default, via: 192.168.10.1, metric: 600}]
      nameservers: {addresses: [192.168.10.1]}
