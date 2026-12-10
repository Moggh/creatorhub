# syntax=docker/dockerfile:1.7

# Stage 1: Install Node.js 20 runtime & production JS deps (crypto-js for XHS signing)
FROM node:20-bookworm-slim AS node-deps
WORKDIR /app
COPY package.json package-lock.json ./
RUN npm ci --omit=dev --no-audit --no-fund

# Stage 2: Final CreatorHub runtime (linux/amd64) with Chrome + Patchright + Xvfb + noVNC
FROM python:3.11-slim-bookworm

ENV DEBIAN_FRONTEND=noninteractive \
    PYTHONUTF8=1 \
    PYTHONIOENCODING=utf-8 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PLAYWRIGHT_BROWSERS_PATH=/ms-playwright \
    TZ=Asia/Shanghai \
    DISPLAY=:99 \
    CREATORHUB_CONFIG_PATH=/app/data/config.yaml \
    CREATORHUB_HOST=0.0.0.0 \
    CREATORHUB_PORT=8000 \
    CREATORHUB_ALLOW_REMOTE=1 \
    CREATORHUB_CHROME_NO_SANDBOX=1 \
    ENABLE_NOVNC=true \
    NOVNC_PORT=6080 \
    VNC_RESOLUTION=1280x800x24

WORKDIR /app

# Base runtime, virtual display (Xvfb + Fluxbox + x11vnc + noVNC), ffmpeg, and CJK/Emoji fonts
RUN apt-get update && apt-get install -y --no-install-recommends \
    ca-certificates \
    curl \
    gnupg \
    tini \
    procps \
    tzdata \
    libstdc++6 \
    libatomic1 \
    ffmpeg \
    xvfb \
    fluxbox \
    x11vnc \
    novnc \
    websockify \
    dbus \
    dbus-x11 \
    xauth \
    xdotool \
    fontconfig \
    fonts-noto-cjk \
    fonts-noto-color-emoji \
    fonts-wqy-zenhei \
    && ln -sf /usr/share/novnc/vnc.html /usr/share/novnc/index.html \
    && fc-cache -fv \
    && rm -rf /var/lib/apt/lists/*

# Official stable Google Chrome (amd64) for native XHS CDP sessions
RUN curl -fsSL https://dl.google.com/linux/direct/google-chrome-stable_current_amd64.deb -o /tmp/google-chrome.deb \
    && apt-get update \
    && apt-get install -y --no-install-recommends /tmp/google-chrome.deb \
    && rm -f /tmp/google-chrome.deb \
    && rm -rf /var/lib/apt/lists/*

# Copy Node.js binary + production node_modules (crypto-js) from Stage 1
COPY --from=node-deps /usr/local/bin/node /usr/local/bin/node
COPY --from=node-deps /app/node_modules /app/node_modules

# Install Python dependencies and Patchright Chromium (fallback browser)
COPY requirements.txt ./
RUN pip install --upgrade pip setuptools wheel \
    && pip install -r requirements.txt \
    && python -m patchright install-deps chromium \
    && python -m patchright install chromium \
    && rm -rf /var/lib/apt/lists/*

# Copy application source
COPY app ./app
COPY config.example.yaml creatorhub.py package.json package-lock.json ./
COPY docker/entrypoint.sh /usr/local/bin/creatorhub-entrypoint.sh

RUN chmod +x /usr/local/bin/creatorhub-entrypoint.sh \
    && mkdir -p /app/data /app/logs

EXPOSE 8000 6080

HEALTHCHECK --interval=30s --timeout=5s --start-period=25s --retries=3 \
    CMD curl -fsS "http://127.0.0.1:${CREATORHUB_PORT:-8000}/health" || exit 1

ENTRYPOINT ["/usr/bin/tini", "--", "/usr/local/bin/creatorhub-entrypoint.sh"]
