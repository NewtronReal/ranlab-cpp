# Open5GS 5G core (NRF, SCP, AMF, SMF, UPF, AUSF, UDM, UDR, PCF, NSSF, BSF): the
# installed daemons, plus MongoDB for its subscriber database. Built from
# pinned upstream source; Open5GS is AGPL-3.0, so ranlab ships this recipe, not
# the binaries. Built once by scripts/ran-images.sh; the open5gs-core package is
# FROM this image.
FROM ubuntu:22.04 AS build
ARG DEBIAN_FRONTEND=noninteractive
RUN apt-get update && apt-get install -y --no-install-recommends \
      build-essential git ca-certificates meson ninja-build flex bison pkg-config cmake \
      libsctp-dev libgnutls28-dev libgcrypt-dev libssl-dev libidn11-dev libmongoc-dev \
      libbson-dev libyaml-dev libnghttp2-dev libmicrohttpd-dev libcurl4-gnutls-dev \
      libtins-dev libtalloc-dev \
    && rm -rf /var/lib/apt/lists/*
ARG OPEN5GS_REF=v2.7.6
RUN git clone --depth 1 --branch "${OPEN5GS_REF}" https://github.com/open5gs/open5gs /src
ARG JOBS=2
RUN cd /src && meson setup build --prefix=/opt/open5gs --libdir=lib \
    && ninja -j"${JOBS}" -C build && ninja -C build install \
    && install -m 0755 misc/db/open5gs-dbctl /opt/open5gs/bin/open5gs-dbctl \
    && for d in /opt/open5gs/lib/*-linux-gnu; do \
         [ -d "$d" ] && cp -a "$d"/. /opt/open5gs/lib/ && rm -rf "$d"; \
       done
# (meson subprojects such as prometheus-client-c ignore --libdir and install into
# lib/<arch>-linux-gnu; the loop flattens that, so one LD_LIBRARY_PATH fits any arch)

FROM ubuntu:22.04
ARG DEBIAN_FRONTEND=noninteractive
RUN apt-get update && apt-get install -y --no-install-recommends \
      ca-certificates curl gnupg iproute2 iputils-ping python3 \
      libsctp1 libgnutls30 libgcrypt20 libssl3 libidn12 libmongoc-1.0-0 libbson-1.0-0 \
      libyaml-0-2 libnghttp2-14 libmicrohttpd12 libcurl3-gnutls libtins4.0 libtalloc2 \
    && curl -fsSL https://pgp.mongodb.com/server-7.0.asc | gpg --dearmor -o /usr/share/keyrings/mongodb-7.0.gpg \
    && echo "deb [arch=amd64,arm64 signed-by=/usr/share/keyrings/mongodb-7.0.gpg] https://repo.mongodb.org/apt/ubuntu jammy/mongodb-org/7.0 multiverse" \
         > /etc/apt/sources.list.d/mongodb-org-7.0.list \
    && apt-get update && apt-get install -y --no-install-recommends mongodb-org-server mongodb-mongosh \
    && rm -rf /var/lib/apt/lists/*
COPY --from=build /opt/open5gs /opt/open5gs
ENV PATH=/opt/open5gs/bin:$PATH LD_LIBRARY_PATH=/opt/open5gs/lib
# Fail the build, not the first deploy, if a shared library is missing.
RUN for d in /opt/open5gs/bin/open5gs-*d; do ! ldd "$d" | grep "not found" || exit 1; done
