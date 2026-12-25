#!/usr/bin/env bash
# Run as root. Only install a reviewed local tree or a pinned GitHub commit.
set +x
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
    require_install
    "$root/.venv/bin/python" -I "$root/current/console.py" show "$conf"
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
# Render clean stage progress bar on TTY, plain lines in logs/pipes.
stage() {
    local step=$1 total=$2 title=$3
    if [[ -t 1 && -z ${NO_COLOR:-} && ${TERM:-} != dumb ]]; then
        local filled=$((step * 12 / total)) pct=$((step * 100 / total)) bar="" i
        for ((i = 0; i < 12; i++)); do
            if ((i < filled)); then bar+="="; else bar+="-"; fi
        done
        printf '\n  \033[36m[%s]\033[0m %3d%%  \033[1;37m[%s/%s] %s\033[0m\n' "$bar" "$pct" "$step" "$total" "$title"
    else
        printf '[%s/%s] %s\n' "$step" "$total" "$title"
    fi
}
# Only for non-interactive package tools. Never redirect credentials or entry links here.
package_step() {
    local title=$1 started=$SECONDS log status timer='' owner=$BASHPID
    shift
    log=$(mktemp /tmp/az100-install.XXXXXXXX)
    if [[ -t 1 && -z ${NO_COLOR:-} && ${TERM:-} != dumb ]]; then
        printf '      %s…' "$title"
        (
            exec 9>&-
            local frames=('|' '/' '-' '\') idx=0
            while sleep 0.5 && kill -0 "$owner" 2>/dev/null; do
                printf '\r      \033[36m%s\033[0m %s… %ds' "${frames[$((idx % 4))]}" "$title" "$((SECONDS - started))"
                idx=$((idx + 1))
            done
        ) &
        timer=$!
    else
        printf '      %s…' "$title"
    fi
    if "$@" >"$log" 2>&1; then status=0; else status=$?; fi
    if [[ -n $timer ]]; then
        kill "$timer" 2>/dev/null || :
        wait "$timer" 2>/dev/null || :
    fi
    if ((status)); then
        printf '\r      失败（退出码 %s）：%s。日志 %s\n' "$status" "$title" "$log" >&2
        return "$status"
    fi
    if [[ -t 1 && -z ${NO_COLOR:-} && ${TERM:-} != dumb ]]; then
        printf '\r      \033[32m完成\033[0m  %s（%ds）          \n' "$title" "$((SECONDS - started))"
    else
        printf ' 完成（%ds）\n' "$((SECONDS - started))"
    fi
    rm -f -- "$log"
}

install_dependencies() {
    local action=${1:-1}
    [[ -d /run/systemd/system ]] || die '原生部署需要 systemd。其他 Linux 请使用 setup.sh docker。'
    local missing=0 cmd candidate
    for cmd in curl git flock runuser useradd getent systemctl ss; do
        command -v "$cmd" >/dev/null || missing=1
    done
    if [[ $action == 2 && $missing == 0 ]]; then
        for candidate in python3.12 python3.11 python3.10 python3; do
            if command -v "$candidate" >/dev/null &&
               "$candidate" -Ic 'import sys, venv, ensurepip; sys.exit(not (3, 10) <= sys.version_info[:2] <= (3, 12))' 2>/dev/null; then
                runtime=$candidate
                echo '      系统依赖已就绪，跳过软件包索引更新'
                return
            fi
        done
        if [[ -x $root/python-runtime/bin/python3 || -x $root/current/.venv/bin/python ]]; then
            runtime=managed
            echo '      系统依赖已就绪，跳过软件包索引更新'
            return
        fi
    fi
    if command -v apt-get >/dev/null; then
        package_step 更新软件包索引 apt-get update
        DEBIAN_FRONTEND=noninteractive package_step 安装系统依赖 apt-get install -y ca-certificates curl git python3 python3-venv python3-pip util-linux passwd iproute2
    elif command -v dnf >/dev/null; then
        package_step 安装系统依赖 dnf install -y ca-certificates git python3 python3-pip util-linux shadow-utils
        command -v curl >/dev/null || dnf install -y curl
    elif command -v zypper >/dev/null; then
        package_step 安装系统依赖 zypper --non-interactive install ca-certificates curl git python3 python3-pip util-linux shadow
    elif command -v pacman >/dev/null; then
        package_step 安装系统依赖 pacman -S --needed --noconfirm ca-certificates curl git python python-pip util-linux shadow
    else
        die '无法识别系统包管理器。请使用 setup.sh docker。'
    fi
    for cmd in curl git flock runuser useradd getent systemctl; do
        command -v "$cmd" >/dev/null || die "缺少命令 $cmd"
    done
    # Prefer a supported interpreter without changing the system default.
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
    ln -s "$previous" "$root/.rollback-$$"
    mv -Tf "$root/.rollback-$$" "$root/current"
    install -m 0644 "$release/rollback/$unit" "/etc/systemd/system/$unit"
    install -m 0700 "$release/rollback/az100" /usr/local/sbin/az100
    if [[ -f $release/rollback/az100-menu.sh ]]; then
        install -m 0755 "$release/rollback/az100-menu.sh" /etc/profile.d/az100-menu.sh
    fi
    systemctl daemon-reload
    systemctl start "$unit"
    health || die '已切回原版本，服务未通过检查，请查看 journalctl -u azure-manager'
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
    if [[ -t 1 && -z ${NO_COLOR:-} && ${TERM:-} != dumb ]]; then
        printf '\n  \033[1;36mAzure 100 Console\033[0m  ·  %s\n' "$([[ $action == 2 ]] && echo '升级面板' || echo '首次安装')"
    fi
    stage 1 5 检查系统依赖
    install_dependencies "$action"
    stage 2 5 准备面板版本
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
        install -m 0644 "$src/deploy/caddy_manager.py" "$src/deploy/console.py" "$src/deploy/shared_caddy.py" "$src/deploy/upgrade.py" "$release/"
        install -m 0644 "$src/deploy/host_proxy.py" "$src/deploy/nginx-location.conf" "$release/"
        install -m 0644 "$src/deploy/azure-executor.service" "$release/azure-executor.service"
        if [[ ${AZ100_LOCAL_REV:-} =~ ^[0-9a-f]{40}$ ]]; then
            printf '%s\n' "$AZ100_LOCAL_REV" > "$release/REVISION"
        elif [[ -d "$src/.git" ]]; then
            git -C "$src" rev-parse HEAD > "$release/REVISION"
        fi
        mkdir "$release/azure"
        cp "$src"/azure/*.py "$release/azure/"
        cp -R "$src/azure/templates" "$src/azure/static" "$release/azure/"
        cp "$src"/requirements{,-base}.txt "$release/"
        # The root-only checkout uses umask 077. Publish only code and public assets.
        chmod -R u=rwX,go=rX "$release/azure"
        stage 3 5 准备独立 Python 环境
        local py_tag req_hash venv_dir pip_cache
        if [[ $runtime == managed ]]; then
            py_tag=managed-3.12
        else
            py_tag=$("$runtime" -Ic 'import sys;print(f"py{sys.version_info[0]}.{sys.version_info[1]}")')
        fi
        req_hash=$( (cd "$release" && sha256sum requirements.txt requirements-base.txt) | sha256sum | cut -c1-16 )
        venv_dir="$root/venvs/${req_hash}-${py_tag}"
        pip_cache="$root/.pip-cache"
        install -d -m 0755 "$root/venvs" "$pip_cache"
        if [[ -f $venv_dir/.az100-ready && -x $venv_dir/bin/python && -x $venv_dir/bin/gunicorn ]]; then
            echo '      依赖清单未变化，复用已有 Python 环境'
            ln -s "../../venvs/${req_hash}-${py_tag}" "$release/.venv"
            stage 4 5 校验已复用环境
            package_step 检查依赖兼容性 "$release/.venv/bin/pip" check
        else
            # Build directly at the final path (locked by flock) so venv shebangs stay valid.
            rm -rf --one-file-system -- "$venv_dir"
            if [[ $runtime == managed ]]; then
                local uv_dir="$root/.uv-tools"
                local py_store="$root/python-runtime"
                if [[ ! -x $uv_dir/bin/uv ]]; then
                    PIP_ROOT_USER_ACTION=ignore PIP_CACHE_DIR="$pip_cache" package_step 准备运行环境 python3 -Im pip install --only-binary=:all: --no-deps --target "$uv_dir" 'uv==0.9.18'
                fi
                install -d -m 0755 "$py_store"
                if ! UV_PYTHON_INSTALL_DIR="$py_store" package_step 安装独立运行环境 "$uv_dir/bin/uv" venv --no-config \
                    --managed-python --python 3.12 --seed --quiet "$venv_dir"; then
                    rm -rf --one-file-system -- "$venv_dir"
                    exit 1
                fi
                chmod -R u=rwX,go=rX "$py_store"
            else
                if ! "$runtime" -Im venv "$venv_dir"; then
                    rm -rf --one-file-system -- "$venv_dir"
                    exit 1
                fi
            fi
            stage 4 5 安装面板依赖（已启用本地轮子缓存）
            if ! PIP_CACHE_DIR="$pip_cache" package_step 安装面板依赖 "$venv_dir/bin/pip" install --disable-pip-version-check -r "$release/requirements.txt"; then
                rm -rf --one-file-system -- "$venv_dir"
                exit 1
            fi
            if ! package_step 检查依赖兼容性 "$venv_dir/bin/pip" check; then
                rm -rf --one-file-system -- "$venv_dir"
                exit 1
            fi
            touch "$venv_dir/.az100-ready"
            chmod -R u=rwX,go=rX "$venv_dir"
            ln -s "../../venvs/${req_hash}-${py_tag}" "$release/.venv"
        fi
        runtime="$release/.venv/bin/python"
        (cd "$release" && AZURE_MANAGER_DATABASE_URI=sqlite:///:memory: AZURE_MANAGER_MASTER_KEY="$("$runtime" -Ic 'import secrets;print(secrets.token_urlsafe(48))')" \
            PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=azure .venv/bin/python -c 'import app')
    )
    if [[ $action == 2 ]]; then
        if [[ ${AZ100_FORCE_UPGRADE:-0} != 1 && -f $data/database.db ]]; then
            local running_tasks
            running_tasks=$(python3 - "$data/database.db" <<'PY'
import pathlib, sqlite3, sys
p = pathlib.Path(sys.argv[1]).resolve()
conn = sqlite3.connect(p.as_uri() + "?mode=ro", uri=True, timeout=5.0)
try:
    if not conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='operation_log'").fetchone():
        sys.exit(0)
    rows = conn.execute("SELECT action, target FROM operation_log WHERE status IN ('排队中', '执行中') ORDER BY id DESC LIMIT 10").fetchall()
    if rows:
        print("、".join(f"{a}:{t}" for a, t in rows[:3]))
        sys.exit(2)
finally:
    conn.close()
PY
            ) || {
                local rc=$?
                if [[ $rc == 2 ]]; then
                    die "检测到正在执行或排队中的任务（${running_tasks}），请等待完成后再升级（紧急情况可设 AZ100_FORCE_UPGRADE=1）。"
                fi
                die "升级前检查任务状态失败，已取消升级。"
            }
        fi
        previous=$(readlink -f "$root/current")
        [[ $previous == "$root/releases/"* && -d $previous ]] || die '旧版本目录异常，已取消升级'
        install -d -m 0700 "$release/rollback"
        cp "/etc/systemd/system/$unit" /usr/local/sbin/az100 "$release/rollback/"
        if [[ -f /etc/profile.d/az100-menu.sh ]]; then
            cp /etc/profile.d/az100-menu.sh "$release/rollback/"
        fi
        systemctl stop "$unit"
        if [[ -f $data/database.db ]]; then
            local snap_dir="$data/pre-upgrade-backups"
            if [[ -L $snap_dir ]]; then
                systemctl start "$unit" || true
                die '升级前快照目录异常，已取消升级'
            fi
            install -d -m 0700 -o azure-manager -g azure-manager "$snap_dir"
            if ! runuser -u azure-manager -- python3 - "$data/database.db" "$snap_dir" <<'PY'
import os, pathlib, sqlite3, sys, time
src_path = pathlib.Path(sys.argv[1])
snap_dir = pathlib.Path(sys.argv[2])
stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
snap = snap_dir / f"database.db.pre-upgrade-{stamp}.bak"
fd = os.open(str(snap), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
os.close(fd)
src = sqlite3.connect(str(src_path))
dst = sqlite3.connect(str(snap))
try:
    src.backup(dst)
finally:
    dst.close()
    src.close()
os.chmod(snap, 0o600)
for old_snap in sorted(snap_dir.glob("database.db.pre-upgrade-*.bak"), reverse=True)[2:]:
    old_snap.unlink(missing_ok=True)
print("已创建升级前数据库快照：", snap.name)
PY
            then
                systemctl start "$unit" || true
                die '无法创建升级前数据库快照，已恢复旧服务。'
            fi
        fi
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
    if [[ ! -e /etc/nginx/snippets/azure-manager.conf && ! -L /etc/nginx/snippets/azure-manager.conf ]]; then
        install -Dm 0644 "$src/deploy/nginx-location.conf" /etc/nginx/snippets/azure-manager.conf
        touch "$root/owns-nginx-snippet"
    fi
    install -m 0700 "$src/install.sh" /usr/local/sbin/az100
    install -m 0755 "$src/deploy/az100-menu.sh" /etc/profile.d/az100-menu.sh
    sh /etc/profile.d/az100-menu.sh install
    stage 5 5 启动面板并检查安全入口
    systemctl daemon-reload
    # Create the account before starting the service. Keep the one-time output in memory.
    local first_login
    if [[ $action == 1 ]]; then
        first_login=$(cli bootstrap-admin)
    fi
    systemctl enable --now "$unit"
    if ! health; then
        if [[ $action == 2 ]]; then rollback_release; fi
        die '启动失败，请运行 journalctl -u azure-manager 查看日志。修复后用 /usr/local/sbin/az100 7 重置临时密码。'
    fi
    trap - ERR
    if [[ $action == 2 ]]; then
        if systemctl is-active --quiet azure-executor.service || systemctl is-enabled --quiet azure-executor.service 2>/dev/null; then
            systemctl restart azure-executor.service || echo '警告：azure-executor.service 重启失败，请检查 journalctl -u azure-executor' >&2
        fi
        # Prune older releases (keep current + previous) and unreferenced cached venvs.
        local old_rel real_cur real_prev cached_v kept_v in_use rel_dir
        real_cur=$(readlink -f "$release")
        real_prev=$(readlink -f "$previous")
        for old_rel in "$root/releases"/*; do
            [[ -d $old_rel && ! -L $old_rel ]] || continue
            rel_dir=$(readlink -f "$old_rel")
            [[ $rel_dir == "$real_cur" || $rel_dir == "$real_prev" ]] && continue
            [[ $rel_dir == "$root/releases/"* ]] && rm -rf --one-file-system -- "$rel_dir"
        done
        for cached_v in "$root/venvs"/*; do
            [[ -d $cached_v && ! -L $cached_v ]] || continue
            [[ $(basename "$cached_v") == .staging-* ]] && continue
            in_use=0
            for rel_dir in "$real_cur" "$real_prev"; do
                kept_v=$(readlink -f "$rel_dir/.venv" 2>/dev/null || true)
                [[ $kept_v == "$(readlink -f "$cached_v")" ]] && in_use=1
            done
            [[ $in_use == 0 && $cached_v == "$root/venvs/"* ]] && rm -rf --one-file-system -- "$cached_v"
        done
        echo '面板升级完成。输入 az 打开菜单，选择 3 查看入口。'
        return
    fi
    if [[ $action == 1 && -t 0 ]]; then  # Ask only in a terminal.
        if "$root/.venv/bin/python" -I "$root/current/caddy_manager.py" first-install; then
            :
        elif [[ $? == 130 ]]; then
            unset first_login
            echo '已取消引导，面板已安装。未显示临时密码。运行 /usr/local/sbin/az100 7 重置，再选 4 配置访问。' >&2
            exit 130
        else
            echo '面板已安装，HTTPS 配置未完成。' >&2
        fi
    fi
    # Keep stdin available for the terminal and credentials out of process arguments.
    "$root/.venv/bin/python" -I "$root/current/console.py" login-summary "$conf" 原生 3< <(printf '%s\n' "$first_login")
    unset first_login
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
    if [[ -f /etc/profile.d/az100-menu.sh ]]; then sh /etc/profile.d/az100-menu.sh remove; fi
    if [[ -f /etc/systemd/system/azure-executor.service ]]; then
        if [[ -e /var/lib/azure-exec ]]; then
            [[ ! -L /var/lib/azure-exec && $(realpath -m /var/lib/azure-exec) == /var/lib/azure-exec ]] || die '路径异常，取消卸载 /var/lib/azure-exec'
            if mountpoint -q /var/lib/azure-exec; then die '请先检查独立挂载点 /var/lib/azure-exec'; fi
        fi
        systemctl disable --now azure-executor.service || true
        rm -f /etc/systemd/system/azure-executor.service /etc/azure-executor.env
        rm -rf --one-file-system -- /var/lib/azure-exec
    fi
    rm -f /etc/systemd/system/azure-manager.service /etc/profile.d/az100-menu.sh
    systemctl daemon-reload
    if [[ -f $root/owns-nginx-snippet ]] && cmp -s "$root/current/nginx-location.conf" /etc/nginx/snippets/azure-manager.conf; then
        rm -f /etc/nginx/snippets/azure-manager.conf
    fi
    rm -f /etc/azure-manager.env
    rm -rf --one-file-system -- /opt/azure-manager /var/lib/azure-manager /var/backups/azure-manager
    if grep -Eq '^azure-manager:[^:]*:[1-9][0-9]*:[0-9]+:[^:]*:/var/lib/azure-manager:/usr/sbin/nologin$' /etc/passwd; then
        userdel azure-manager
        if grep -Eq '^azure-manager:[^:]*:[0-9]+:$' /etc/group; then groupdel azure-manager; fi
    fi
    if grep -Eq '^azure-exec:[^:]*:[1-9][0-9]*:[0-9]+:[^:]*:/var/lib/azure-exec:/usr/sbin/nologin$' /etc/passwd; then
        userdel azure-exec
        if grep -Eq '^azure-exec:[^:]*:[0-9]+:$' /etc/group; then groupdel azure-exec; fi
    fi
    rm -f /usr/local/sbin/az100 /run/lock/azure-manager-install.lock
    echo '面板已卸载。请重新登录 SSH 以清除当前终端的菜单快捷命令。'
}
configure_https() {
    lock_release
    load_config
    "$root/.venv/bin/python" -I "$root/current/caddy_manager.py"
}
if [[ -z ${1:-} ]]; then
    if [[ -f $conf ]]; then
        exec "$root/.venv/bin/python" -I "$root/current/console.py" native
    fi
    set -- 1
fi
if [[ $1 == 2 && $# == 1 && ( ${choice:-} == 2 || ! -f $src/azure/app.py ) ]]; then
    require_install
    exec "$root/.venv/bin/python" -I "$root/current/upgrade.py"
fi
case "$1" in
    1|2) if [[ $1 == 1 && -f $conf && $src == /usr/local/sbin ]]; then
             health || die '服务未就绪，请检查 journalctl -u azure-manager'
             echo '服务响应正常'
             systemctl --no-pager show "$unit" -p ActiveEnterTimestamp -p MemoryCurrent -p MainPID
         else install_release "$@"; fi ;;
    3) show_link local; cli login-info ;;
    login-info) cli login-info --offer ;;
    7) require_install
       read -rp '重置管理员密码并清除登录限制、验证方式和会话？[y/N] ' confirm || confirm=
       [[ $confirm == [yY] ]] || { echo '已取消重置。'; exit 0; }
       systemctl stop "$unit"
       trap 'systemctl start "$unit"' EXIT
       new_login=$(cli bootstrap-admin --recover)
       systemctl start "$unit"
       trap - EXIT
       health || die '密码已重置，但面板尚未就绪。请用菜单 1 检查服务状态。'
       "$root/.venv/bin/python" -I "$root/current/console.py" login-summary "$conf" '' 3< <(printf '%s\n' "$new_login")
       unset new_login ;;
    4) configure_https ;;
    5) require_install
       if [[ -n ${2:-} ]]; then cli unlock-ip -- "$2"
       else "$root/.venv/bin/python" -I -c 'import runpy; runpy.run_path("/opt/azure-manager/current/console.py")["security"]()'; fi ;;
    security) require_install
       if [[ $2 == 5 ]]; then
           lock_release
           "$root/.venv/bin/python" -I "$root/current/caddy_manager.py" rotate
           show_link
       elif [[ $2 == 6 ]]; then cli security-policy --mode readonly
       elif [[ $2 == 7 ]]; then cli security-policy --mode standard
       elif [[ $2 == 8 ]]; then cli security-policy --clear-ip-whitelist
       else cli access-report "$2"; fi ;;
    executor-setup) require_install
       id azure-exec >/dev/null 2>&1 || useradd --system --home-dir /var/lib/azure-exec --create-home --shell /usr/sbin/nologin azure-exec
       install -d -m 700 -o azure-exec -g azure-exec /var/lib/azure-exec
       [[ -f /etc/azure-executor.env ]] || { install -m 600 -o root -g root /dev/null /etc/azure-executor.env; }
       install -m 644 "$root/current/azure-executor.service" /etc/systemd/system/azure-executor.service
       systemctl daemon-reload
       echo '已准备隔离执行服务 azure-executor.service（低权限用户 azure-exec）。请按 docs/executor-isolation.md 配置分库与 socket 后启用。' ;;
    6) require_install
       read -rp '请确认没有正在执行的任务。重启面板？[y/N] ' answer
       [[ $answer == [yY] ]] || exit 0
       systemctl restart "$unit"
       health || die '重启失败，请检查服务状态'
       echo '面板已重启' ;;
    8) uninstall_panel ;;
    *) die '请选择 0 到 8' ;;
esac
