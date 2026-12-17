# The dummy SMO: receives other nodes' events through lab.json stream routes and
# prints them. `ranlab pkg build` adds the ranlab Python SDK as context/ranlab/.
FROM python:3.13-alpine
COPY ranlab/ /opt/ranlab-sdk/ranlab/
ENV PYTHONPATH=/opt/ranlab-sdk PYTHONUNBUFFERED=1
COPY smo_sim.py /usr/bin/smo-sim
