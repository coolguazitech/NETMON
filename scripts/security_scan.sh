#!/usr/bin/env bash
# =============================================================================
# 敏感資訊掃描 — commit / push / image 出門前的閘門
#
#   bash scripts/security_scan.sh tree            # 掃所有「可能被 commit」的檔案
#   bash scripts/security_scan.sh staged          # 掃已 staged 的內容（pre-commit）
#   bash scripts/security_scan.sh history [範圍]  # 掃 commit 歷史（預設 HEAD 全部）
#   bash scripts/security_scan.sh image <tag>     # 掃 image：平台 + 敏感字串 + CVE
#
# 兩層規則：
#   1. 通用規則（寫在本檔）：token / 私鑰 / 雲端金鑰等常見格式
#   2. 本機黑名單（不在 repo 內）：公司網域、community、舊 token 等
#      路徑：$NETMON_DENYLIST，預設 ~/.config/netmon/denylist.txt
#      每行一個 ERE（不分大小寫），# 開頭為註解。
#      黑名單不存在時直接失敗（fail closed），避免在新機器上無聲放行。
#
# 輸出只印「檔案:行號」，不印命中的內容，避免把機密寫進終端機或 CI log。
# =============================================================================
set -euo pipefail

DENYLIST="${NETMON_DENYLIST:-$HOME/.config/netmon/denylist.txt}"

# image 的 CVE 門檻（預設：任何等級、只要已有修補版就不放行；
# 基底映像裡還沒有修補版的擋不掉，設 CVE_IGNORE_UNFIXED=false 可以連那些一起擋）
CVE_SEVERITY="${CVE_SEVERITY:-UNKNOWN,LOW,MEDIUM,HIGH,CRITICAL}"
CVE_IGNORE_UNFIXED="${CVE_IGNORE_UNFIXED:-true}"
REQUIRED_PLATFORM="${REQUIRED_PLATFORM:-linux/amd64}"

GENERIC_RULES='(TOKEN|SECRET|PASSWORD|PASSWD|API_?KEY)[A-Za-z_]*["'"'"']?[[:space:]]*[=:][[:space:]]*["'"'"']?[A-Fa-f0-9]{32,}
Bearer[[:space:]]+[A-Za-z0-9._-]{32,}
-----BEGIN [A-Z ]*PRIVATE KEY-----
(ghp|gho|ghs|ghu)_[A-Za-z0-9]{30,}
github_pat_[A-Za-z0-9_]{30,}
dckr_pat_[A-Za-z0-9_-]{20,}
AKIA[0-9A-Z]{16}
xox[baprs]-[A-Za-z0-9-]{10,}'

red()   { printf '\033[31m%s\033[0m\n' "$*" >&2; }
green() { printf '\033[32m%s\033[0m\n' "$*"; }

TMP="$(mktemp -d)"
# Fail closed：只有走到最後明確設定 PASSED=1 才會回傳 0，
# 腳本中途因任何原因中斷（含 bash 自身錯誤）一律視為未通過。
PASSED=0
trap 'rc=$?; rm -rf "$TMP"; if [ "$PASSED" = 1 ]; then exit 0; elif [ "$rc" -ne 0 ]; then exit "$rc"; else exit 1; fi' EXIT

if [ ! -s "$DENYLIST" ]; then
    red "✗ 找不到本機黑名單：${DENYLIST}"
    red "  請建立該檔（每行一個 regex：公司網域、SNMP community、內部主機名關鍵字…）"
    red "  沒有黑名單就不掃，等於沒有閘門，所以這裡直接擋下。"
    exit 2
fi
# 檔案若是 CRLF 存的，每條規則尾巴會多一個 \r，變成永遠比不中
tr -d '\r' < "$DENYLIST" | grep -v -E '^[[:space:]]*(#|$)' > "$TMP/deny.pat" || true
if [ ! -s "$TMP/deny.pat" ]; then
    red "✗ 黑名單裡沒有任何規則（只有註解或空行）：${DENYLIST}"
    exit 2
