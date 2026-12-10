#!/data/data/com.termux/files/usr/bin/bash
# ErrorDownloads on an Android phone (Termux). Run once:
#   curl -fsSL https://raw.githubusercontent.com/errorcr69/errordownloads/main/phone/setup.sh | bash
set -e
echo "== ErrorDownloads phone server: installing (5-10 min) =="
yes | pkg update >/dev/null 2>&1 || true
pkg install -y python ffmpeg nodejs-lts git cloudflared curl
pip install -U yt-dlp
mkdir -p ~/.config/yt-dlp
grep -q js-runtimes ~/.config/yt-dlp/config 2>/dev/null || echo "--js-runtimes node" >> ~/.config/yt-dlp/config
if [ -d ~/errordownloads/.git ]; then git -C ~/errordownloads pull -q; else git clone -q https://github.com/errorcr69/errordownloads ~/errordownloads; fi
chmod +x ~/errordownloads/phone/*.sh
CONF=~/.errordownloads.env
if [ ! -f "$CONF" ]; then
  echo
  echo "Paste your GitHub token (keeps your link working), then press Enter."
  echo "(Nothing shows while you paste. Just press Enter to skip.)"
  read -r -s GH < /dev/tty; echo
  echo "Type your ntfy topic for 'server online' alerts, or press Enter to skip:"
  read -r NT < /dev/tty
  echo "Own domain? Paste your Cloudflare tunnel token (nothing shows), or press Enter to skip:"
  read -r -s CF < /dev/tty; echo
  PU=""
  if [ -n "$CF" ]; then echo "Type your web address, like https://errordownloads.dev :"; read -r PU < /dev/tty; fi
  printf 'GH_TOKEN=%s\nNTFY_TOPIC=%s\nCF_TUNNEL_TOKEN=%s\nPUBLIC_URL=%s\n' "$GH" "$NT" "$CF" "$PU" > "$CONF"; chmod 600 "$CONF"
fi
mkdir -p ~/.termux/boot
cat > ~/.termux/boot/errordownloads <<'B'
#!/data/data/com.termux/files/usr/bin/sh
termux-wake-lock
nohup ~/errordownloads/phone/run.sh >> ~/errordownloads.log 2>&1 &
B
chmod +x ~/.termux/boot/errordownloads
echo
echo "== Done. Start the server now with:  ~/errordownloads/phone/run.sh =="
