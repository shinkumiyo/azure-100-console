#!/bin/sh
# Azure 100 Console Docker and native menu. Never replace an existing Azure CLI.
case "$0" in
    */az100-menu.sh)
        shortcut=/usr/local/bin/az
        profile=/etc/profile.d/az100-menu.sh
        if [ "$1" = install ]; then
            if ! command -v az >/dev/null 2>&1 && [ ! -e "$shortcut" ] && [ ! -L "$shortcut" ]; then
                mkdir -p /usr/local/bin
                ln -s "$profile" "$shortcut"
            fi
        elif [ "$1" = remove ] && [ "$(readlink "$shortcut")" = "$profile" ]; then
            rm -f "$shortcut"
        fi
        exit 0 ;;
    */az|az)
        if [ "$#" -gt 0 ]; then
            if [ -x /usr/bin/az ]; then exec /usr/bin/az "$@"; fi
            echo '未安装 Azure CLI。打开面板请直接输入 az。' >&2
            exit 127
        fi
        if [ "$(id -u)" = 0 ]; then exec /usr/local/sbin/az100; fi
        exec sudo /usr/local/sbin/az100 ;;
esac
case $- in
    *i*)
        az() {
            if [ "$#" -gt 0 ]; then
                command az "$@"
            elif [ "$(id -u)" = 0 ]; then
                /usr/local/sbin/az100
            else
                sudo /usr/local/sbin/az100
            fi
        }
        ;;
esac
