# OCUDU gNB (CU + DU in one process) with the ZeroMQ virtual radio, built from
# pinned upstream source. OCUDU is BSD-3-Clause; ranlab ships this recipe, never
# the binaries. Built once by scripts/ran-images.sh; the ocudu-gnb package is
# FROM this image.
#
#   JOBS   parallel compile jobs. Each C++ job can take 1-2 GiB of RAM.
ARG UBUNTU=26.04
FROM ubuntu:${UBUNTU} AS build
ARG DEBIAN_FRONTEND=noninteractive
RUN apt-get update && apt-get install -y --no-install-recommends \
      build-essential cmake pkg-config git ca-certificates \
      libmbedtls-dev libsctp-dev libyaml-cpp-dev libfftw3-dev libeigen3-dev libzmq3-dev \
    && rm -rf /var/lib/apt/lists/*
ARG OCUDU_REF=release_26_10
RUN git clone --depth 1 --branch "${OCUDU_REF}" https://gitlab.com/ocudu/ocudu.git /src
ARG JOBS=2
# Only what a ZMQ gNB needs: no SDR drivers, no vendor math libraries, no tests.
# -mcpu/-march=native is OCUDU's default: the image is for the machine that built it.
RUN cmake -S /src -B /build -DCMAKE_BUILD_TYPE=Release \
      -DENABLE_EXPORT=ON -DENABLE_ZEROMQ=ON \
      -DENABLE_UHD=OFF -DENABLE_SIDEKIQ=OFF -DENABLE_DIFI=OFF -DENABLE_DPDK=OFF \
      -DENABLE_MKL=OFF -DENABLE_FFTZ=OFF -DENABLE_ARMPL=OFF -DENABLE_BACKWARD=OFF \
      -DBUILD_TESTING=OFF -DENABLE_WERROR=OFF \
    && cmake --build /build --target gnb -j"${JOBS}"

FROM ubuntu:${UBUNTU}
ARG DEBIAN_FRONTEND=noninteractive
# ZeroMQ is compiled into gnb (a static library), so only the shared ones are
# needed; python3 and iproute2 are for the package's wrapper (ran_node.py).
RUN apt-get update && apt-get install -y --no-install-recommends \
      libsctp1 libyaml-cpp0.8 libfftw3-single3 libzmq5 libmbedcrypto16 libmbedtls21 libmbedx509-7 \
      python3 iproute2 iputils-ping \
    && rm -rf /var/lib/apt/lists/*
COPY --from=build /build/apps/gnb/gnb /usr/local/bin/gnb
# Fail the build, not the first deploy, if a shared library is missing.
RUN ! ldd /usr/local/bin/gnb | grep "not found"
