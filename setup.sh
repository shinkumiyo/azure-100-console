#!/bin/sh
# Azure 100 Console — Linux bootstrap. The installer and source use the same revision.
set -eu
PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin
export PATH
repo=shinkumiyo/azure-100-console
rev=0b736d27fc692430e9edacd63e68a39eeebf4a27
checksum=6cbbac9d1c0db51993506e982d4298b500b7f727a9b9fcd3ea607d5adaa48e58

fail() { printf '%s\n' "$*" >&2; exit 1; }
has() { command -v "$1" >/dev/null 2>&1; }

native() {
    has bash || fail 'Bash is required for native installation. Try sh setup.sh docker.'
    has sha256sum || fail 'Install coreutils to verify the installer.'
    if [ -n "${source_dir:-}" ]; then
        AZ100_LOCAL_REV="$rev" bash "$source_dir/install.sh" "${1:-1}"
        return
    fi
    dir=$(mktemp -d /tmp/az100.XXXXXXXX)
    trap 'rm -f "$dir/install.sh"; rmdir "$dir"' EXIT
    url="https://raw.githubusercontent.com/$repo/$rev/install.sh"
    if has curl; then
        curl -fsSL --proto '=https' "$url" -o "$dir/install.sh"
    else
        wget -O "$dir/install.sh" "$url"
    fi
    (cd "$dir" && printf '%s  install.sh\n' "$checksum" | sha256sum -c -) || fail 'Installer checksum mismatch'
    bash "$dir/install.sh" "${1:-1}" "$repo" "$rev"
}

docker_packages() {
    if has docker && has git && has curl && has python3 && has ss; then return; fi
    set -- ca-certificates git python3
    has curl || set -- "$@" curl
    if has apt-get; then
        has ss || set -- "$@" iproute2
        has docker || set -- "$@" docker.io
        apt-get update
        DEBIAN_FRONTEND=noninteractive apt-get install -y --no-remove "$@"
    elif has apk; then
        has ss || set -- "$@" iproute2
        has docker || set -- "$@" docker
        apk add --no-cache "$@"
    elif has dnf; then
        has ss || set -- "$@" iproute
        if ! has docker; then
            if dnf -q list --available docker-ce >/dev/null 2>&1; then
                set -- "$@" docker-ce docker-ce-cli containerd.io docker-buildx-plugin
            else
                set -- "$@" moby-engine
            fi
        fi
        dnf install -y "$@"
    elif has zypper; then
        has ss || set -- "$@" iproute2
        has docker || set -- "$@" docker
        zypper --non-interactive install "$@"
    elif has pacman; then
        set -- ca-certificates git curl python iproute2
        has docker || set -- "$@" docker
        pacman -S --needed --noconfirm "$@"
    else
        fail 'Install Docker Engine, Git, curl and Python 3, then retry.'
    fi
}

container() {
    unset DOCKER_CONTEXT DOCKER_TLS_VERIFY DOCKER_CERT_PATH
    export DOCKER_HOST=unix:///var/run/docker.sock
    (umask 022; docker_packages)
    has docker || fail 'Docker Engine is missing from the configured repositories.'
    if ! docker info >/dev/null 2>&1; then
        if [ -d /run/systemd/system ]; then
            systemctl enable --now docker
        elif has rc-service && has rc-update; then
            rc-update add docker default
            rc-service docker start
        else
            fail 'Start the local Docker daemon before installing.'
        fi
    fi
    docker info >/dev/null || fail 'Cannot reach local Docker Engine.'
    python3 -Ic 'import sys;sys.exit(sys.version_info < (3,8))' || fail 'Docker host management requires Python 3.8 or later.'
    if [ -n "${source_dir:-}" ]; then
        python3 -I "$source_dir/deploy/docker_manager.py" "${1:-install}" "$rev"
        return
    fi
    checkout=$(mktemp -d /tmp/az100-docker.XXXXXXXX)
    trap 'case "$checkout" in /tmp/az100-docker.????????) rm -rf -- "$checkout";; esac' EXIT
    git init -q "$checkout"
    git -C "$checkout" fetch --depth 1 "https://github.com/$repo.git" "$rev"
    [ "$(git -C "$checkout" rev-parse FETCH_HEAD)" = "$rev" ] || fail 'Commit verification failed.'
    git -C "$checkout" checkout -q --detach FETCH_HEAD
    python3 -I "$checkout/deploy/docker_manager.py" "${1:-install}" "$rev"
}

main() {
    [ "$(uname -s)" = Linux ] || fail 'Linux required.'
    if [ "$(id -u)" != 0 ]; then
        [ -f "$0" ] && has sudo || fail 'Run as root or use sudo sh setup.sh.'
        exec sudo sh "$0" "$@"
    fi
    source_dir=
    if [ "${1:-}" = local ]; then
        shift
        source_dir=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd -P)
        [ -f "$source_dir/deploy/console.py" ] && [ -f "$source_dir/azure/app.py" ] ||
            fail '请在完整的项目目录运行。Extract the complete source archive first.'
        (cd "$source_dir" && printf '%s  install.sh\n' "$checksum" | sha256sum -c -) ||
            fail '安装文件校验失败，请重新下载 main 分支的完整压缩包。'
        echo "使用本地安装包 · $(printf '%.10s' "$rev")"
    fi
    if [ "${1:-}" = upgrade ]; then
        umask 077
        if [ -f /etc/azure-manager.env ]; then
            native 2
        elif [ -f /var/lib/azure-100-console/panel.env ]; then
            container upgrade
        else
            fail 'No existing Azure 100 Console installation found.'
        fi
        return
    fi
    [ ! -e /etc/azure-manager.env ] || fail 'Existing installation detected. Refusing to overwrite.'
    if [ -e /var/lib/azure-100-console ] && [ "${1:-auto}" != docker ]; then fail 'Existing Docker data. Use az or sh setup.sh docker.'; fi
    umask 077
    case "${1:-auto}" in
        auto)
            if [ -d /run/systemd/system ] && { has apt-get || has dnf || has zypper || has pacman; }; then
                native
            else
                container
            fi ;;
        docker) container ;;
        *) fail 'Usage: sh setup.sh [local] [docker|upgrade]' ;;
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
