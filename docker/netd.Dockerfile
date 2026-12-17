# ranlab-netd: the privileged fabric daemon, as an unprivileged user with file
# capabilities.
#   docker build -f docker/netd.Dockerfile --build-arg RANLAB_VERSION=0.1.0 -t ranlab-netd .
ARG BASE=alpine:3.20

FROM ${BASE} AS build
RUN apk add --no-cache g++ cmake samurai linux-headers
WORKDIR /src
COPY netd/ netd/
ARG RANLAB_VERSION=dev
RUN cmake -S netd -B /build -G Ninja -DCMAKE_BUILD_TYPE=Release -DRANLAB_TESTS=OFF \
          -DRANLAB_VERSION="${RANLAB_VERSION}" \
 && cmake --build /build --target ranlab-netd \
 && strip /build/ranlab-netd

# The unit tests, built with this C library (musl, not the dev host's glibc).
# Only on request: docker build -f docker/netd.Dockerfile --target test .
FROM build AS test
RUN cmake -S netd -B /build-test -G Ninja -DCMAKE_BUILD_TYPE=Release -DRANLAB_TESTS=ON \
 && cmake --build /build-test --target netd_tests \
 && /build-test/netd_tests --gtest_brief=1

FROM ${BASE}
RUN apk add --no-cache libstdc++ libcap-utils \
 && addgroup -S -g 10001 ranlab \
 && adduser -S -D -H -u 10001 -G ranlab -s /sbin/nologin ranlab \
 && install -d -o ranlab -g ranlab -m 0750 /run/ranlab
COPY --from=build /build/ranlab-netd /usr/local/bin/ranlab-netd
# The capabilities live on the file (an xattr, security.capability). They are set
# here, in the final stage, so the image doesn't depend on a builder carrying
# xattrs across COPY --from (BuildKit does; not every builder does). On exec the
# kernel grants them to the unprivileged user below, provided all of them are in
# the container's bounding set (compose's cap_add); if not, exec fails with EPERM.
RUN setcap cap_net_admin,cap_sys_admin,cap_sys_ptrace,cap_net_raw+ep /usr/local/bin/ranlab-netd
USER ranlab
VOLUME /run/ranlab
ENTRYPOINT ["ranlab-netd"]
CMD ["--socket", "/run/ranlab/netd.sock"]
