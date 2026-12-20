#!/usr/bin/env bash
# Run as root. Only install a reviewed local tree or a pinned GitHub commit.
set -Eeuo pipefail
umask 077
export PATH=/usr/sbin:/usr/bin:/sbin:/bin
[[ $EUID == 0 ]] || { echo '请使用 root 运行'; exit 1; }
root=/opt/azure-manager
data=/var/lib/azure-manager
conf=/etc/azure-manager.env
unit=azure-manager.service
src=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
die() { echo "$*" >&2; exit 1; }
require_install() { [[ -f $conf && -x $root/.venv/bin/flask ]] || die '请先安装'; }
load_config() {
    require_install
    # This file is owned by root and never writable by the service.
    source "$conf"
    [[ -n ${AZURE_MANAGER_ENTRY:-} ]] || die "安全入口配置缺失"
}
cli() {
    (cd "$data" && runuser -u azure-manager -- env PYTHONDONTWRITEBYTECODE=1 PYTHONPATH="$root/azure" \
        AZURE_MANAGER_DATABASE_URI="sqlite:///$data/database.db" "$root/.venv/bin/flask" --app app "$@")
}
show_link() {
    load_config
    if [[ -n ${AZURE_MANAGER_ORIGIN:-} ]]; then
        printf '安全入口 %s/%s\n' "$AZURE_MANAGER_ORIGIN" "$AZURE_MANAGER_ENTRY"
    elif [[ ${1:-} == local ]]; then
        echo '在自己的电脑上运行，替换 SSH 用户和主机名'
        echo 'ssh -N -L 127.0.0.1:7777:127.0.0.1:7777 user@server'
        printf '保持隧道连接，然后打开 http://127.0.0.1:7777/%s\n' "$AZURE_MANAGER_ENTRY"
    else
        echo '面板仅监听本机。执行 /usr/local/sbin/az100 5 配置 HTTPS：1 自动 Caddy，2 已有反代。'
    fi
}
health() {
    for _ in {1..25}; do
        # The entry gate deliberately returns 404. Never accept a 5xx as healthy.
        if systemctl is-active --quiet "$unit" &&
           [[ $(curl --noproxy '*' -s -o /dev/null -w '%{http_code}' --max-time 2 http://127.0.0.1:7777/) == 404 ]]; then
            return 0
        fi
        sleep 1
    done
    return 1
}
source_tree() {
    local repo=${1:-} commit=${2:-}
    if [[ -z $repo ]]; then
        [[ -f $src/azure/app.py && -f $src/deploy/$unit ]] || die '请传入 GitHub owner/repo 和 40 位提交哈希，或从本地项目运行'
        return
    fi
    [[ $repo =~ ^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$ && $commit =~ ^[a-f0-9]{40}$ ]] || die '需要 owner/repo 和完整提交哈希'
    src=$(mktemp -d /tmp/az100-source-XXXXXXXX)
    trap '[[ $src != /tmp/az100-source-???????? ]] || rm -rf --one-file-system -- "$src"' EXIT
    git init -q "$src"
    git -C "$src" fetch --depth 1 "https://github.com/$repo.git" "$commit"
    [[ $(git -C "$src" rev-parse FETCH_HEAD) == "$commit" ]] || die '提交不匹配'
    git -C "$src" checkout -q --detach FETCH_HEAD
}
lock_release() {
    mkdir -p /run/lock
    exec 9>/run/lock/azure-manager-install.lock
    flock -n 9 || die "已有安装或升级任务运行中"
}
install_dependencies() {
    [[ -d /run/systemd/system ]] || die '原生部署需要 systemd。其他 Linux 请使用 setup.sh docker。'
    if command -v apt-get >/dev/null; then
        apt-get update
        DEBIAN_FRONTEND=noninteractive apt-get install -y ca-certificates curl git python3 python3-venv python3-pip util-linux passwd
    elif command -v dnf >/dev/null; then
        dnf install -y ca-certificates git python3 python3-pip util-linux shadow-utils
        command -v curl >/dev/null || dnf install -y curl
    elif command -v zypper >/dev/null; then
        zypper --non-interactive install ca-certificates curl git python3 python3-pip util-linux shadow
    elif command -v pacman >/dev/null; then
        pacman -S --needed --noconfirm ca-certificates curl git python python-pip util-linux shadow
    else
        die '无法识别系统包管理器。请使用 setup.sh docker。'
    fi
    for cmd in curl git flock runuser useradd getent systemctl; do
        command -v "$cmd" >/dev/null || die "缺少命令 $cmd"
    done
    # Prefer a supported interpreter without changing the system default.
    local candidate
    for candidate in python3.12 python3.11 python3.10 python3; do
        if command -v "$candidate" >/dev/null &&
           "$candidate" -Ic 'import sys, venv, ensurepip; sys.exit(not (3, 10) <= sys.version_info[:2] <= (3, 12))' 2>/dev/null; then
            runtime=$candidate
            return
        fi
    done
    # Isolate the fallback runtime inside this release, including its standard library.
    python3 -Im pip --version >/dev/null || die '系统缺少 pip，请使用 setup.sh docker。'
    runtime=managed
}
rollback_release() {
    trap - ERR
    echo '升级失败，尝试切回原程序。数据库变更不会自动撤销。' >&2
    systemctl stop "$unit" || true
    ln -s "$previous" "$root/.rollback-$"
    mv -Tf "$root/.rollback-$" "$root/current"
    systemctl daemon-reload
    systemctl start "$unit"
    exit 1
}
install_release() {
    local action=$1
    lock_release
    shift
    if [[ $action == 1 ]]; then
        [[ ! -e $conf && ! -e $root && ! -e $data ]] || die '检测到已有部署，拒绝覆盖。请使用升级或迁移。'
    else
        require_install
    fi
    local runtime
    umask 022
    install_dependencies
    umask 077
    source_tree "$@"
    [[ -f $src/azure/admin_security.py && -f $src/install.sh && -f $src/deploy/az100-menu.sh && -f $src/deploy/caddy_manager.py ]] || die "此版本缺少安全模块或管理脚本"
    if getent passwd azure-manager >/dev/null; then
        [[ $action == 2 ]] || die 'azure-manager 账号已存在，拒绝接管'
    else
        useradd --system --user-group --no-create-home --home-dir "$data" --shell /usr/sbin/nologin azure-manager
    fi
    install -d -m 0700 -o azure-manager -g azure-manager "$data"
    install -d -m 0755 "$root" "$root/releases"
    local release="$root/releases/$(date -u +%Y%m%dT%H%M%SZ)"
    mkdir "$release"
    (
        umask 022
        chmod 755 "$release"
        install -m 0644 "$src/deploy/caddy_manager.py" "$src/deploy/upgrade.py" "$release/"
        if [[ -d "$src/.git" ]]; then
            git -C "$src" rev-parse HEAD > "$release/REVISION"
        fi
        mkdir "$release/azure"
        cp "$src"/azure/*.py "$release/azure/"
        cp -R "$src/azure/templates" "$src/azure/static" "$release/azure/"
        cp "$src"/requirements{,-base}.txt "$release/"
        # The root-only checkout uses umask 077. Publish only code and public assets.
        chmod -R u=rwX,go=rX "$release/azure"
        if [[ $runtime == managed ]]; then
            python3 -Im pip install --only-binary=:all: --no-deps --target "$release/tools" 'uv==0.9.18'
            UV_PYTHON_INSTALL_DIR="$release/python" "$release/tools/bin/uv" venv --no-config \
                --managed-python --python 3.12 --seed "$release/.venv"
            chmod -R u=rwX,go=rX "$release/python"
        else
            "$runtime" -Im venv "$release/.venv"
        fi
        runtime="$release/.venv/bin/python"
        "$release/.venv/bin/pip" install -q -r "$release/requirements.txt"
        "$release/.venv/bin/pip" check
        (cd "$release" && AZURE_MANAGER_DATABASE_URI=sqlite:///:memory: AZURE_MANAGER_MASTER_KEY="$("$runtime" -Ic 'import secrets;print(secrets.token_urlsafe(48))')" \
            PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=azure .venv/bin/python -c 'import app')
    )
    if [[ $action == 2 ]]; then
        previous=$(readlink -f "$root/current")
        [[ $previous == "$root/releases/"* && -d $previous ]] || die '旧版本目录异常，已取消升级'
        systemctl stop "$unit"
        trap rollback_release ERR
    elif [[ $action == 1 ]]; then
        printf 'AZURE_MANAGER_ENTRY=%s\nAZURE_MANAGER_SECURE_COOKIE=false\nAZURE_MANAGER_TRUST_PROXY=false\n' \
            "$("$release/.venv/bin/python" -Ic 'import secrets;print(secrets.token_urlsafe(32))')" > "$conf"
        chmod 600 "$conf"
    fi
    ln -s "$release" "$root/.next-$$"
    mv -Tf "$root/.next-$$" "$root/current"
    ln -sfn current/.venv "$root/.venv"
    ln -sfn current/azure "$root/azure"
    install -m 0644 "$src/deploy/$unit" "/etc/systemd/system/$unit"
    install -Dm 0644 "$src/deploy/nginx-location.conf" /etc/nginx/snippets/azure-manager.conf
    install -m 0700 "$src/install.sh" /usr/local/sbin/az100
    install -m 0644 "$src/deploy/az100-menu.sh" /etc/profile.d/az100-menu.sh
    systemctl daemon-reload
    if [[ $action == 1 ]]; then cli bootstrap-admin; fi
    systemctl enable --now "$unit"
    if ! health; then
        if [[ $action == 2 ]]; then rollback_release; fi
        die '启动失败，请运行 journalctl -u azure-manager 查看日志。'
    fi
    trap - ERR
    if [[ $action == 2 ]]; then
        echo '面板升级完成。'
        return
    fi
    if [[ $action == 1 && -t 0 ]]; then
        if ! "$root/.venv/bin/python" -I "$root/current/caddy_manager.py" first-install; then
            echo '面板已安装，HTTPS 配置未完成。' >&2
        fi
    fi
    show_link
    echo '重新登录 SSH 后输入 az 打开管理菜单。当前终端可直接运行 /usr/local/sbin/az100'
}
uninstall_panel() {
    lock_release
    require_install
    [[ ! -L $root && $(realpath "$root") == /opt/azure-manager &&
       $(realpath "$root/current") == /opt/azure-manager/releases/* &&
       -f $root/current/azure/admin_security.py && -f /etc/systemd/system/$unit ]] || die '安装路径异常，已取消卸载'
    local dir
    for dir in /opt/azure-manager /var/lib/azure-manager /var/backups/azure-manager; do
        [[ ! -L $dir && $(realpath -m "$dir") == "$dir" ]] || die "路径异常，取消卸载 $dir"
        if mountpoint -q "$dir"; then die "请先检查独立挂载点 $dir"; fi
    done
    printf '\n\033[1;31m危险 · 完整卸载后无法恢复，不会自动备份。\033[0m\n'
    echo '将永久删除面板程序、专用 Caddy 及证书、服务、菜单、数据库、凭据、密钥、配置和全部面板本机备份。'
    echo '删除目录 /opt/azure-manager、/var/lib/azure-manager、/var/backups/azure-manager'
    echo '请先移除站点对 azure-manager.conf 的引用并等待任务完成。Azure 云资源不会删除，仍可能继续计费。'
    read -rp '确认完整卸载？[y/N] ' confirm || confirm=
    [[ $confirm == [yY] ]] || { echo '已取消卸载。'; exit 0; }
    "$root/.venv/bin/python" -I "$root/current/caddy_manager.py" uninstall
    systemctl disable --now "$unit"
    rm -f /etc/systemd/system/azure-manager.service /etc/profile.d/az100-menu.sh
    systemctl daemon-reload
    rm -f /etc/azure-manager.env /etc/nginx/snippets/azure-manager.conf
    rm -rf --one-file-system -- /opt/azure-manager /var/lib/azure-manager /var/backups/azure-manager
    if grep -Eq '^azure-manager:[^:]*:[1-9][0-9]*:[0-9]+:[^:]*:/var/lib/azure-manager:/usr/sbin/nologin$' /etc/passwd; then
        userdel azure-manager
        if grep -Eq '^azure-manager:[^:]*:[0-9]+:$' /etc/group; then groupdel azure-manager; fi
    fi
    rm -f /usr/local/sbin/az100 /run/lock/azure-manager-install.lock
    echo '面板已卸载。请重新登录 SSH 以清除当前终端的菜单快捷命令。'
}
configure_https() {
    lock_release
    load_config
    "$root/.venv/bin/python" -I "$root/current/caddy_manager.py"
    unset AZURE_MANAGER_ORIGIN
    show_link
}
if [[ -z ${1:-} ]]; then
    state=$(systemctl is-active "$unit" 2>/dev/null || true)
    version=''
    if [[ -f $root/current/REVISION ]]; then version=$(head -c 10 "$root/current/REVISION"); fi
    printf '\n  Azure 100 Console   ·   原生部署   ·   %s   %s\n' "${state:-未安装}" "$version"
    printf '%s\n' '  ─────────────────────────────────────────' \
        '  1  安装面板           2  升级面板' \
        '  3  查看安全入口       4  重置管理员密码' \
        '  5  Caddy 自动 HTTPS 反向代理' \
        '  6  状态与解锁 IP' \
        '  7  重启面板           8  卸载面板' \
        '  ─────────────────────────────────────────' '  0  退出'
    read -rp '  请选择 [0-8] > ' choice
    [[ $choice != 0 ]] || exit 0
    set -- "$choice"
    if [[ $choice == 6 ]]; then
        systemctl is-active "$unit" || true
        read -rp '输入要解锁的来源 IP，直接回车查看详细状态 > ' address
        set -- 6 "$address"
    fi
fi
if [[ $1 == 2 && $# == 1 && ( ${choice:-} == 2 || ! -f $src/azure/app.py ) ]]; then
    require_install
    exec "$root/.venv/bin/python" -I "$root/current/upgrade.py"
fi
case "$1" in
    1|2) install_release "$@" ;;
    3) show_link local ;;
    4) require_install
       read -rp '重置管理员密码并清除登录限制、验证方式和会话？[y/N] ' confirm || confirm=
       [[ $confirm == [yY] ]] || { echo '已取消重置。'; exit 0; }
       systemctl stop "$unit"
       trap 'systemctl start "$unit"' EXIT
       cli bootstrap-admin --recover
       systemctl start "$unit"
       trap - EXIT
       health || die '密码已重置，但面板尚未就绪。请用菜单 6 检查服务状态。'
       echo '面板已就绪，请使用临时密码登录。' ;;
    5) configure_https ;;
    6) require_install
       if [[ -n ${2:-} ]]; then cli unlock-ip -- "$2"; else
           systemctl --no-pager status "$unit" || true
           if [[ -f /etc/systemd/system/azure-manager-caddy.service ]]; then
               systemctl --no-pager status azure-manager-caddy.service || true
           fi
           echo '如需解锁登录 IP，请在管理菜单选择 6。'
       fi ;;
    7) require_install
       read -rp '请确认没有正在执行的任务。重启面板？[y/N] ' answer
       [[ $answer == [yY] ]] || exit 0
       systemctl restart "$unit"
       health || die '重启失败，请检查服务状态'
       echo '面板已重启' ;;
    8) uninstall_panel ;;
    *) die '请选择 0 到 8' ;;
esac
