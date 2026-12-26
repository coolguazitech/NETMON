# =============================================================================
# MariaDB 10.11，gosu 用新版 Go 與新版相依套件重建
# 官方映像內附的 gosu 是用舊版 Go 編的，會被 CVE 掃描標出來。
# 掃描再度標出 Go stdlib 時，把下面的 Go 版本往上調即可。
# =============================================================================

# Stage 1: 重建 gosu
FROM golang:1.27.5-bookworm AS gosu-builder

ARG GOSU_VERSION=1.19

RUN set -eux; \
    git clone --branch "${GOSU_VERSION}" --depth 1 \
      https://github.com/tianon/gosu.git /build/gosu; \
    cd /build/gosu; \
    go get -u ./...; \
    go mod tidy; \
    CGO_ENABLED=0 GOARCH=amd64 GOOS=linux \
      go build -v -trimpath -ldflags '-d -w -s' -o /usr/local/bin/gosu .; \
    /usr/local/bin/gosu --version

# Stage 2: Drop-in replace gosu in MariaDB
FROM mariadb:10.11

COPY --from=gosu-builder /usr/local/bin/gosu /usr/local/bin/gosu
RUN chmod +x /usr/local/bin/gosu && gosu nobody true

# 基底映像裡的系統套件可能落後於已釋出的安全修補：建置時補到最新
RUN set -eux; \
    apt-get update; \
    DEBIAN_FRONTEND=noninteractive apt-get upgrade -y --no-install-recommends; \
    apt-get clean; \
    rm -rf /var/lib/apt/lists/*
