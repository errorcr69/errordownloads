# errordownloads on Render (free Docker web service).
FROM python:3.12-slim

# ffmpeg: merging, MP3/M4A, conversions, cover art. deno: lets yt-dlp handle YouTube's player code.
RUN apt-get update \
 && apt-get install -y --no-install-recommends ffmpeg ca-certificates \
 && rm -rf /var/lib/apt/lists/*
COPY --from=denoland/deno:bin /deno /usr/local/bin/deno
RUN pip install --no-cache-dir -U "yt-dlp[default,curl-cffi]"

# run as a normal user, not root
RUN useradd -m -u 1000 user
USER user
ENV HOME=/home/user PATH=/home/user/.local/bin:$PATH PYTHONUNBUFFERED=1 PORT=10000
WORKDIR /home/user/app
COPY --chown=user server.py index.html ./

EXPOSE 10000
CMD ["python", "server.py"]

