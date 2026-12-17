# The simulated PTP grandmaster. `ranlab pkg build` adds the ranlab Python SDK as
# context/ranlab/ because node.json says sdk.language = python.
FROM python:3.13-alpine
COPY ranlab/ /opt/ranlab-sdk/ranlab/
ENV PYTHONPATH=/opt/ranlab-sdk PYTHONUNBUFFERED=1
COPY gm_sim.py /usr/bin/gm-sim
