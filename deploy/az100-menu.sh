# Interactive login shells only. Keep Azure CLI commands and scripts intact.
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
