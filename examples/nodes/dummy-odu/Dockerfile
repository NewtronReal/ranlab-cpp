# The simulated O-DU. `ranlab pkg build` adds the ranlab Python SDK as
# context/ranlab/ because node.json says sdk.language = python.
FROM python:3.13-alpine
COPY ranlab/ /opt/ranlab-sdk/ranlab/
ENV PYTHONPATH=/opt/ranlab-sdk PYTHONUNBUFFERED=1
COPY odu_sim.py /usr/bin/odu-sim
