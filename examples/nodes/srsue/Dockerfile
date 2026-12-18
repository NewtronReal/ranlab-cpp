# srsUE as a ranlab node. FROM the base image that scripts/ran-images.sh builds
# from upstream source (examples/images/srsue); this adds the ranlab SDK and the
# wrapper that reports stages.
FROM ranlab-ex/srsue:23.11
COPY ranlab/ /opt/ranlab-sdk/ranlab/
ENV PYTHONPATH=/opt/ranlab-sdk PYTHONUNBUFFERED=1
COPY ran_node.py role.json ue.conf.in ue-setup.sh /opt/ran/
