#!/bin/bash
# Instala/configura tudo que o trabalho precisa.  Uso:  bash setup.sh
# (ative antes o venv do Ryu, se voce usa um)
cd "$(dirname "$0")"
source ./_common.sh

echo "=== 1/3 Pacotes do sistema ==="
sudo apt update
sudo apt install -y mininet openvswitch-switch net-tools iperf bwm-ng telnet \
     iproute2 python3-pip python3-matplotlib python3-networkx
sudo systemctl enable --now openvswitch-switch

echo "=== 2/3 Ryu ==="
RYU=$(find_ryu)
if [ -z "$RYU" ]; then
  echo "ryu-manager NAO encontrado. Ative o venv do Ryu (source .../ryu-env/bin/activate)"
  echo "ou instale: git clone https://github.com/osrg/ryu.git && cd ryu && pip install ."
  exit 1
fi
echo "ryu-manager: $RYU"
RYU_PY=$(ryu_python "$RYU")
echo "python do Ryu: $RYU_PY"
"$RYU_PY" -m pip install networkx

echo "=== 3/3 Verificacao ==="
"$MN_PYTHON" -c "import mininet.log as l; l.warning; print('Mininet OK em $MN_PYTHON')" \
  || { echo "Mininet nao importa em $MN_PYTHON (defina MN_PYTHON=...)"; exit 1; }
"$RYU_PY" -c "import networkx, ryu.base.app_manager, ryu.topology.event; print('Ryu + networkx OK')" || exit 1
"$MN_PYTHON" -c "import matplotlib; print('matplotlib OK')" || exit 1
for c in ifconfig iperf bwm-ng ovs-vsctl; do
  command -v $c >/dev/null || PATH=$PATH:/usr/sbin:/sbin command -v $c >/dev/null \
    || { echo "faltou $c"; exit 1; }
done
echo
echo "Tudo pronto.  Teste rapido:   bash run_one.sh spineleaf ecmp 1 --size 1M"
echo "Execucao completa:            bash run_all.sh"
