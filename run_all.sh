#!/bin/bash
# As 8 execucoes (2 topologias x 2 roteamentos x 2 experimentos) + graficos.
# Para no primeiro erro.  Uso: bash run_all.sh [opcoes extras do fctmain.py]
cd "$(dirname "$0")"
source ./_common.sh

for topo in torus spineleaf; do
  for routing in ospf ecmp; do
    for exp in 1 2; do
      echo; echo "=================== $topo / $routing / exp $exp ==================="
      bash run_one.sh $topo $routing $exp "$@" || {
        echo; echo "FALHOU em $topo/$routing/exp$exp. Corrija e rode de novo."; exit 1; }
      sleep 3
    done
  done
done

sudo chown -R "$USER": results 2>/dev/null
"$MN_PYTHON" plot_results.py --results results --out figures \
  && echo && echo "Pronto: figuras em figures/, dados em results/"
