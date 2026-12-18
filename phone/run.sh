#!/data/data/com.termux/files/usr/bin/bash
# Runs ErrorDownloads + a free Cloudflare tunnel, restarts them if they stop, and publishes the public link.
# Keeps itself up to date from GitHub (see "Auto-update" below).
cd ~/errordownloads || exit 1
[ -f ~/.errordownloads.env ] && . ~/.errordownloads.env
# New code from GitHub is taken only if it at least compiles: server.py (python) and this script (bash -n).
# Checked in a throwaway folder, so the running copy and the work folder are never touched.
code_ok() {
  c="$HOME/.edcheck"; rm -rf "$c"; mkdir -p "$c" || return 1
  git archive "$1" server.py phone/run.sh 2>/dev/null | tar -x -C "$c" 2>/dev/null || return 1
  bash -n "$c/phone/run.sh" 2>/dev/null && python -m py_compile "$c/server.py" 2>/dev/null
}
# pick up fixes automatically (only if they compile)
if git fetch -q origin main 2>/dev/null && ! git merge-base --is-ancestor origin/main HEAD 2>/dev/null; then
  if code_ok origin/main; then git merge -q --ff-only origin/main >/dev/null 2>&1 || true
  else echo "update skipped: $(git log -1 --format='%h %s' origin/main) does not compile, staying on $(git log -1 --format=%h HEAD)"; fi
fi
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
# BIND_HOST: only this phone (the tunnel) may connect, not other devices on the same Wi-Fi or network.
# (A named tunnel's settings may say "localhost", which can mean ::1, so it keeps the old setting.)
[ -z "$CF_TUNNEL_TOKEN" ] && BIND_HOST=${BIND_HOST:-127.0.0.1}
export PORT=7860 WORK_DIR="$HOME/.edwork" BIND_HOST=${BIND_HOST:-0.0.0.0} NTFY_TOPIC WORKER_KEY
mkdir -p "$WORK_DIR"
termux-wake-lock 2>/dev/null || true
# Only one copy may run: stop any older run.sh (and its restart loops), then its server and tunnel.
# (Two copies fight over the port and the work folder, and every lookup then fails.)
old_pids=$(pgrep -f "phone/run.sh")
for p in $old_pids; do [ "$p" != "$$" ] && kill "$p" 2>/dev/null; done
pkill -f "python server.py" 2>/dev/null; pkill -f "cloudflared tunnel" 2>/dev/null; sleep 2
( while true; do [ -s ~/.ed_topic ] && export NTFY_TOPIC=$(cat ~/.ed_topic); python server.py; echo "server stopped, restarting in 5s"; sleep 5; done ) &
srv_loop=$!

# Auto-update: every UPDATE_EVERY seconds (default 600; 0 = off) look for new code on GitHub. When there is some,
# wait until nothing is running (/health says active=0), take it, and restart only the server (back in ~5 s; the
# tunnel and its link stay up). If run.sh itself changed, this whole script starts again instead (new link).
UPDATE_EVERY=${UPDATE_EVERY:-600}
case $UPDATE_EVERY in ''|*[!0-9]*) UPDATE_EVERY=600 ;; esac
trap 'exec bash phone/run.sh' USR1   # the update loop asks for this when run.sh changed
if [ "$UPDATE_EVERY" -gt 0 ]; then
  ( nap=""; trap '[ -n "$nap" ] && kill $nap 2>/dev/null; exit 0' TERM INT HUP   # no sleep left behind
    pause() { sleep "$1" & nap=$!; wait $nap; nap=""; }
    idle() {   # nothing running: the server says active=0 (or no server is answering at all)
      h=$(curl -sS -m 10 "http://127.0.0.1:$PORT/health" 2>/dev/null); rc=$?
      [ $rc = 7 ] && return 0
      [ $rc = 0 ] && [ "$(printf '%s' "$h" | sed -n 's/.* active=\([0-9-]*\).*/\1/p')" = 0 ]
    }
    wait_idle() {   # poll every 30 s, give up after 30 min (the next round tries again)
      tries=0
      while ! idle; do
        tries=$((tries + 1))
        [ $tries -gt 60 ] && { echo "auto-update: server busy for 30 min, trying again later"; return 1; }
        pause 30
      done
    }
    said=""; pending=""; bad=""   # pending: new code taken but the server not restarted yet (it got busy again)
    while true; do
      pause "$UPDATE_EVERY"
      if git fetch -q origin main 2>/dev/null && new=$(git rev-parse -q --verify origin/main) \
          && ! git merge-base --is-ancestor "$new" HEAD; then
        files=$(git diff --name-only HEAD "$new")
        code=$(printf '%s\n' "$files" | grep -v '\.md$')   # only .md text changed: no restart, no wait
        if [ -n "$code" ] && ! code_ok "$new"; then   # broken code: stay on what runs now, say so once
          if [ "$bad" != "$new" ]; then
            echo "auto-update: $(git log -1 --format='%h %s' "$new") does not compile, staying on $(git log -1 --format=%h HEAD)"
            [ -s ~/.ed_topic ] && NTFY_TOPIC=$(cat ~/.ed_topic)
            [ -n "$NTFY_TOPIC" ] && curl -fsS -m 15 -H "Title: ErrorDownloads update skipped" \
              -d "New code does not compile: $(git log -1 --format='%h %s' "$new")" "https://ntfy.sh/$NTFY_TOPIC" >/dev/null 2>&1 &
          fi
          bad=$new   # not taken; a restart still waiting from an earlier update goes ahead below
        else
          if [ -n "$code" ] && git merge-base --is-ancestor HEAD "$new"; then wait_idle || continue; fi
          if ! git merge -q --ff-only origin/main >/dev/null 2>&1; then
            [ "$said" != "$new" ] && echo "auto-update: can't update, this copy has its own changes (see: git status)"
            said=$new; continue
          fi
          echo "auto-update: now on $(git log -1 --format='%h %s')"
          pending=$(printf '%s\n%s\n' "$pending" "$code" | grep .)
        fi
      fi
      [ -z "$pending" ] && continue
      wait_idle || continue   # checked again right before the restart: a job may have started meanwhile
      bye=""
      if printf '%s\n' "$pending" | grep -qx 'phone/run.sh'; then
        bye=1; kill $srv_loop 2>/dev/null; pkill -f "python server.py"   # nothing new can start from here on
        kill -USR1 $$   # the main script starts the new run.sh (it stops this loop and the tunnel)
        [ -n "$CF_TUNNEL_TOKEN" ] && pkill -f "cloudflared tunnel"   # its tunnel runs in front: let it go
      else
        pkill -f "python server.py"   # the loop above starts it again with the new code
      fi
      pending=""
      [ -s ~/.ed_topic ] && NTFY_TOPIC=$(cat ~/.ed_topic)
      [ -n "$NTFY_TOPIC" ] && curl -fsS -m 15 -H "Title: ErrorDownloads updated" \
        -d "Now on $(git log -1 --format='%h %s')" "https://ntfy.sh/$NTFY_TOPIC" >/dev/null 2>&1 &
      [ -n "$bye" ] && exit 0   # the new run.sh starts its own update loop
    done ) &
fi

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
