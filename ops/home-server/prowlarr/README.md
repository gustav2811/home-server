# Prowlarr on the Lenovo

Prowlarr is part of the [media-arr Compose project](../media-arr/compose.yaml) and shares the `gluetun` Proton VPN network namespace, so indexer lookups leave through the tunnel. `gluetun` carries the alias `prowlarr`, so Radarr and Sonarr still reach it at `http://prowlarr:9696`. Prowlarr reaches them at `http://radarr:7878` and `http://sonarr:8989`. The host publishes the UI on loopback.

| Item | Location |
| --- | --- |
| Compose manifest | `/opt/media-arr/compose.yaml` (service `prowlarr`, systemd unit `media-arr.service`) |
| Persistent application state | `/var/lib/prowlarr` mounted at `/config` |
| Private UI | `127.0.0.1:9696` on the Lenovo |
| Image | LinuxServer Prowlarr, pinned to the registry digest in [media-arr/compose.yaml](../media-arr/compose.yaml) |

Open the UI from the Mac by leaving this SSH tunnel running and browsing to [Prowlarr](http://127.0.0.1:9696/). If Prowlarr shows its first-run authentication screen, choose Forms authentication and set a username and password there.

```bash
ssh -N -L 9696:127.0.0.1:9696 \
  -o HostName=home-server.tail26188d.ts.net \
  -o HostKeyAlias=192.168.10.78 home-server
```

To add a public torrent indexer, use **Indexers → Add Indexer** and filter for **Torrent** and **Public**. Choose a built-in integration, test it, and save it. Prowlarr connects to Radarr and Sonarr with **Add and Remove Only** sync. It uses each application's configured categories to decide where to send a new indexer. Private torrent trackers and Usenet indexers use the same catalog and app connections.

The initial deployment left indexer selection to the operator. Internet Archive, LimeTorrents, The Pirate Bay, and YTS were subsequently enabled in the UI. Interactive searches returned results in both Radarr and Sonarr.

Radarr and Sonarr send approved grabs to qBittorrent. See the [media stack runbook](../media-arr/README.md#configure-qbittorrent-and-the-download-clients) for download categories and import verification.

For Forms login, set **Allowed Hosts** to `127.0.0.1,localhost,prowlarr,home-server.tail26188d.ts.net` so the SSH tunnel, the Docker service URL, and Tailscale Serve on port 8453 all work. Without the tailnet name, Serve reaches Prowlarr and Prowlarr answers HTTP 400. Use **Indexers → Test All Indexers** to check provider connectivity. If an indexer is unavailable, test it individually and check **System → Events** for the cause.

## Recreate or verify

Deploy it with the media-arr stack: see [the media-arr runbook](../media-arr/README.md). Create `/var/lib/prowlarr` with owner `1000:1000` and mode `0700` for a fresh deployment. FlareSolverr runs in the same namespace, so its Prowlarr proxy host is `http://127.0.0.1:8191/`.

[connect-arr.py](connect-arr.py) tests both app connections and prints catalog and configuration counts. Run it on the Lenovo with `sudo -n python3`, passing `--apply` on a fresh deployment to save the verified connections. The script uses the apps' API keys locally and emits only status summaries. Back up `/var/lib/prowlarr` with the existing private service backup workflow before upgrading.
