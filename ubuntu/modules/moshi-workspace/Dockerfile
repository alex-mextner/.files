FROM debian:trixie-slim@sha256:a72b4433de1cf7d6bae0c4cee74d0547f58601a643b3375f070c51600d63b6b2 AS packages
# One signed Debian snapshot pins every package and transitive dependency.
# Check-Valid-Until is disabled only for these two immutable archive timestamps.
RUN rm /etc/apt/sources.list.d/debian.sources && \
    printf '%s\n' \
      'deb [check-valid-until=no signed-by=/usr/share/keyrings/debian-archive-keyring.gpg] http://snapshot.debian.org/archive/debian/20261128T000000Z trixie main' \
      'deb [check-valid-until=no signed-by=/usr/share/keyrings/debian-archive-keyring.gpg] http://snapshot.debian.org/archive/debian-security/20261128T000000Z trixie-security main' > /etc/apt/sources.list
ARG ROLE
RUN set -eu; case "$ROLE" in \
      workspace) packages='openssh-server openssh-client tmux ca-certificates git less curl python3' ;; \
      ingress) packages='haproxy' ;; egress) packages='squid' ;; *) exit 2 ;; \
    esac; apt-get -o Acquire::Retries=2 update; \
    DEBIAN_FRONTEND=noninteractive apt-get -o Acquire::Retries=2 install -y --no-install-recommends $packages; \
    rm -rf /var/lib/apt/lists/* /var/cache/apt/archives/*; \
    rm -f /etc/ssh/ssh_host_*; \
    if [ "$ROLE" = workspace ]; then \
      groupadd -g 10001 moshi; useradd -m -u 10001 -g 10001 -s /bin/bash -p '*' moshi; \
      install -d -o 10001 -g 10001 -m 0700 /var/lib/moshi-hostkeys /var/lib/moshi-access /home/moshi/work; \
      install -d -m 0755 /run/sshd; \
    fi
FROM packages AS runtime
ARG ROLE
COPY payload/ /
COPY sshd_config moshi.toml squid.conf start-workspace moshi-enroll gateway-ready /etc/moshi/
RUN if [ "$ROLE" = workspace ]; then \
      install -m 0755 /etc/moshi/start-workspace /etc/moshi/moshi-enroll /usr/local/bin/; \
    fi
