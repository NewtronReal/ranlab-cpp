# ranlab-api: the controller (FastAPI), tshark, ranlab-init, and the built web UI.
#   docker build -f docker/api.Dockerfile -t ranlab-api .
# Every stage starts from the same small base; the final image keeps none of the
# build tools (Node, gcc, the wheel builder).
ARG BASE=python:3.13-alpine

# ---- the web UI: web/dist ---------------------------------------------------------
FROM ${BASE} AS web
RUN apk add --no-cache nodejs npm
WORKDIR /src/web
COPY web/package.json web/package-lock.json web/.npmrc ./
RUN npm ci --ignore-scripts --no-audit --no-fund
COPY web/ ./
RUN npm run build

# ---- ranlab-init, static (musl): it runs inside every node's container ------------
FROM ${BASE} AS init
RUN apk add --no-cache gcc musl-dev
COPY init/ranlab-init.c /src/
RUN gcc -std=c11 -Os -static -Wall -Wextra -Wpedantic -Wshadow -Wconversion -Werror \
        -o /ranlab-init /src/ranlab-init.c \
 && strip /ranlab-init

# ---- the controller as a wheel (it carries the JSON Schemas) ----------------------
FROM ${BASE} AS wheel
WORKDIR /src
COPY schema/ schema/
COPY controller/ controller/
RUN pip wheel --no-cache-dir --no-deps -w /dist ./controller

# ---- the image ---------------------------------------------------------------------
FROM ${BASE}
# tshark for on-demand decode; it runs as nobody (see capture/tshark.py).
RUN apk add --no-cache tshark
COPY --from=wheel /dist/ /tmp/dist/
RUN pip install --no-cache-dir "$(ls /tmp/dist/ranlab_controller-*.whl)[api]" && rm -rf /tmp/dist
COPY --from=init /ranlab-init /opt/ranlab/ranlab-init
COPY --from=web /src/web/dist/ /opt/ranlab/web/
COPY docker/api-entrypoint.sh /usr/local/bin/ranlab-entrypoint
# The root-free netd stand-in, for compose.dry.yaml (trying ranlab without root).
COPY scripts/fake-netd.py /opt/ranlab/fake-netd.py
ENV RANLAB_WEB_DIR=/opt/ranlab/web \
    RANLAB_STATE_DIR=/var/lib/ranlab \
    RANLAB_NETD_SOCKET=/run/ranlab/netd.sock \
    PYTHONUNBUFFERED=1
EXPOSE 8080
HEALTHCHECK --interval=10s --timeout=3s --start-period=5s \
  CMD wget -q -O /dev/null http://127.0.0.1:8080/api/v1/health || exit 1
ENTRYPOINT ["ranlab-entrypoint"]
CMD ["serve", "--host", "0.0.0.0", "--port", "8080"]
