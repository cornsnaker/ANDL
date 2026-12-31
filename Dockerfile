FROM python:3.12-slim

# Install system dependencies
RUN apt-get update && apt-get install -y --no-install-recommends \
    ffmpeg \
    mkvtoolnix \
    curl \
    unzip \
    7zip \
    sudo \
    gcc \
    python3-dev \
    && rm -rf /var/lib/apt/lists/*

# Download and install Bento4 mp4decrypt
RUN curl -L -o /tmp/bento4.zip \
    "https://www.bok.net/Bento4/binaries/Bento4-SDK-1-6-0-641.x86_64-unknown-linux.zip" \
    && unzip /tmp/bento4.zip -d /tmp/bento4 \
    && cp /tmp/bento4/Bento4-SDK-1-6-0-641.x86_64-unknown-linux/bin/mp4decrypt /usr/local/bin/mp4decrypt \
    && chmod +x /usr/local/bin/mp4decrypt \
    && rm -rf /tmp/bento4 /tmp/bento4.zip

# Set working directory
WORKDIR /app

# Download and install the aniDL CLI (multi-downloader-nx) into /app.
# The bot runs ./aniDL from /app, and aniDL reads ./config and ./widevine from there.
ARG ANIDL_URL="https://github.com/cornsnaker/multi-downloader-nx/releases/download/1.1.7/multi-downloader-nx-linux-x64-cli.7z"
ARG ANIDL_SHA256="bc92cd96d8d5e9b149181e84bb3a7d455cd9f1bc60329563b7adcc9f829897a4"
RUN curl -fsSL -o /tmp/anidl.7z "$ANIDL_URL" \
    && echo "$ANIDL_SHA256  /tmp/anidl.7z" | sha256sum -c - \
    && "$(command -v 7z || command -v 7zz)" x -y -o/tmp/anidl /tmp/anidl.7z \
    && cp -a /tmp/anidl/multi-downloader-nx-linux-x64-cli/aniDL \
             /tmp/anidl/multi-downloader-nx-linux-x64-cli/config \
             /tmp/anidl/multi-downloader-nx-linux-x64-cli/widevine \
             /tmp/anidl/multi-downloader-nx-linux-x64-cli/playready \
             /tmp/anidl/multi-downloader-nx-linux-x64-cli/package.json \
             /tmp/anidl/multi-downloader-nx-linux-x64-cli/NotoSans-Regular.ttf \
             /app/ \
    && chmod +x /app/aniDL \
    && rm -rf /tmp/anidl /tmp/anidl.7z

# Copy requirements and install Python dependencies
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Copy application code
COPY . .

# Create necessary directories
RUN mkdir -p ./videos ./logs ./auto-data ./widevine ./playready \
    && chmod +x run.sh \
    && useradd --system --create-home --home-dir /home/andl --shell /usr/sbin/nologin andl \
    && chown -R andl:andl /app

# Run the bot and aniDL without root privileges.
USER andl

ENTRYPOINT ["./run.sh"]
