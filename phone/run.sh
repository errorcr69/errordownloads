#!/data/data/com.termux/files/usr/bin/bash
# Runs ErrorDownloads + a free Cloudflare tunnel, restarts them if they stop, and publishes the public link.
cd ~/errordownloads || exit 1
[ -f ~/.errordownloads.env ] && . ~/.errordownloads.env
git pull -q --ff-only 2>/dev/null || true   # pick up fixes automatically
# A phone has far more memory than the 512 MB cloud plan: run more jobs at once, stream videos from 10 min,
# and fetch 8 pieces of each video in parallel.
export WORK_SLOTS=${WORK_SLOTS:-3} STREAM_SLOTS=${STREAM_SLOTS:-3} LONG_MINUTES=${LONG_MINUTES:-10} FRAGMENTS=${FRAGMENTS:-8}
export PORT=7860 WORK_DIR="$HOME/.edwork" NTFY_TOPIC
mkdir -p "$WORK_DIR"
termux-wake-lock 2>/dev/null || true
pkill -f "python server.py" 2>/dev/null; pkill -f "cloudflared tunnel" 2>/dev/null; sleep 1
( while true; do python server.py; echo "server stopped, restarting in 5s"; sleep 5; done ) &

publish() {
  url=$1
  echo "PUBLIC LINK: $url"
  if [ -n "$GH_TOKEN" ]; then
    api=https://api.github.com/repos/errorcr69/errordownloads/contents/tunnel.txt
    sha=$(curl -fsS -H "Authorization: Bearer $GH_TOKEN" "$api?ref=tunnel" | sed -n 's/.*"sha": *"\([0-9a-f]*\)".*/\1/p' | head -1)
    b64=$(printf '%s' "$url" | base64 | tr -d '\n')
    body="{\"message\":\"tunnel\",\"branch\":\"tunnel\",\"content\":\"$b64\"${sha:+,\"sha\":\"$sha\"}}"
    if curl -fsS -X PUT -H "Authorization: Bearer $GH_TOKEN" -d "$body" "$api" >/dev/null; then
      echo "Saved. Your fixed link: https://errorcr69.github.io/erroros/dl/"
    else
      echo "Could not save the link to GitHub (check the token)."
    fi
  fi
  [ -n "$NTFY_TOPIC" ] && curl -fsS -H "Title: ErrorDownloads is online" -H "Click: $url" -d "$url" "https://ntfy.sh/$NTFY_TOPIC" >/dev/null || true
}

if [ -n "$CF_TUNNEL_TOKEN" ]; then
  # Own domain: named Cloudflare tunnel (the address never changes).
  [ -n "$PUBLIC_URL" ] && ( sleep 15; publish "$PUBLIC_URL" ) &
  while true; do
    cloudflared tunnel --no-autoupdate run --token "$CF_TUNNEL_TOKEN"
    echo "tunnel stopped, restarting in 10s"; sleep 10
  done
fi

while true; do
  log="$HOME/.edtunnel.log"; : > "$log"
  cloudflared tunnel --no-autoupdate --url "http://127.0.0.1:$PORT" > "$log" 2>&1 &
  pid=$!
  url=""
  for i in $(seq 1 90); do
    url=$(grep -o 'https://[a-z0-9-]*\.trycloudflare\.com' "$log" | head -1)
    [ -n "$url" ] && break; sleep 1
  done
  [ -n "$url" ] && publish "$url" || echo "Tunnel did not start; retrying"
  wait $pid
  echo "tunnel stopped, restarting in 10s"; sleep 10
done
