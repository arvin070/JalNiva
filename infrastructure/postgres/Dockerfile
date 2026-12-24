# PostGIS 16 / 3.4 plus pgvector (M34 retrieval). pgvector is built from its official
# source release; the JIT bitcode is skipped (with_llvm=no) so no LLVM toolchain is needed.
FROM postgis/postgis:16-3.4-alpine
ARG PGVECTOR_VERSION=v0.8.0
RUN apk add --no-cache --virtual .pgvector-build git build-base \
 && git clone --branch "${PGVECTOR_VERSION}" --depth 1 https://github.com/pgvector/pgvector.git /tmp/pgvector \
 && cd /tmp/pgvector && make with_llvm=no && make with_llvm=no install \
 && cd / && rm -rf /tmp/pgvector && apk del .pgvector-build
