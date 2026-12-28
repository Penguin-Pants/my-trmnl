#!/usr/bin/env bash
# Runs on the home server. Installs the newest merged version from GitHub.
# Settings, photos and tests are on the Docker volume, which this script never removes.
#   update.sh              update now
#   update.sh --allow-key  read a public SSH key from stdin; that key can only start an update
set -euo pipefail

SOURCE=https://codeload.github.com/Penguin-Pants/my-trmnl/tar.gz/refs/heads/main
STATE=http://127.0.0.1:8080/state  # unlike the page itself, this reads the database

allow_key() {
  local key line file=~/.ssh/authorized_keys
  read -r key || [ -n "$key" ]
  key=${key%$'\r'}  # Windows line end
  case $key in
    ssh-ed25519\ * | ssh-rsa\ * | ecdsa-*\ *) ;;
    *) echo "This is not a public SSH key." >&2; return 1 ;;
  esac
  line="command=\"bash '$PWD/update.sh'\",restrict $key"
  mkdir -p ~/.ssh
  chmod 700 ~/.ssh
  touch "$file"
  chmod 600 "$file"
  grep -qxF -- "$line" "$file" && return
  # an existing last line without a line end would swallow the new key
  [ -z "$(tail -c 1 "$file")" ] || echo >> "$file"
  printf '%s\n' "$line" >> "$file"
}

volume() {  # the name of the volume that holds the data
  local id
  id=$(docker compose ps -aq trmnl) || return 0
  [ -z "$id" ] || docker inspect -f '{{range .Mounts}}{{if eq .Destination "/data"}}{{.Name}}{{end}}{{end}}' "$id"
}

answers() {
  for _ in {1..30}; do
    curl -fs -o /dev/null --max-time 5 "$STATE" && return
    sleep 1
  done
  return 1
}

put_back() {  # the files from before the update
  local file
  cp -r --remove-destination "$1"/old/* . 2> /dev/null || true
  for file in "$1"/new/*; do  # only what this update added: Docker could still use it
    file=${file##*/}
    [ -e "$1/old/$file" ] || rm -rf -- "./$file"
  done
}

update() {
  local work before
  exec 9> .update.lock
  flock -n 9 || { echo "An update is already running." >&2; return 1; }
  work=$(mktemp -d)
  # shellcheck disable=SC2064  # $work is local, so expand it now
  trap "rm -rf '$work'" EXIT

  echo "1/3 Downloading the newest version..."
  curl -fsSL --retry 3 -o "$work/new.tar.gz" "$SOURCE"
  mkdir "$work/new" "$work/old"
  tar -xzf "$work/new.tar.gz" -C "$work/new" --strip-components=2 --wildcards '*/server/*'
  for file in Dockerfile compose.yaml server.py update.sh; do
    [ -s "$work/new/$file" ] || { echo "The download is not complete. Nothing changed." >&2; return 1; }
  done

  echo "2/3 Building and restarting..."
  before=$(volume)
  for file in "$work"/new/*; do
    file=${file##*/}
    [ ! -e "$file" ] || cp -rp "$file" "$work/old/"
  done
  # --remove-destination: bash still reads the old update.sh while the new one is put in place
  if ! cp -r --remove-destination "$work"/new/* .; then
    put_back "$work"
    echo "UPDATE FAILED. The new files could not be copied, so nothing changed on the running server." >&2
    return 1
  fi

  if ! docker compose build --quiet; then
    put_back "$work"
    echo "UPDATE FAILED. The build did not work, so nothing changed on the running server." >&2
    return 1
  fi
  if docker compose up -d && answers && { [ -z "$before" ] || [ "$(volume)" = "$before" ]; }; then
    echo "3/3 Done. The new version is running."
    return
  fi

  echo "The new version did not start. Its last messages:" >&2
  docker compose logs --tail 20 trmnl >&2 || true
  echo "Going back to the version from before..." >&2
  put_back "$work"
  if docker compose up -d --build && answers; then
    echo "UPDATE FAILED. The version from before is running again. Your data is safe." >&2
  else
    echo "UPDATE FAILED, and the version from before did not start. Your data is still on the volume." >&2
  fi
  return 1
}

main() {
  cd "$(dirname "$(readlink -f "$0")")"
  case ${1-} in
    --allow-key) allow_key ;;
    "") update ;;
    *) echo "Usage: update.sh [--allow-key]" >&2; return 2 ;;
  esac
}

main "$@"
exit