fi
printf '%s\n' "$GENERIC_RULES" > "$TMP/generic.pat"
cat "$TMP/deny.pat" "$TMP/generic.pat" > "$TMP/all.pat"
# image layer 專用：只用黑名單，且要求命中處前面不是英數字。
# 理由：image 內有大量第三方檔案（base64 雜湊、二進位檔、加密函式庫的測試金鑰），
# 寬鬆比對會誤報；通用格式的 secret 在 image 由 trivy 負責。
# （KEY=值、--flag=值、名稱_值 這幾種寫法前面是符號，一樣要抓得到。）
sed -E 's/.*/(^|[^A-Za-z0-9])(&)/' "$TMP/deny.pat" > "$TMP/deny_img.pat"

# 規則本身寫壞（例如括號沒對齊）時 grep 會回 2；不先擋下來的話，
# 後面每一次比對都會「沒命中」，等於整個閘門無聲失效。
for pat in all.pat deny_img.pat; do
    rc=0; printf '' | grep -a -i -E -f "$TMP/$pat" >/dev/null 2>&1 || rc=$?
    if [ "$rc" -ge 2 ]; then
        red "✗ 規則檔有寫壞的 regex（${DENYLIST}），grep 無法使用，已擋下。"
        exit 2
    fi
done

# 用標記檔而非變數記錄命中：hit 可能在 pipe 的 subshell 內被呼叫，變數會遺失
hit() { : > "$TMP/found"; red "  ✗ $*"; }

# 掃 stdin，命中時印出 "<label>:<行號>"
scan_stdin() {
    local label="$1" lines rc=0
    grep -a -n -i -E -f "$TMP/all.pat" > "$TMP/match" || rc=$?
    [ "$rc" -ge 2 ] && { red "✗ grep 執行失敗（$label）"; exit 2; }
    lines="$(cut -d: -f1 "$TMP/match" | tr '\n' ',' | sed 's/,$//')"
    [ -n "$lines" ] && hit "$label:$lines"
    return 0
}

# 檔名本身也要掃（例如以設備名稱或 IP 命名的檔案）。$1 = 每行一個路徑的檔案
scan_names() {
    local rc=0 name
    grep -a -i -E -f "$TMP/all.pat" "$1" > "$TMP/names" || rc=$?
    [ "$rc" -ge 2 ] && { red "✗ grep 執行失敗（檔名）"; exit 2; }
    while IFS= read -r name; do
        hit "檔名含敏感字串（第 $(grep -n -x -F -- "$name" "$1" | head -1 | cut -d: -f1) 個檔案）"
    done < "$TMP/names"
    return 0
}

# 跑 git 並把結果存檔；git 失敗（不是 repo、權限問題…）就擋下，不能當成「沒有檔案」
git_to() {
    local out="$1"; shift
    if ! git "$@" > "$out" 2> "$TMP/git.err"; then
        red "✗ git ${1} 執行失敗，沒有東西可掃，已擋下。"
        exit 2
    fi
}

scan_tree() {
    echo "== 掃描工作目錄（tracked + 未被 ignore 的檔案）=="
    local f copy="$TMP/tree" n=0
    mkdir -p "$copy"
    git_to "$TMP/files0" ls-files -co --exclude-standard -z
    tr '\0' '\n' < "$TMP/files0" > "$TMP/files"
    scan_names "$TMP/files"
    while IFS= read -r -d '' f; do
        [ -f "$f" ] || continue
        n=$((n + 1))
        scan_stdin "$f" < "$f"
        # 另存一份只含「git 看得到的檔案」的副本給 trivy，
        # 這樣被 ignore 的本機檔案（.claude/、.env…）不會造成誤報
        mkdir -p "$copy/$(dirname "$f")" && cp "$f" "$copy/$f"
    done < "$TMP/files0"
    echo "   已檢查 $n 個檔案"
    [ "$n" -gt 0 ] || hit "一個檔案都沒掃到"

    if command -v trivy >/dev/null 2>&1; then
        echo "== Trivy secret scan =="
        if ! (cd "$copy" && trivy fs --scanners secret --exit-code 1 --quiet .); then
            hit "trivy 偵測到 secret（見上方輸出）"
        fi
    else
        hit "沒有安裝 trivy，secret 掃描沒跑（brew install trivy）"
    fi
}

