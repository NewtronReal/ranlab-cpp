# The OCUDU gNB as a ranlab node. FROM the base image that scripts/ran-images.sh
# builds from upstream source (examples/images/ocudu); this adds the ranlab SDK
# (`ranlab pkg build` puts it in context/ranlab/) and the wrapper that reports
# stages.
FROM ranlab-ex/ocudu-gnb:26.10
COPY ranlab/ /opt/ranlab-sdk/ranlab/
ENV PYTHONPATH=/opt/ranlab-sdk PYTHONUNBUFFERED=1
COPY ran_node.py role.json gnb.yml.in /opt/ran/
