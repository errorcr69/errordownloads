#!/data/data/com.termux/files/usr/bin/bash
# Runs ErrorDownloads + a free Cloudflare tunnel, restarts them if they stop, and publishes the public link.
cd ~/errordownloads || exit 1
[ -f ~/.errordownloads.env ] && . ~/.errordownloads.env
git pull -q --ff-only 2>/dev/null || true   # pick up fixes automatically
# A phone has far more memory than the 512 MB cloud plan: run more jobs at once, stream videos from 10 min,
# and fetch 8 pieces of each video in parallel.
export WORK_SLOTS=${WORK_SLOTS:-3} STREAM_SLOTS=${STREAM_SLOTS:-3} LONG_MINUTES=${LONG_MINUTES:-10} FRAGMENTS=${FRAGMENTS:-8}
WORKER_URL=https://errordownloads.uhackederror.workers.dev
# Secret shared only with our Cloudflare Worker (the front door). It is published encrypted to the Worker's
# public key (phone/ed_pub.pem), so only the Worker can read it. The server trusts the visitor IP the Worker
# passes on, and relays visitor alerts, only when a request carries this key.
KEYF="$HOME/.ed_worker_key"
if [ ! -s "$KEYF" ]; then (umask 077; head -c 24 /dev/urandom | od -An -tx1 | tr -d ' \n' > "$KEYF"); fi
chmod 600 "$KEYF"
WORKER_KEY=$(cat "$KEYF")
command -v openssl >/dev/null 2>&1 || pkg install -y openssl-tool >/dev/null 2>&1 || pkg install -y openssl >/dev/null 2>&1 || true
# Alerts go to the private topic the Worker hands out (fetched below); the old public one is only a fallback.
[ -s ~/.ed_topic ] && NTFY_TOPIC=$(cat ~/.ed_topic)
export PORT=7860 WORK_DIR="$HOME/.edwork" NTFY_TOPIC WORKER_KEY
mkdir -p "$WORK_DIR"
termux-wake-lock 2>/dev/null || true
# Only one copy may run: stop any older run.sh (and its restart loops), then its server and tunnel.
# (Two copies fight over the port and the work folder, and every lookup then fails.)
old_pids=$(pgrep -f "phone/run.sh")
for p in $old_pids; do [ "$p" != "$$" ] && kill "$p" 2>/dev/null; done
pkill -f "python server.py" 2>/dev/null; pkill -f "cloudflared tunnel" 2>/dev/null; sleep 2
( while true; do [ -s ~/.ed_topic ] && export NTFY_TOPIC=$(cat ~/.ed_topic); python server.py; echo "server stopped, restarting in 5s"; sleep 5; done ) &

# Ask the Worker for the private alert topic (it answers only once it can read our key), then restart the
# server so its alerts use it.
fetch_topic() {
  for i in $(seq 1 16); do
    sleep 15
    t=$(curl -fsS -m 15 -H "X-ED-Key: $WORKER_KEY" "$WORKER_URL/__topic" 2>/dev/null)
    if printf '%s' "$t" | grep -qE '^ev-[0-9a-f]{24}$'; then
      if [ "$t" != "$(cat ~/.ed_topic 2>/dev/null)" ]; then
        (umask 077; printf '%s' "$t" > ~/.ed_topic); pkill -f "python server.py"
        curl -fsS -H "Title: ErrorDownloads is online" -d "Alerts now come here. $WORKER_URL" "https://ntfy.sh/$t" >/dev/null || true
      fi
      return
    fi
  done
}

publish() {
  url=$1
  echo "PUBLIC LINK: $url"
  if [ -n "$GH_TOKEN" ]; then
    api=https://api.github.com/repos/errorcr69/errordownloads/contents/tunnel.txt
    sha=$(curl -fsS -H "Authorization: Bearer $GH_TOKEN" "$api?ref=tunnel" | sed -n 's/.*"sha": *"\([0-9a-f]*\)".*/\1/p' | head -1)
    enc=$(printf '%s' "$WORKER_KEY" | openssl pkeyutl -encrypt -pubin -inkey phone/ed_pub.pem \
          -pkeyopt rsa_padding_mode:oaep -pkeyopt rsa_oaep_md:sha256 2>/dev/null | base64 | tr -d '\n')
    b64=$(printf '%s\n%s\n' "$url" "$enc" | base64 | tr -d '\n')
    body="{\"message\":\"tunnel\",\"branch\":\"tunnel\",\"content\":\"$b64\"${sha:+,\"sha\":\"$sha\"}}"
    if curl -fsS -X PUT -H "Authorization: Bearer $GH_TOKEN" -d "$body" "$api" >/dev/null; then
      echo "Saved. Your fixed link: $WORKER_URL"
      [ -n "$enc" ] && fetch_topic &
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