scan_staged() {
    echo "== 掃描 staged 內容 =="
    local f
    git_to "$TMP/files0" diff --cached --name-only --diff-filter=ACMR -z
    tr '\0' '\n' < "$TMP/files0" > "$TMP/files"
    scan_names "$TMP/files"
    while IFS= read -r -d '' f; do
        git show ":$f" > "$TMP/staged" 2>/dev/null || { red "✗ 讀不到 staged 的 $f"; exit 2; }
        scan_stdin "$f (staged)" < "$TMP/staged"
    done < "$TMP/files0"
}

# $@ = git rev-list 的參數
scan_history() {
    echo "== 掃描 commit 歷史：${*} =="
    local c n=0 rc
    git_to "$TMP/commits" rev-list "$@"
    while IFS= read -r c; do
        n=$((n + 1))
        # 作者、訊息、檔名整段都掃；內容只略過「刪掉的行」（清掉敏感內容的 commit 要能過）。
        # 先寫成檔案再比對：用管線接 grep -q 時，前一個指令會被 SIGPIPE 中斷，
        # 在 pipefail 下會被當成「沒有命中」。
        {
            git show -s --format='%an <%ae>%n%cn <%ce>%n%B' --no-color "$c" \
                && git show --name-only --format= --no-color "$c" \
                && git show --patch --text --format= --no-color "$c" > "$TMP/patch"
        } > "$TMP/commit" || { red "✗ 讀不到 commit ${c:0:10}"; exit 2; }
        grep -a -v -E '^-' "$TMP/patch" >> "$TMP/commit" || true
        rc=0; grep -a -i -E -f "$TMP/all.pat" "$TMP/commit" > /dev/null || rc=$?
        if [ "$rc" -eq 0 ]; then
            hit "commit ${c:0:10} 含敏感內容"
        elif [ "$rc" -ge 2 ]; then
            red "✗ 比對 commit ${c:0:10} 時 grep 出錯"; exit 2
        fi
    done < "$TMP/commits"
    echo "   已檢查 $n 個 commit"
    [ "$n" -gt 0 ] || hit "一個 commit 都沒掃到"
}

