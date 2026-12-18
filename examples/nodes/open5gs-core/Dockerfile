# The Open5GS 5G core as a ranlab node. FROM the base image that
# scripts/ran-images.sh builds from upstream source (examples/images/open5gs);
# this adds the ranlab SDK and the wrapper that reports stages.
FROM ranlab-ex/open5gs:2.7.6
COPY ranlab/ /opt/ranlab-sdk/ranlab/
ENV PYTHONPATH=/opt/ranlab-sdk PYTHONUNBUFFERED=1
COPY ran_node.py role.json 5gc.yml.in core-setup.sh core-run.sh /opt/ran/
