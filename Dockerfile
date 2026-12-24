FROM node:22-slim AS webui
WORKDIR /webui
COPY webui/package.json webui/package-lock.json ./
RUN npm ci
COPY webui ./
RUN npm run build

FROM node:22-slim AS companion
WORKDIR /companion
COPY companion/package.json companion/package-lock.json ./
RUN npm ci
COPY companion ./
RUN npm run build

FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app

COPY pyproject.toml ./
COPY ancilla_bot ./ancilla_bot
COPY data/prompts ./data/prompts
COPY skills ./skills
COPY --from=webui /webui/dist ./webui/dist
COPY --from=companion /companion/dist ./companion/dist

RUN pip install --no-cache-dir .

# ブラウザの道具を使うときだけ Chromium を入れる（compose.browser.yaml が 1 にする）
ARG WITH_BROWSER=
RUN if [ -n "$WITH_BROWSER" ]; then apt-get update && apt-get install -y --no-install-recommends chromium fonts-noto-cjk && rm -rf /var/lib/apt/lists/*; fi

# 設定の API が書く .env は data（volume）に置く。/app/.env はそこへのリンク
RUN mkdir -p /app/workspace /app/data && ln -s data/.env /app/.env

EXPOSE 8765 8767

CMD ["ancilla", "start", "--foreground"]
