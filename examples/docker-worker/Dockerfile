# syntax=docker/dockerfile:1
# Build with --target cpp, java, python, javascript, typescript, rust or minimal.
FROM ubuntu:24.04 AS builder

ENV DEBIAN_FRONTEND=noninteractive
RUN apt-get update && apt-get install -y --no-install-recommends \
    mmdebstrap ubuntu-keyring ca-certificates

# Add tools shared by every target here. Keep the builder outside /rootfs.
ENV MUNDANE_PACKAGES="python3 git bash coreutils findutils grep sed gawk \
    diffutils less file passwd ca-certificates"
ARG MUNDANE_UID=1000
ARG MUNDANE_GID=1000

COPY <<'EOF' /usr/local/bin/check-rootfs
set -eu
# Fail a build if a new dependency pulls APT into the worker.
dpkg-query -W -f='${Package} ${Status}\n' > /tmp/packages
if grep -E '^(apt|apt-utils|libapt-pkg[^ ]*) install ok installed$' /tmp/packages; then
    echo "Unexpected APT dependency in worker" >&2
    exit 1
fi
for tool in apt apt-get apt-cache apt-config; do
    test ! -e "/usr/bin/$tool"
done
rm -rf /etc/apt /var/cache/apt /var/lib/apt /var/log/* /usr/share/man/* /usr/share/info/* /tmp/*
python3 -I -c 'import sys, json, tempfile, zipfile, zlib; assert sys.version_info >= (3, 11)'
git --attr-source=HEAD --version
EOF

COPY --chmod=755 <<'EOF' /usr/local/bin/build-rootfs
#!/bin/sh
set -eu

case "$(dpkg --print-architecture)" in
    amd64) archive=http://archive.ubuntu.com/ubuntu
           security=http://security.ubuntu.com/ubuntu ;;
    *)     archive=http://ports.ubuntu.com/ubuntu-ports
           security=$archive ;;
esac

mmdebstrap \
    --mode=root --variant=essential --format=directory \
    --skip=chroot/mount \
    --aptopt='APT::Install-Recommends "false"' \
    --keyring=/usr/share/keyrings/ubuntu-archive-keyring.gpg \
    --include="$MUNDANE_PACKAGES $*" \
    --customize-hook="${CUSTOMIZE_HOOK:-true}" \
    noble /rootfs \
    "deb $archive noble main universe" \
    "deb $archive noble-updates main universe" \
    "deb $security noble-security main universe"

chroot /rootfs groupadd --gid "$MUNDANE_GID" mundane
chroot /rootfs useradd --uid "$MUNDANE_UID" --gid mundane --create-home --shell /bin/bash mundane
install -d -o "$MUNDANE_UID" -g "$MUNDANE_GID" /rootfs/workspace
install -d -m 1777 /rootfs/tmp
chroot /rootfs sh -s < /usr/local/bin/check-rootfs
# Directory output can include device nodes. The runtime supplies /dev.
rm -rf /rootfs/dev/*
EOF

FROM builder AS cpp-build
RUN build-rootfs \
    build-essential \
    clang \
    clang-format \
    clang-tidy \
    cmake \
    ninja-build \
    gdb \
    pkg-config

FROM scratch AS cpp
COPY --from=cpp-build /rootfs/ /
ENV HOME=/home/mundane LANG=C.UTF-8
WORKDIR /workspace
USER mundane
RUN --network=none g++ --version && clang++ --version && cmake --version && ninja --version && gdb --version

FROM builder AS java-packages
# Resolve against the new root's package database using the builder's APT.
COPY --chmod=755 <<'EOF' /download-java
#!/bin/sh
set -eu
mkdir -p /packages/partial
APT_CONFIG="$MMDEBSTRAP_APT_CONFIG" apt-get -o Dir::Cache::archives=/packages \
    --yes --download-only --no-install-recommends install \
    openjdk-21-jdk-headless \
    maven \
    unzip
cp /usr/local/bin/check-rootfs /packages/
EOF
RUN CUSTOMIZE_HOOK=/download-java build-rootfs

# OpenJDK's postinst needs /proc. Let Docker mount it in the running root.
FROM scratch AS java-build
COPY --from=java-packages /rootfs/ /
RUN --mount=type=bind,from=java-packages,source=/packages,target=/packages \
    DEBIAN_FRONTEND=noninteractive dpkg --install /packages/*.deb && \
    sh /packages/check-rootfs

FROM scratch AS java
COPY --from=java-build / /
ENV HOME=/home/mundane LANG=C.UTF-8
WORKDIR /workspace
USER mundane
RUN --network=none java -version && javac -version && mvn -version

FROM builder AS python-build
RUN build-rootfs \
    python3-dev \
    python3-pip \
    python3-venv \
    python3-pytest \
    python3-setuptools \
    python3-wheel \
    build-essential

FROM scratch AS python
COPY --from=python-build /rootfs/ /
ENV HOME=/home/mundane LANG=C.UTF-8
WORKDIR /workspace
USER mundane
RUN --network=none python3 -m pip --version && python3 -m venv --help && python3 -m pytest --version

FROM builder AS javascript-build
RUN build-rootfs \
    nodejs \
    npm

FROM scratch AS javascript
COPY --from=javascript-build /rootfs/ /
ENV HOME=/home/mundane LANG=C.UTF-8
WORKDIR /workspace
USER mundane
RUN --network=none node --version && npm --version

FROM builder AS typescript-build
RUN build-rootfs \
    nodejs \
    npm \
    node-typescript

FROM scratch AS typescript
COPY --from=typescript-build /rootfs/ /
ENV HOME=/home/mundane LANG=C.UTF-8
WORKDIR /workspace
USER mundane
RUN --network=none node --version && npm --version && tsc --version

FROM builder AS rust-build
RUN build-rootfs \
    rustc \
    cargo \
    rustfmt \
    rust-clippy \
    build-essential \
    pkg-config \
    libssl-dev

FROM scratch AS rust
COPY --from=rust-build /rootfs/ /
ENV HOME=/home/mundane LANG=C.UTF-8
WORKDIR /workspace
USER mundane
RUN --network=none rustc --version && cargo --version && rustfmt --version && cargo clippy --version

FROM builder AS minimal-build
RUN build-rootfs

FROM scratch AS minimal
COPY --from=minimal-build /rootfs/ /
ENV HOME=/home/mundane LANG=C.UTF-8
WORKDIR /workspace
USER mundane
RUN --network=none python3 --version && git --version
