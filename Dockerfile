# syntax=docker/dockerfile:1
# B3 container image.
#
# B3 is standard-library-only Python, so this image deliberately stays
# small: no package installation from PyPI, no supervisor, and no web
# server. The source tree is copied explicitly (instead of `COPY . .`)
# so a local .env, .git directory, or test fixtures can never be baked
# into an image layer. When a new runtime directory lands in the repo,
# add it to the COPY list below (and to flake.nix).

FROM python:3.12-slim-bookworm

ARG B3_VERSION=dev
ARG VCS_REF=unknown

LABEL org.opencontainers.image.title="B3" \
      org.opencontainers.image.description="AI agent for Windows, Linux and Termux terminals" \
      org.opencontainers.image.source="https://github.com/DoDevo/B3" \
      org.opencontainers.image.version="${B3_VERSION}" \
      org.opencontainers.image.revision="${VCS_REF}" \
      org.opencontainers.image.licenses="LicenseRef-Proprietary"

# B3_AUTO_UPGRADE=0: the image is the version. Upgrading means pulling
# a newer image, never mutating /app inside a running container.
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/app \
    HOME=/home/b3 \
    B3_AUTO_UPGRADE=0

# git and CA certificates are the only system tools the agent shell is
# expected to need; everything else comes from the Python standard
# library. Add tools here only when a shipped feature requires them.
RUN apt-get update \
 && apt-get install -y --no-install-recommends ca-certificates git \
 && rm -rf /var/lib/apt/lists/* \
 && groupadd --gid 10001 b3 \
 && useradd --uid 10001 --gid b3 --home-dir /home/b3 --create-home \
      --shell /bin/bash b3 \
 && mkdir -p /app /workspace \
 && chown -R b3:b3 /app /workspace /home/b3

WORKDIR /app

COPY --chown=b3:b3 pyproject.toml README.md LICENSE b3.py ./
COPY --chown=b3:b3 b3_agent ./b3_agent
COPY --chown=b3:b3 skills ./skills
COPY --chown=b3:b3 locales ./locales
COPY --chown=b3:b3 catalog ./catalog

# Both spellings work, matching the native installers. The wrappers go
# through `python -m b3_agent` so the copied skills/, locales/, and
# catalog/ trees stay next to the code that reads them.
RUN printf '#!/bin/sh\nexec python -m b3_agent "$@"\n' > /usr/local/bin/b3 \
 && cp /usr/local/bin/b3 /usr/local/bin/B3 \
 && chmod 0755 /usr/local/bin/b3 /usr/local/bin/B3 \
 && python -c "import b3_agent"

USER b3
WORKDIR /workspace

# /home/b3 holds B3 memory, sessions, and config; /workspace is where
# the agent reads and writes project files. Mount both (see
# docker-compose.yml) or they vanish with the container.
VOLUME ["/home/b3", "/workspace"]

# Import-only probe: `--check` also reports provider configuration,
# which is not a container-health signal.
HEALTHCHECK --interval=60s --timeout=10s --start-period=10s --retries=3 \
  CMD python -c "import b3_agent" || exit 1

ENTRYPOINT ["b3"]
CMD []
