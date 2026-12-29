# syntax=docker/dockerfile:1
#
# PCB vetting image: ghcr.io/gamename/pcb-vetting
#
# Base: the official KiCad automation image, pinned by tag AND by the digest of
# its manifest list, resolved from Docker Hub on Dec 16, 2026 (America/Chicago)
# with the registry HTTP API. The manifest list digest below was checked by
# hashing the downloaded manifest.
#   kicad/kicad:10.0.9  index  sha256:a76312572fee46b01e877c387935de542c5715d5c538ae7a6b3557663e92cc10
#   linux/amd64 manifest      sha256:95b9db852c7025111dcbe2cd774e2a102522fad71d74c0257807368513180793
# The 10.0.9 image is Debian 13 (trixie) with Python 3.13 and no pip.
#
# Since Dec 20, 2026 the base is the -full variant of the same release, which
# adds the KiCad stock 3D model library (/usr/share/kicad/3dmodels), so the
# board render step shows every part mounted. Digest from `docker pull
# kicad/kicad:10.0.9-full` on Dec 20, 2026:
#   kicad/kicad:10.0.9-full    sha256:75ea7f8653b64b81df7c48a551b75fc5cc7bb5b477ebd3d7a5eff981763c9178
#
# No board files are copied into this image. Only tools, the standing
# checks and the entrypoints are added.

FROM kicad/kicad:10.0.9-full@sha256:75ea7f8653b64b81df7c48a551b75fc5cc7bb5b477ebd3d7a5eff981763c9178

ARG SVW_VETTING_VERSION=0.3.3
LABEL org.opencontainers.image.title="pcb-vetting" \
      org.opencontainers.image.description="KiCad 10.0.9 plus PCB review tools and standing checks, for vetting boards before fabrication" \
      org.opencontainers.image.source="https://github.com/gamename/pcb-vetting" \
      org.opencontainers.image.version="${SVW_VETTING_VERSION}" \
      org.opencontainers.image.base.name="docker.io/kicad/kicad:10.0.9-full"

USER root

SHELL ["/bin/bash", "-o", "pipefail", "-c"]

