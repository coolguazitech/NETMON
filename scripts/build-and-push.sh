#!/usr/bin/env bash
# =============================================================================
# 一鍵：原始碼掃描 → Build (linux/amd64) → Image 掃描 → Push
#
#   DOCKERHUB_USER=<帳號> bash scripts/build-and-push.sh v0.1.0             # app
#   DOCKERHUB_USER=<帳號> TARGET=db bash scripts/build-and-push.sh 10.11    # 資料庫
#
# 任何一關沒過都不會 push：
#   1. 原始碼不得含敏感字串（scripts/security_scan.sh tree）
#   2. Image 必須是 linux/amd64
#   3. Image 所有 layer 不得含敏感字串
#   4. Image 不得有 CVE / secret（門檻見下方環境變數）
#
# 環境變數：
#   DOCKERHUB_USER       必填
#   TARGET               app（預設）或 db
#   IMAGE_NAME           預設 netmon-base；TARGET=db 時預設 netmon-mariadb
#   CVE_SEVERITY         預設全部等級（UNKNOWN,LOW,MEDIUM,HIGH,CRITICAL）
#   CVE_IGNORE_UNFIXED   預設 true：只擋「已有修補版」的 CVE；設 false 連還沒有修補版的也擋
#   PUSH_LATEST          預設 false
# =============================================================================
set -euo pipefail
cd "$(dirname "$0")/.."

VERSION="${1:?用法：DOCKERHUB_USER=<帳號> bash scripts/build-and-push.sh <版本，例如 v0.1.0>}"
DOCKERHUB_USER="${DOCKERHUB_USER:?請設定 DOCKERHUB_USER}"
TARGET="${TARGET:-app}"
case "$TARGET" in
    app) DOCKERFILE=docker/base/Dockerfile;    IMAGE_NAME="${IMAGE_NAME:-netmon-base}" ;;
    db)  DOCKERFILE=docker/mariadb/Dockerfile; IMAGE_NAME="${IMAGE_NAME:-netmon-mariadb}" ;;
    *)   echo "TARGET 只能是 app 或 db" >&2; exit 2 ;;
esac
FULL_TAG="${DOCKERHUB_USER}/${IMAGE_NAME}:${VERSION}"

echo "=== Step 1/4: 原始碼敏感資訊掃描 ==="
bash scripts/security_scan.sh tree

echo ""
echo "=== Step 2/4: Build ${FULL_TAG} (linux/amd64) ==="
# NO_CACHE=1：不用舊的 layer。系統套件出了修補版、掃描卻還掃到舊版時用
docker buildx build --platform linux/amd64 --pull ${NO_CACHE:+--no-cache} \
    -f "${DOCKERFILE}" \
    --build-arg "APP_VERSION=${VERSION}" \
    -t "${FULL_TAG}" \
    --load .

echo ""
echo "=== Step 3/4: Image 掃描（平台 + 敏感字串 + CVE）==="
REPORT_FILE="trivy-report-${TARGET}-${VERSION}.txt"
set +e
bash scripts/security_scan.sh image "${FULL_TAG}" 2>&1 | tee "${REPORT_FILE}"
SCAN_RC=${PIPESTATUS[0]}
set -e
echo "報告已存：${REPORT_FILE}"
if [ "${SCAN_RC}" -ne 0 ]; then
    echo "✗ Image 掃描未通過，不會 push。" >&2
    exit "${SCAN_RC}"
fi

echo ""
echo "=== Step 4/4: Push ==="
docker push "${FULL_TAG}"
if [ "${PUSH_LATEST:-false}" = "true" ]; then
    docker tag "${FULL_TAG}" "${DOCKERHUB_USER}/${IMAGE_NAME}:latest"
    docker push "${DOCKERHUB_USER}/${IMAGE_NAME}:latest"
fi

echo ""
echo "DONE — Pushed: ${FULL_TAG}"
