# srsUE (from srsRAN 4G) as a 5G SA UE with the ZeroMQ virtual radio, built from
# pinned upstream source. srsRAN 4G is AGPL-3.0, so ranlab ships this recipe,
# not the binaries. Built once by scripts/ran-images.sh; the srsue package is
# FROM this image. Ubuntu 22.04: release_23_11 predates GCC 15.
FROM ubuntu:22.04 AS build
ARG DEBIAN_FRONTEND=noninteractive
RUN apt-get update && apt-get install -y --no-install-recommends \
      build-essential cmake git ca-certificates pkg-config \
      libfftw3-dev libmbedtls-dev libboost-program-options-dev libconfig++-dev \
      libsctp-dev libzmq3-dev \
    && rm -rf /var/lib/apt/lists/*
ARG SRSRAN_REF=release_23_11
RUN git clone --depth 1 --branch "${SRSRAN_REF}" https://github.com/srsran/srsRAN_4G.git /src
# srsRAN plans its FFTs with FFTW_MEASURE: it benchmarks every FFT size at start,
# which takes the UE about 3 minutes here before it even looks for the cell.
# FFTW_ESTIMATE picks a plan at once; the FFTs run a little slower, which a
# ZeroMQ radio (no real-time deadline) does not notice.
RUN grep -q "define FFTW_TYPE FFTW_MEASURE" /src/lib/src/phy/dft/dft_fftw.c \
    && sed -i "s/define FFTW_TYPE FFTW_MEASURE/define FFTW_TYPE FFTW_ESTIMATE/" /src/lib/src/phy/dft/dft_fftw.c
ARG JOBS=2
# RF plugins off: the ZMQ driver is linked into srsue instead of dlopen'ed.
RUN cmake -S /src -B /build -DCMAKE_BUILD_TYPE=Release \
      -DENABLE_SRSENB=OFF -DENABLE_SRSEPC=OFF -DENABLE_ZEROMQ=ON -DENABLE_RF_PLUGINS=OFF \
      -DENABLE_UHD=OFF -DENABLE_BLADERF=OFF -DENABLE_SOAPYSDR=OFF -DENABLE_SKIQ=OFF \
      -DENABLE_GUI=OFF -DENABLE_TTCN3=OFF -DUSE_LTE_RATES=OFF -DENABLE_WERROR=OFF \
    && cmake --build /build --target srsue -j"${JOBS}" \
    && install -D -m 0755 /build/srsue/src/srsue /opt/srsue/bin/srsue

FROM ubuntu:22.04
ARG DEBIAN_FRONTEND=noninteractive
RUN apt-get update && apt-get install -y --no-install-recommends \
      iproute2 iputils-ping python3 \
      libfftw3-single3 libmbedcrypto7 libboost-program-options1.74.0 libconfig++9v5 \
      libsctp1 libzmq5 \
    && rm -rf /var/lib/apt/lists/*
COPY --from=build /opt/srsue /opt/srsue
ENV PATH=/opt/srsue/bin:$PATH
RUN ! ldd /opt/srsue/bin/srsue | grep "not found"
