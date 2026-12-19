#!/bin/sh
# Azure 100 Console — Linux bootstrap. The installer and source use the same revision.
set -eu
PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin
export PATH
repo=shinkumiyo/azure-100-console
rev=82ba704e29bf4b2a04e2cc60288973ce54807703
checksum=99b3c5cfd29eed660947d41d9029169a95a3efff7551af90e948dd34e0f37863

fail() { printf '%s\n' "$*" >&2; exit 1; }
has() { command -v "$1" >/dev/null 2>&1; }

native() {
    has bash || fail 'Bash is required for native installation. Try sh setup.sh docker.'
    has sha256sum || fail 'Install coreutils to verify the installer.'
    dir=$(mktemp -d /tmp/az100.XXXXXXXX)
    trap 'rm -f "$dir/install.sh"; rmdir "$dir"' EXIT
    url="https://raw.githubusercontent.com/$repo/$rev/install.sh"
    if has curl; then
        curl -fsSL --proto '=https' "$url" -o "$dir/install.sh"
    else
        wget -O "$dir/install.sh" "$url"
    fi
    (cd "$dir" && printf '%s  install.sh\n' "$checksum" | sha256sum -c -) || fail 'Installer checksum mismatch'
    bash "$dir/install.sh" 1 "$repo" "$rev"
}

container() {
    name=azure-100-console
    data=/var/lib/azure-100-console
    image="az100-local:$rev"
    [ ! -e "$data" ] && [ ! -L "$data" ] || fail "Existing data: $data. Refusing to overwrite."
    if ! has docker && has apk && has rc-service; then
        (umask 022; apk add --no-cache docker ca-certificates)
        rc-update add docker default
        rc-service docker start
    fi
    has docker || fail 'Docker Engine is required on this host. Start a local Docker daemon, then retry.'
    export DOCKER_HOST=unix:///var/run/docker.sock
    unset DOCKER_CONTEXT
    docker info >/dev/null || fail 'Cannot reach local Docker Engine.'
    if docker container inspect "$name" >/dev/null 2>&1; then fail 'Container already exists.'; fi
    docker build -t "$image" "https://github.com/$repo.git#$rev"
    docker run --rm --network host "$image" python -c 'import socket; socket.socket().bind(("127.0.0.1",7777))' || fail 'Port 7777 unavailable.'
    entry=$(docker run --rm --network none "$image" python -c 'import secrets;print(secrets.token_urlsafe(32))')
    [ "${#entry}" -eq 43 ] || fail 'Failed to create private URL.'
    mkdir -m 700 "$data"
    mkdir -m 700 "$data/state"
    printf '%s\n' "AZURE_MANAGER_ENTRY=$entry" AZURE_MANAGER_REQUIRE_ENTRY=true AZURE_MANAGER_SECURE_COOKIE=false AZURE_MANAGER_TRUST_PROXY=false > "$data/panel.env"
    docker run --rm --network none --log-driver none --env-file "$data/panel.env" \
        -v "$data/state:/root/azure:Z" "$image" sh -c 'umask 077; exec flask --app app bootstrap-admin'
    docker run -d --name "$name" --restart unless-stopped --network host \
        --env-file "$data/panel.env" -v "$data/state:/root/azure:Z" "$image" \
        gunicorn --bind 127.0.0.1:7777 --workers 1 --threads 6 --timeout 180 --graceful-timeout 150 --umask 0o077 app:app
    tries=0
    until docker exec "$name" python -c 'import http.client as h; c=h.HTTPConnection("127.0.0.1",7777,timeout=2); c.request("GET","/"); r=c.getresponse(); exit(0 if r.status==404 and r.getheader("X-Console-Entry")=="required" else 1)' 2>/dev/null; do
        tries=$((tries+1))
        [ "$tries" -lt 25 ] || fail "Check docker logs $name"
        sleep 1
    done
    printf 'SSH: ssh -N -L 127.0.0.1:7777:127.0.0.1:7777 user@server\nhttp://127.0.0.1:7777/%s\n' "$entry"
}

main() {
    [ "$(uname -s)" = Linux ] || fail 'Linux required.'
    if [ "$(id -u)" != 0 ]; then
        [ -f "$0" ] && has sudo || fail 'Run as root or use sudo sh setup.sh.'
        exec sudo sh "$0" "$@"
    fi
    [ ! -e /etc/azure-manager.env ] && [ ! -e /var/lib/azure-100-console ] || fail 'Existing installation detected. Refusing to overwrite.'
    umask 077
    case "${1:-auto}" in
        auto)
            if [ -d /run/systemd/system ] && { has apt-get || has dnf || has zypper || has pacman; }; then
                native
            else
                container
            fi ;;
        docker) container ;;
        *) fail 'Usage: sh setup.sh [docker]' ;;
    esac
}

# Keep interactive Caddy prompts available when the script arrives over a pipe.
if [ -t 0 ]; then
    main "$@"
elif ( : </dev/tty ) 2>/dev/null; then
    main "$@" </dev/tty
else
    main "$@" </dev/null
fi
