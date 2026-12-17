# The dummy O-RU: a stand-in radio unit that walks through its stages and reports
# them through the ranlab Python SDK. `ranlab pkg build` puts the SDK into the
# build context (context/ranlab/) because node.json says sdk.language = python.
FROM python:3.13-alpine
ARG BUILD_TYPE=release
RUN echo "dummy-oru build type: ${BUILD_TYPE}" > /etc/oru-build
COPY ranlab/ /opt/ranlab-sdk/ranlab/
ENV PYTHONPATH=/opt/ranlab-sdk PYTHONUNBUFFERED=1
COPY oru_sim.py /usr/bin/oru-sim
COPY oru.yaml /etc/oru.yaml