scan_image() {
    local img="$1" plat
    command -v docker >/dev/null 2>&1 || { red "需要 docker"; exit 2; }
    # 沒有 strings 的話二進位檔會全部被當成「沒問題」：寧可不掃
    command -v strings >/dev/null 2>&1 || { red "需要 strings（binutils）"; exit 2; }

    echo "== 平台檢查 =="
    plat="$(docker image inspect -f '{{.Os}}/{{.Architecture}}' "$img")"
    if [ "$plat" != "$REQUIRED_PLATFORM" ]; then
        hit "平台是 ${plat}，必須是 ${REQUIRED_PLATFORM}"
    else
        echo "   $plat ✓"
    fi

    echo "== 敏感字串掃描（所有 layer，包含被後續 layer 刪除的檔案）=="
    docker save "$img" -o "$TMP/img.tar"
    mkdir "$TMP/img" && tar -xf "$TMP/img.tar" -C "$TMP/img"
    local blob i=0 layer
    while IFS= read -r blob; do
        # 設定檔 / manifest（JSON）：直接掃，可抓到寫進 ENV / LABEL / build arg 的機密
        if head -c 1 "$blob" | grep -q '[{[]'; then
            scan_stdin "image metadata $(basename "$blob" | cut -c1-12)" < "$blob"
            continue
        fi
        # 不是 tar 的小檔（舊格式的 VERSION、repositories…）：當文字掃
        if ! tar -tf "$blob" >/dev/null 2>&1; then
            scan_stdin "image file $(basename "$blob" | cut -c1-12)" < "$blob"
            continue
        fi
        i=$((i + 1)); layer="$TMP/layer$i"; mkdir "$layer"
        # 解不開的個別項目（裝置檔等）可以略過，但整層解不出東西不行
        tar -xf "$blob" -C "$layer" 2>/dev/null || true
        chmod -R u+rwX "$layer" 2>/dev/null || true
        # 這一層明明有檔案卻一個都沒解出來（例如磁碟滿了）：不能當成掃過了
        # （只看一般檔案：整層只有目錄、連結的不算）
        if [ -n "$(tar -tvf "$blob" 2>/dev/null | grep -m1 '^-' || true)" ] \
            && [ -z "$(find "$layer" -type f -print -quit)" ]; then
            hit "image layer $i 解不開，沒辦法掃"
        fi
        # 內容
        # 二進位檔（.so、執行檔、.pyc）只比對裡面連續 6 個字以上的可讀字串：
        # 很短的規則在亂數位元組裡會碰巧比中，那不是洩漏；寫進去的字串照樣抓得到。
        while IFS= read -r f; do
            if grep -I -q '' "$f" 2>/dev/null \
                || strings -a -n 6 "$f" | grep -a -i -E -f "$TMP/deny_img.pat" > /dev/null; then
                hit "image layer $i: /${f#"$layer"/}"
            fi
        done < <(grep -r -a -l -i -E -f "$TMP/deny_img.pat" "$layer" 2>/dev/null || true)
        # 檔名
        while IFS= read -r f; do
            hit "image layer $i 的檔名: 第 ${f%%:*} 個"
        done < <(tar -tf "$blob" | grep -a -n -i -E -f "$TMP/deny_img.pat" || true)
        rm -rf "$layer"
    done < <(find "$TMP/img" -type f ! -name 'oci-layout' ! -name 'index.json' ! -name 'manifest.json'; \
             find "$TMP/img" -type f -name 'manifest.json')
    rm -rf "$TMP/img" "$TMP/img.tar"
    echo "   已檢查 $i 個 layer"
    [ "$i" -gt 0 ] || hit "一個 layer 都沒掃到"

    # 只擋有修補版的時候，還沒有修補版的嚴重漏洞至少要讓人看到數量
    if [ "$CVE_IGNORE_UNFIXED" = "true" ] && command -v trivy >/dev/null 2>&1; then
        echo "== 還沒有修補版的 HIGH / CRITICAL（只提醒，不擋）=="
        trivy image --scanners vuln --severity HIGH,CRITICAL --quiet "$img" 2>/dev/null \
            | grep -E '^Total:' | sed 's/^/   /' || true
    fi

    echo "== Trivy：CVE（${CVE_SEVERITY}）+ secret =="
    local args=(image --scanners vuln,secret --severity "$CVE_SEVERITY" --exit-code 1)
    [ "$CVE_IGNORE_UNFIXED" = "true" ] && args+=(--ignore-unfixed)
    if command -v trivy >/dev/null 2>&1; then
        trivy "${args[@]}" "$img" || hit "trivy：image 有 CVE 或 secret（見上方報告）"
    else
        docker run --rm -v /var/run/docker.sock:/var/run/docker.sock \
            aquasec/trivy:latest "${args[@]}" "$img" \
            || hit "trivy：image 有 CVE 或 secret（見上方報告）"
    fi
}

MODE="${1:-tree}"
case "$MODE" in
    tree)    scan_tree ;;
    staged)  scan_staged ;;
    history) shift; if [ $# -eq 0 ]; then scan_history HEAD; else scan_history "$@"; fi ;;
    image)   [ $# -ge 2 ] || { red "用法：$0 image <tag>"; exit 2; }; scan_image "$2" ;;
    *)       red "未知模式：${MODE}（tree | staged | history | image）"; exit 2 ;;
esac

if [ -e "$TMP/found" ]; then
    red ""
    red "✗ 掃描未通過，已擋下。請把上面列出的位置改成佔位字串後再試。"
    exit 1
fi
PASSED=1
green "✓ 掃描通過"
