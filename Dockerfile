FROM python:3.11-slim
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg unzip curl ca-certificates \
 && rm -rf /var/lib/apt/lists/*
RUN curl -sL -o /tmp/b.zip https://www.bok.net/Bento4/binaries/Bento4-SDK-1-6-0-641.x86_64-unknown-linux-musl.zip \
 && unzip -j /tmp/b.zip '*/mp4decrypt' -d /usr/local/bin/ && chmod +x /usr/local/bin/mp4decrypt
RUN curl -sL -o /tmp/n.zip https://github.com/nilaoda/N_m3u8DL-RE/releases/latest/download/N_m3u8DL-RE_linux-x64.zip \
 && unzip -j /tmp/n.zip 'N_m3u8DL-RE' -d /usr/local/bin/ && chmod +x /usr/local/bin/N_m3u8DL-RE
RUN curl -sL -o /usr/local/bin/telegram-bot-api https://github.com/tdlib/telegram-bot-api/releases/latest/download/telegram-bot-api \
 && chmod +x /usr/local/bin/telegram-bot-api
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY . .
CMD ["bash", "start.sh"]
