FROM python:3.12-slim

# Install system dependencies
RUN apt-get update && apt-get install -y --no-install-recommends \
    ffmpeg \
    mkvtoolnix \
    curl \
    unzip \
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

# Copy requirements and install Python dependencies
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Copy application code
COPY . .

# Create necessary directories
RUN mkdir -p ./videos ./logs

# Set up local binaries
RUN chmod +x run.sh aniDL

ENTRYPOINT ["./run.sh"]

