# errordownloads on Render (free Docker web service).
FROM python:3.12-slim

# ffmpeg: merging, MP3/M4A, conversions, cover art. deno: lets yt-dlp handle YouTube's player code.
RUN apt-get update \
 && apt-get install -y --no-install-recommends ffmpeg ca-certificates fonts-noto-core \
 && rm -rf /var/lib/apt/lists/*
COPY --from=denoland/deno:bin /deno /usr/local/bin/deno
RUN pip install --no-cache-dir -U "yt-dlp[default,curl-cffi]" anthropic

# Cloudflare WARP (free) as a local proxy for YouTube: wgcf makes the WARP profile, wireproxy runs it
# as a SOCKS5 proxy without needing root or special network permissions.
ADD https://github.com/ViRb3/wgcf/releases/download/v2.3.1/wgcf_2.3.1_linux_amd64 /usr/local/bin/wgcf
RUN chmod 755 /usr/local/bin/wgcf \
 && python -c "import urllib.request, tarfile, io, os, shutil; t = tarfile.open(fileobj=io.BytesIO(urllib.request.urlopen('https://github.com/windtf/wireproxy/releases/download/v1.1.3/wireproxy_linux_amd64.tar.gz').read())); t.extractall('/tmp/wp'); p = [os.path.join(r, f) for r, _, fs in os.walk('/tmp/wp') for f in fs if f == 'wireproxy'][0]; shutil.move(p, '/usr/local/bin/wireproxy'); shutil.rmtree('/tmp/wp')" \
 && chmod 755 /usr/local/bin/wireproxy

# run as a normal user, not root
RUN useradd -m -u 1000 user
USER user
ENV HOME=/home/user PATH=/home/user/.local/bin:$PATH PYTHONUNBUFFERED=1 PORT=10000
WORKDIR /home/user/app
COPY --chown=user server.py index.html start.sh ./

EXPOSE 10000
CMD ["sh", "start.sh"]
