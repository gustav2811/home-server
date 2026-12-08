# Edge Caddy for tv.klingbiel.org: Caddy 2.11.9 plus two pinned modules.
# - caddy-dns/cloudflare: ACME DNS-01, so no port 80 and the geo filter
#   never blocks certificate validation.
# - mholt/caddy-dynamicdns: keeps the tv A record on the home IP.
# Built on the server: docker build -t home-server/jellyfin-edge:2.11.9-cf0.2.4-ddns67d107a .
FROM docker.io/library/caddy:2.11.9-builder-alpine@sha256:86e132d1d6db8850352b2dbc15f82a4cb25363ac305ee41e11405873e5931f37 AS build
RUN xcaddy build v2.11.9 \
    --with github.com/caddy-dns/cloudflare@v0.2.4 \
    --with github.com/mholt/caddy-dynamicdns@67d107a42c0279f6e6d58a6afe646745c8b44f78

FROM docker.io/library/caddy:2.11.9-alpine@sha256:003a97808e781aa9f7e75cc2f43d34d461099031faf5e20faefb9f61126836f0
COPY --from=build /usr/bin/caddy /usr/bin/caddy
# The image grants caddy cap_net_bind_service as a file capability. The edge
# listens on 8443 and runs with cap_drop ALL + no-new-privileges, where a file
# capability makes exec fail, so remove it.
RUN setcap -r /usr/bin/caddy && ! getcap /usr/bin/caddy | grep -q cap_
