# The dummy O-RU: a stand-in radio unit that walks through its stages and then
# idles, so labs have something realistic to wire up and watch.
FROM alpine:3.20
ARG BUILD_TYPE=release
RUN echo "dummy-oru build type: ${BUILD_TYPE}" > /etc/oru-build
COPY oru-sim /usr/bin/oru-sim
COPY oru.yaml /etc/oru.yaml
