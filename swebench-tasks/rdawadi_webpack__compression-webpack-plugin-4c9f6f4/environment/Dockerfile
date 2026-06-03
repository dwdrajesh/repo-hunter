FROM docker.io/library/node:20-slim

ARG http_proxy
ARG https_proxy
ARG no_proxy

RUN apt-get update && apt-get install -y --no-install-recommends \
    git \
    ca-certificates \
    build-essential \
    python3 \
    && rm -rf /var/lib/apt/lists/*

RUN git config --global http.sslVerify false

WORKDIR /app

RUN git clone https://github.com/webpack/compression-webpack-plugin.git . && \
    git checkout 4c9f6f4f4b3a1e61962e190ea2d651d23175aa18 && \
    npm install
