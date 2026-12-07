#!/bin/bash
# Uma execucao.  Uso: bash run_one.sh <torus|spineleaf> <ospf|ecmp> <1|2> [opcoes do fctmain.py]
# Ex.: bash run_one.sh torus ecmp 1
#      bash run_one.sh spineleaf ospf 2 --fail-at 15
cd "$(dirname "$0")"
source ./_common.sh
[ $# -ge 3 ] || { sed -n '2,4p' "$0"; exit 1; }

RYU=$(find_ryu)
[ -n "$RYU" ] || { echo "ryu-manager nao encontrado. Ative o venv do Ryu ou rode: bash setup.sh"; exit 1; }
"$MN_PYTHON" -c "import mininet.log as l; l.warning" 2>/dev/null \
  || { echo "Mininet nao importa em $MN_PYTHON. Rode: bash setup.sh"; exit 1; }

# sudo substitui o PATH; reinclui /sbin e /usr/sbin (ifconfig, ovs-*, ...)
sudo env "PATH=$PATH:/usr/local/sbin:/usr/sbin:/sbin" "$MN_PYTHON" fctmain.py \
     --topology "$1" --routing "$2" --exp "$3" --ryu-manager "$RYU" "${@:4}"
