#!/bin/sh
# Starts Cloudflare WARP (free) as a private proxy inside this server on 127.0.0.1:40000, then the website.
# YouTube blocks many cloud-server addresses; going through WARP gives YouTube a different address.
# If WARP can't start, the website still runs and simply uses the normal connection.
mkdir -p /tmp/warp
(
  cd /tmp/warp || exit 0
  n=0
  while [ ! -f wgcf-account.toml ] && [ $n -lt 5 ]; do
    wgcf register --accept-tos >/dev/null 2>&1 || sleep 5
    n=$((n + 1))
  done
  if wgcf generate >/dev/null 2>&1 && [ -f wgcf-profile.conf ]; then
    printf 'WGConfig = /tmp/warp/wgcf-profile.conf\n\n[Socks5]\nBindAddress = 127.0.0.1:40000\n' > wireproxy.conf
    echo "WARP: proxy starting on 127.0.0.1:40000"
    while true; do
      wireproxy -s -c wireproxy.conf
      echo "WARP: proxy stopped, restarting in 10s"
      sleep 10
    done
  else
    echo "WARP: could not register; YouTube will use the normal connection"
  fi
) &
cd /home/user/app || exit 1
exec python server.py
