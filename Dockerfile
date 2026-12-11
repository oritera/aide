# syntax=docker/dockerfile:1.7

ARG PYTHON_VERSION=3.12

FROM python:${PYTHON_VERSION}-slim-bookworm AS runtime

ARG DEBIAN_MIRROR=
ARG DEBIAN_SECURITY_MIRROR=
ARG NODE_MAJOR=22
ARG CLAUDE_CODE_NPM_PACKAGE=@anthropic-ai/claude-code
ARG CODEX_NPM_PACKAGE=@openai/codex
ARG IOA_REPO=chainreactors/ioa
ARG IOA_RELEASE=latest
ARG MTP_INSTALL_SPEC="meta-tooling-protocol[mcp] @ git+https://github.com/oritera/meta-tooling-protocol.git"
ARG TARGETOS
ARG TARGETARCH

ENV DEBIAN_FRONTEND=noninteractive
RUN set -eux; \
    if [ -n "${DEBIAN_SECURITY_MIRROR}" ]; then \
      sed -i "s|http://deb.debian.org/debian-security|${DEBIAN_SECURITY_MIRROR}|g" /etc/apt/sources.list.d/debian.sources; \
    fi; \
    if [ -n "${DEBIAN_MIRROR}" ]; then \
      sed -i "s|http://deb.debian.org/debian|${DEBIAN_MIRROR}|g" /etc/apt/sources.list.d/debian.sources; \
    fi; \
    apt-get -o Acquire::Retries=5 update && \
    apt-get -o Acquire::Retries=5 install -y --no-install-recommends \
      ca-certificates \
      curl \
      git \
    && rm -rf /var/lib/apt/lists/*

RUN curl -fsSL "https://deb.nodesource.com/setup_${NODE_MAJOR}.x" | bash - && \
    apt-get -o Acquire::Retries=5 install -y --no-install-recommends nodejs && \
    rm -rf /var/lib/apt/lists/*

RUN set -eux; \
    os="${TARGETOS:-linux}"; \
    arch="${TARGETARCH:-$(dpkg --print-architecture)}"; \
    case "${arch}" in \
      x86_64) arch="amd64" ;; \
      aarch64) arch="arm64" ;; \
    esac; \
    case "${os}/${arch}" in \
      linux/amd64) ioa_asset="ioa_linux_amd64" ;; \
      linux/arm64) ioa_asset="ioa_linux_arm64" ;; \
      *) echo "Unsupported IOA release target: ${os}/${arch}" >&2; exit 1 ;; \
    esac; \
    case "${IOA_RELEASE}" in \
      latest) ioa_base_url="https://github.com/${IOA_REPO}/releases/latest/download" ;; \
      [0-9]*) ioa_base_url="https://github.com/${IOA_REPO}/releases/download/v${IOA_RELEASE}" ;; \
      *) ioa_base_url="https://github.com/${IOA_REPO}/releases/download/${IOA_RELEASE}" ;; \
    esac; \
    curl -fsSL --retry 5 --retry-delay 2 --retry-all-errors "${ioa_base_url}/ioa_checksums.txt" -o /tmp/ioa_checksums.txt; \
    curl -fsSL --retry 5 --retry-delay 2 --retry-all-errors "${ioa_base_url}/${ioa_asset}" -o "/tmp/${ioa_asset}"; \
    grep "  ${ioa_asset}$" /tmp/ioa_checksums.txt > /tmp/ioa.sha256; \
    (cd /tmp && sha256sum -c /tmp/ioa.sha256); \
    install -m 0755 "/tmp/${ioa_asset}" /usr/local/bin/ioa; \
    rm -f /tmp/ioa_checksums.txt /tmp/ioa.sha256 "/tmp/${ioa_asset}"

RUN npm install -g "${CLAUDE_CODE_NPM_PACKAGE}" "${CODEX_NPM_PACKAGE}"

WORKDIR /app

RUN python -m venv /opt/aide
ENV VIRTUAL_ENV=/opt/aide
ENV PATH="/opt/aide/bin:${PATH}"

COPY pyproject.toml README.md LICENSE ./
COPY aide ./aide
COPY resources ./resources
COPY src/intent_config ./src/intent_config
COPY src/intent_core ./src/intent_core
COPY src/intent_claw ./src/intent_claw
COPY src/intent_lang ./src/intent_lang

COPY scripts/aide-docker-entrypoint.sh /usr/local/bin/aide-docker-entrypoint

RUN chmod +x /usr/local/bin/aide-docker-entrypoint /usr/local/bin/ioa && \
    python -m pip install --no-cache-dir --upgrade pip uv && \
    uv pip install --python /opt/aide/bin/python "${MTP_INSTALL_SPEC}" && \
    uv pip install --python /opt/aide/bin/python -e . && \
    uv pip install --python /opt/aide/bin/python -e ./src/intent_lang && \
    aide --help >/dev/null && \
    mtp --help >/dev/null && \
    ioa --help >/dev/null

RUN mkdir -p /workspace /data

ENV AIDE_HOST=0.0.0.0
ENV AIDE_PORT=8000
ENV AIDE_WORKSPACE=/workspace
ENV AIDE_DATA_ROOT=/data
ENV AIDE_SANDBOX_ENABLED=false
ENV AIDE_MODE=gateway
ENV AIDE_THREADS=5
ENV AIDE_PROVIDER=openai
ENV AIDE_MODEL=gpt-5.1-all
ENV AIDE_BASE_URL=
ENV AIDE_MAX_RETRIES=10

EXPOSE 8000
VOLUME ["/workspace", "/data"]

ENTRYPOINT ["aide-docker-entrypoint"]
