#!/usr/bin/env bash
set -euo pipefail

if [[ $# -ne 1 || -z $1 ]]; then
  echo "usage: $0 <output-png-path>" >&2
  exit 1
fi

out_path=$1
if [[ -d $out_path || $out_path == */ ]]; then
  echo "output path must be a file, not a directory: $out_path" >&2
  exit 1
fi

stream_url=${STREAM_URL:-https://100.90.26.11:2001}
stream_url=${stream_url%/}
login_file=${STREAM_LOGIN_FILE:-$HOME/.config/remarkable/stream.env}

for bin in curl jq magick mktemp wc dirname mkdir mv rm tr; do
  if ! command -v "$bin" >/dev/null 2>&1; then
    echo "missing required tool: $bin" >&2
    exit 1
  fi
done

if [[ ! -r $login_file ]]; then
  echo "login file unreadable or missing: $login_file" >&2
  exit 1
fi

login_payload=$(
  jq -Rs '
    split("\n")
    | map(sub("\r$"; ""))
    | {
        username: (map(select(startswith("RK_SERVER_USERNAME=")) | sub("^RK_SERVER_USERNAME="; ""))[0] // ""),
        password: (map(select(startswith("RK_SERVER_PASSWORD=")) | sub("^RK_SERVER_PASSWORD="; ""))[0] // "")
      }
    | if .username == "" or .password == "" then error("missing credentials") else . end
  ' < "$login_file" 2>/dev/null
) || {
  echo "login file missing RK_SERVER_USERNAME or RK_SERVER_PASSWORD: $login_file" >&2
  exit 1
}

login_resp=$(
  builtin printf '%s' "$login_payload" |
    curl -skS --fail --max-time 10 \
      -X POST \
      -H 'Content-Type: application/json' \
      --data-binary @- \
      "${stream_url}/login"
) || {
  echo "stream login failed at ${stream_url}/login" >&2
  exit 1
}

token=$(builtin printf '%s' "$login_resp" | jq -r '.token // empty' 2>/dev/null) || token=
if [[ -z $token ]]; then
  echo "stream login returned no token" >&2
  exit 1
fi
if [[ $token == *$'\n'* || $token == *$'\r'* || $token == *'"'* || $token == *$'\\'* ]]; then
  echo "stream login returned an invalid token format" >&2
  exit 1
fi

out_dir=$(dirname "$out_path")
mkdir -p "$out_dir"
tmp_file=$(mktemp "${out_dir}/.capture-screenshot.XXXXXX")
cleanup() {
  if [[ -n ${tmp_file:-} && -e $tmp_file ]]; then
    rm -f "$tmp_file"
  fi
}
trap cleanup EXIT

if ! builtin printf 'header = "Authorization: Bearer %s"\n' "$token" |
  curl -skS --fail --max-time 25 -K - -o "$tmp_file" "${stream_url}/screenshot"; then
  echo "screenshot fetch failed at ${stream_url}/screenshot" >&2
  exit 1
fi

if [[ ! -s $tmp_file ]]; then
  echo "screenshot response was empty" >&2
  exit 1
fi

if ! magick "png:${tmp_file}" null: >/dev/null 2>&1; then
  echo "screenshot response is not a valid decodable PNG" >&2
  exit 1
fi

bytes=$(wc -c < "$tmp_file" | tr -d ' ')
mv -f "$tmp_file" "$out_path"
tmp_file=

printf '%s (%s bytes)\n' "$out_path" "$bytes"
