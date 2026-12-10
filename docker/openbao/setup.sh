#!/bin/sh
# One-time OpenBao configuration for Image Inspector (docs/OPENBAO_FA.md).
# Runs inside the openbao container. The root token is read from standard input (never
# from an argument, a file or the environment of another process) and is not printed.
#
#   configure       enable Transit at transit/ and write the two policies
#   token ROLE      create a periodic, orphan token for ROLE (keyholder | reaper); prints
#                   only the token, for redirection into a 0400 secret file on the host
#   revoke-root     revoke the root token read from standard input
#   check ROLE      read a token for ROLE from standard input and show its policies
#   renew           read a token from standard input and renew it (another 30 days)
#   mark-deletable  administrator: mark every `ii-e-` key deletable (root token on standard
#                   input). For keys the reaper reports as `failed`; deletion still
#                   follows the time fixed in each name.
#   new-root        recovery: read unseal shares (one per line) from standard input and
#                   print a new root token. Uses OpenBao's unauthenticated root
#                   generation, enabled only on the container's own loopback listener.
set -eu
umask 077
export BAO_ADDR="${BAO_ADDR:-unix:///openbao/run/openbao.sock}"
POLICIES=/openbao/setup/policies
TOKEN_PERIOD="720h"

# Raw HTTP to the loopback listener (busybox nc): bodies never appear in a command line.
# The input stays open a few seconds: a half-closed connection makes OpenBao cancel a
# request still in progress (it answers "context canceled"); nc ends when OpenBao closes.
http() {
    body="${3:-}"
    {
        printf '%s /v1/%s HTTP/1.0\r\nHost: 127.0.0.1\r\nContent-Type: application/json\r\nContent-Length: %s\r\n\r\n%s' \
            "$1" "$2" "${#body}" "$body"
        sleep 5
    } | nc 127.0.0.1 8200 | sed '1,/^\r*$/d'
}

json_field() {
    sed -n "s/.*\"$1\":\"\{0,1\}\([^\",}]*\).*/\1/p"
}

# Root-token decoding as OpenBao does it: unpadded base64 of (token XOR otp). Done here
# because the CLI's decoder asks the server first, through the disabled endpoint.
decode_root() {
    enc="$1"
    while [ $((${#enc} % 4)) -ne 0 ]; do enc="$enc="; done
    raw=$(printf '%s' "$enc" | base64 -d | od -An -v -tu1)
    set -- $(printf '%s' "$2" | od -An -v -tu1)
    for x in $raw; do
        printf "\\$(printf '%03o' $((x ^ $1)))"
        shift
    done
}

read_token() {
    IFS= read -r BAO_TOKEN || true
    if [ -z "${BAO_TOKEN:-}" ]; then
        echo "no token on standard input" >&2
        exit 2
    fi
    export BAO_TOKEN
}

case "${1:-}" in
configure)
    read_token
    if ! bao secrets list -format=json | grep -q '"transit/"'; then
        bao secrets enable -path=transit transit >/dev/null
    fi
    bao policy write ii-keyholder "$POLICIES/ii-keyholder.hcl" >/dev/null
    bao policy write ii-reaper "$POLICIES/ii-reaper.hcl" >/dev/null
    echo "transit enabled; policies ii-keyholder and ii-reaper written" >&2
    ;;
token)
    role="${2:-}"
    case "$role" in
    keyholder | reaper) ;;
    *)
        echo "usage: setup.sh token keyholder|reaper" >&2
        exit 2
        ;;
    esac
    read_token
    bao token create -orphan -no-default-policy -policy="ii-$role" \
        -period="$TOKEN_PERIOD" -display-name="ii-$role" -field=token
    ;;
revoke-root)
    read_token
    bao token revoke -self >/dev/null
    echo "root token revoked" >&2
    ;;
check)
    read_token
    for field in display_name policies period orphan; do
        printf '%s: %s\n' "$field" "$(bao token lookup -field="$field")" >&2
    done
    ;;
mark-deletable)
    read_token
    n=0
    for key in $(bao list -format=json transit/keys | tr -d '[]", '); do
        case "$key" in
        ii-e-*)
            bao write "transit/keys/$key/config" deletion_allowed=true >/dev/null
            n=$((n + 1))
            ;;
        esac
    done
    echo "$n ii-e- keys marked deletable" >&2
    ;;
renew)
    read_token
    bao token renew >/dev/null
    printf 'renewed; valid for %s seconds\n' "$(bao token lookup -field=ttl)" >&2
    ;;
new-root)
    http DELETE sys/generate-root/attempt >/dev/null # a stale attempt, if any
    # The CLI's own root generation uses an endpoint that stays disabled; the OTP is made
    # here instead: base62, of the length the server asks for.
    length=$(http GET sys/generate-root/attempt | json_field otp_length)
    otp=$(LC_ALL=C tr -dc 'A-Za-z0-9' </dev/urandom | head -c "${length:-26}")
    nonce=$(http PUT sys/generate-root/attempt "{\"otp\":\"$otp\"}" | json_field nonce)
    if [ -z "$nonce" ]; then
        echo "root generation could not start (is OpenBao unsealed?)" >&2
        exit 1
    fi
    encoded=""
    while IFS= read -r share; do
        [ -n "$share" ] || continue
        reply=$(http PUT sys/generate-root/update "{\"key\":\"$share\",\"nonce\":\"$nonce\"}")
        encoded=$(printf '%s' "$reply" | json_field encoded_token)
        [ -z "$encoded" ] || break
    done
    share=""
    if [ -z "$encoded" ]; then
        http DELETE sys/generate-root/attempt >/dev/null
        echo "not enough valid unseal shares; attempt cancelled" >&2
        exit 1
    fi
    decode_root "$encoded" "$otp"
    echo "new root token generated; revoke it when done (revoke-root)" >&2
    ;;
*)
    echo "usage: setup.sh configure|token ROLE|check ROLE|renew|mark-deletable|revoke-root|new-root" >&2
    exit 2
    ;;
esac