# pip/venv are not in the base image (the fab gate's own workflow installs
# python3-pip the same way). git fetches the pinned tool sources.
RUN apt-get update \
 && apt-get install -y --no-install-recommends python3-pip python3-venv git ca-certificates \
 && rm -rf /var/lib/apt/lists/*

ENV TZ=America/Chicago \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PIP_NO_CACHE_DIR=1
# PYTHONDONTWRITEBYTECODE is deliberately NOT set: with it set, KiBot 1.9.1 fails
# at startup ("cannot import name 'macros' from 'kibot.macros'"), seen in the
# Dec 16, 2026 simulated install on this base image.

# Each tool gets its own virtualenv so their dependencies cannot clash.
# Versions are the ones used in the Dec 16, 2026 local review runs.

# pcb-fab-gate v1.16.0 (pcb-gate package), public repo gamename/pcb-fab-gate,
# commit a0e39b4e2d3e16d1ce74662668970c29387c761d (tag v1.16.0). Tool only; no board files.
RUN git clone --quiet --depth 1 --branch v1.16.0 https://github.com/gamename/pcb-fab-gate.git /tmp/pcb-fab-gate \
 && test "$(git -C /tmp/pcb-fab-gate rev-parse HEAD)" = "a0e39b4e2d3e16d1ce74662668970c29387c761d" \
 && python3 -m venv /opt/vetting/fabgate \
 && /opt/vetting/fabgate/bin/pip install --quiet /tmp/pcb-fab-gate/pcb-gate \
 && rm -rf /tmp/pcb-fab-gate

# kicad-verify 0.6.0 (not on PyPI), github.com/techmiguel/kicad-verify
# commit 6c0e32278922e9fd23baf6d3b65b5bc223451968.
RUN git clone --quiet https://github.com/techmiguel/kicad-verify.git /tmp/kicad-verify \
 && git -C /tmp/kicad-verify checkout --quiet 6c0e32278922e9fd23baf6d3b65b5bc223451968 \
 && python3 -m venv /opt/vetting/kverify \
 && /opt/vetting/kverify/bin/pip install --quiet /tmp/kicad-verify \
 && rm -rf /tmp/kicad-verify

# kicad-verify's own analysis engine, kicad-happy v2.3.1 (commit
# 06840467ad0f5d76af45f64449b1f5ecb10f052f), vendored so that kicad-verify never
# has to download it at run time. kicad-happy is not run as a separate check.
COPY vendor/kicad-happy/ /opt/vetting/kicad-happy-v2.3.1/
ENV KICAD_HAPPY_DIR=/opt/vetting/kicad-happy-v2.3.1 \
    KICAD_VERIFY_CACHE=/tmp/kicad-verify-cache

# KiBot 1.9.1 from PyPI. KiBot imports wx (wxPython), which the base image ships
# as the Debian package python3-wxgtk4.0 in the system dist-packages, so this
# venv is created with --system-site-packages.
RUN python3 -m venv --system-site-packages /opt/vetting/kibot \
 && /opt/vetting/kibot/bin/pip install --quiet kibot==1.9.1 lxml==6.2.1  && find /opt/vetting/kibot -name __pycache__ -type d -prune -exec rm -rf {} +
# lxml 6.2.1 is the version in the local KiBot 1.9.1 install; without it KiBot
# stops with "No module named 'lxml'". The __pycache__ removal avoids stale
# bytecode written while PYTHONDONTWRITEBYTECODE was set, which produced the same macros import error.

# akcli 0.24.0 from PyPI (distribution name akcli-kicad).
RUN python3 -m venv /opt/vetting/akcli \
 && /opt/vetting/akcli/bin/pip install --quiet akcli-kicad==0.24.0

# pcb-inspector 0.2.1 (not on PyPI), github.com/takzen/pcb-inspector
# commit c687f70a38cedb0da224a4e00ee1e85a91d90880 (tag v0.2.1).
# Installed without the optional "claude" extra; its vision review stays off.
RUN git clone --quiet https://github.com/takzen/pcb-inspector.git /tmp/pcb-inspector \
 && git -C /tmp/pcb-inspector checkout --quiet c687f70a38cedb0da224a4e00ee1e85a91d90880 \
 && python3 -m venv /opt/vetting/inspector \
 && /opt/vetting/inspector/bin/pip install --quiet /tmp/pcb-inspector \
 && rm -rf /tmp/pcb-inspector

# Standing checks and the entrypoints.
COPY checks/ /opt/vetting/checks/
COPY config/ /opt/vetting/config/
COPY bin/vet-pcb /usr/local/bin/vet-pcb
COPY bin/vet-jlc-order /usr/local/bin/vet-jlc-order
COPY tests/ /tmp/tests/
# The build fails if the JLC placement check cannot tell a good placement file from a bad one.
RUN /opt/vetting/fabgate/bin/python /tmp/tests/test_jlc_placement.py && rm -rf /tmp/tests
RUN chmod 0755 /usr/local/bin/vet-pcb /usr/local/bin/vet-jlc-order /opt/vetting/checks/*.py \
 && mkdir -p /out && chown kicad:kicad /out

# Record what was installed, for the report header.
RUN { echo "pcb-vetting ${SVW_VETTING_VERSION}"; \
      echo "kicad-cli $(kicad-cli version)"; \
      echo "jlc-placement check (blocking, build-tested)"; \
      echo "pcb-fab-gate v1.16.0 (a0e39b4e2d3e16d1ce74662668970c29387c761d)"; \
      /opt/vetting/kverify/bin/pip show kicad-verify | grep -E '^(Name|Version)'; \
      /opt/vetting/kibot/bin/pip show kibot | grep -E '^(Name|Version)'; \
      /opt/vetting/akcli/bin/pip show akcli-kicad | grep -E '^(Name|Version)'; \
      /opt/vetting/inspector/bin/pip show pcb-inspector | grep -E '^(Name|Version)'; \
    } > /opt/vetting/VERSIONS && cat /opt/vetting/VERSIONS

# Keep the base image's unprivileged user.
USER kicad
WORKDIR /work
ENTRYPOINT ["/usr/local/bin/vet-pcb"]
CMD ["--help"]
