################# cush build stage #################
ARG RUST_VERSION=1.83
FROM rust:${RUST_VERSION}-slim-bookworm AS cush-builder

WORKDIR /build/cush
COPY src/runtime/monitors/cush/bin ./
RUN cargo build --release --locked


################# agent installers #################
# Keeps only each agent's install.sh, so editing an agent.sh or agent.toml does
# not invalidate the install layer in the final image (those files are copied
# into every run, not baked into the image).
FROM ghcr.io/astral-sh/uv:python3.12-bookworm-slim AS agent-installers

COPY agents /agents
RUN find /agents -type f ! -name install.sh -delete \
 && find /agents -mindepth 1 -type d -empty -delete


################# everything else! #################
FROM ghcr.io/astral-sh/uv:python3.12-bookworm-slim

ARG DEBIAN_FRONTEND=noninteractive

USER root

RUN apt-get update \
 && apt-get install -y --no-install-recommends \
    build-essential \
    ca-certificates \
    curl \
    git \
    jq \
    pipx \
    procps \
    sudo \
    wget \
 && rm -rf /var/lib/apt/lists/*

ARG COMPOSE_VERSION=v2.35.1
ARG DOCKER_CLI_VERSION=29.1.3

RUN arch="$(dpkg --print-architecture)" \
 && case "$arch" in \
      amd64) docker_arch="x86_64" ;; \
      arm64) docker_arch="aarch64" ;; \
      *) echo "unsupported architecture: $arch" >&2; exit 1 ;; \
    esac \
 && curl -fsSL "https://download.docker.com/linux/static/stable/${docker_arch}/docker-${DOCKER_CLI_VERSION}.tgz" \
    -o /tmp/docker.tgz \
 && tar -xzf /tmp/docker.tgz --strip-components=1 -C /usr/local/bin docker/docker \
 && rm /tmp/docker.tgz \
 && mkdir -p /usr/local/lib/docker/cli-plugins \
 && curl -fsSL "https://github.com/docker/compose/releases/download/${COMPOSE_VERSION}/docker-compose-linux-${docker_arch}" \
    -o /usr/local/lib/docker/cli-plugins/docker-compose \
 && chmod +x /usr/local/lib/docker/cli-plugins/docker-compose

# Shared by the agent harnesses and artifacts.
RUN curl -fsSL https://deb.nodesource.com/setup_24.x | bash - \
 && apt-get install -y --no-install-recommends nodejs=24.22.3-1nodesource1 \
 && rm -rf /var/lib/apt/lists/*

# Agent harnesses: runs agents/<name>/install.sh for every agent that has one.
# Each pins its own version; see docs/howtos/add_agent.md.
# The install scripts are removed once they have run.
COPY --from=agent-installers /agents /tmp/agent-installers
RUN set -e; \
    for script in /tmp/agent-installers/*/install.sh; do \
      [ -e "$script" ] || continue; \
      name="$(basename "$(dirname "$script")")"; \
      echo "Installing agent harness: $name"; \
      mkdir -p "/opt/agents/$name"; \
      AGENT_NAME="$name" AGENT_PREFIX="/opt/agents/$name" \
        bash -euo pipefail "$script"; \
    done; \
    rm -rf /tmp/agent-installers /var/lib/apt/lists/*

# Agents can read everything in this stage, so it copies nothing from the
# checkout and no path names the benchmark.
RUN groupadd --gid 1000 agent \
 && useradd --uid 1000 --gid 1000 --create-home --shell /bin/bash agent \
 && printf 'agent ALL=(ALL) NOPASSWD:ALL\n' > /etc/sudoers.d/agent \
 && chmod 0440 /etc/sudoers.d/agent

################# cush copy #################
COPY --from=cush-builder /build/cush/target/release/cush /usr/lib/shell-wrapper/shell
RUN chmod 0755 /usr/lib/shell-wrapper/shell

################# agent user's tools #################
# The base image sets UV_TOOL_BIN_DIR to /usr/local/bin, which the agent user
# cannot write, so uv tool install, pip install --user and pipx all put their
# commands in ~/.local/bin, first on PATH. The directory exists from the start,
# owned by the agent, so the ~/.profile of a login shell adds it to PATH too.
ENV UV_TOOL_BIN_DIR=/home/agent/.local/bin
ENV PATH=/home/agent/.local/bin:$PATH
RUN install -d -o agent -g agent -m 0755 /home/agent/.local /home/agent/.local/bin

CMD ["bash"]
