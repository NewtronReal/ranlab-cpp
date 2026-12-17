# Builds a static ranlab-init with musl, independent of the host's C library.
#   docker build -f init/Dockerfile --output build/init-static init
# The final stage is empty except for the binary, so --output exports just it.
FROM alpine:3.20 AS build
RUN apk add --no-cache gcc musl-dev
COPY ranlab-init.c /src/
RUN gcc -std=c11 -Os -static -Wall -Wextra -Wpedantic -Wshadow -Wconversion -Werror \
        -o /ranlab-init /src/ranlab-init.c \
 && strip /ranlab-init

FROM scratch
COPY --from=build /ranlab-init /ranlab-init
