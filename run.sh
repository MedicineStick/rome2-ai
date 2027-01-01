#!/bin/sh
# Run from any directory; .env is parsed by Python, not executed as shell code.
set -eu
cd "$(dirname "$0")"
case "${1:-watch}" in
  watch) [ "$#" -eq 0 ] || shift; exec python3 -u watch.py "$@" ;;
  restart) shift; python3 watch.py --stop "$@"; exec python3 -u watch.py "$@" ;;
  stop) shift; exec python3 watch.py --stop "$@" ;;
  test) shift; exec python3 agent.py --active "$@" ;;
  list) shift; exec python3 agent.py --active --list "$@" ;;
  setup) shift; exec python3 agent.py --setup "$@" ;;
  format-log) shift; exec python3 format_log.py "$@" ;;
  autoload-prepare|autoload-install|autoload-status|autoload-restore)
    action="${1#autoload-}"; shift; exec python3 autoload.py "$action" "$@" ;;
  *) echo 'Usage: ./run.sh [watch|restart|stop|test|list|setup|format-log|autoload-prepare|autoload-install|autoload-status|autoload-restore] [options]' >&2; exit 2 ;;
esac
