# Trabalho SDN - Parte 2: roteamento dinâmico, tolerância a falhas e desempenho

Autor: Petar Veljovic

Controlador Ryu (OpenFlow 1.3) com grafo NetworkX, roteamento **OSPF** e **ECMP**,
tratamento de falhas de enlace e automação dos experimentos no Mininet.

## Uso (3 comandos)
```bash
source /caminho/do/ryu-env/bin/activate   # se o Ryu estiver num venv
bash setup.sh                             # instala/verifica tudo (uma vez)
bash run_one.sh spineleaf ecmp 1 --size 1M    # teste rápido (~1 min)
bash run_all.sh                           # as 8 execuções + gráficos (~20-30 min)
```
`run_all.sh` **para no primeiro erro** e diz qual execução falhou.
Uma execução isolada: `bash run_one.sh <torus|spineleaf> <ospf|ecmp> <1|2> [opções]`.
Equivale a `sudo python fctmain.py --topology ... --routing ... --exp ...`.

## Arquivos
| Arquivo | Função |
|---|---|
| `sdn_controller.py` | Controlador Ryu: descoberta, grafo, `find_route`, `install_path`, `add_flow`, `EventOFPPortStatus` |
| `fctmain.py` | Script Mininet único (topologia, roteamento e experimento por linha de comando) |
| `plot_results.py` | Gráficos e métricas de recuperação |
| `setup.sh` / `run_one.sh` / `run_all.sh` | Instalação, uma execução, as 8 execuções |

## Opções do `fctmain.py`
`--size 5M` (bloco por fluxo) · `--bw 10` (Mbps por enlace) · `--fail-at 20` (instante da falha, exp. 2)
· `--hps N` (hosts por switch de borda; padrão: torus=1, spineleaf=2) · `--no-ryu` (controlador externo)
· `--cli` (abre o CLI antes do estresse) · `--ryu-manager CAMINHO`.

O `fctmain.py` confere todas as dependências antes de subir a rede e lista o que falta.
Ele usa o **Python do sistema** (onde o `apt` instala o Mininet); o Ryu roda no próprio
interpretador/venv dele, sem precisar estar no mesmo Python.

## Códigos de saída
`1` dependência faltando · `2` nenhum fluxo concluiu · `3` (exp. 2) a falha não foi injetada
porque os fluxos acabaram antes de `--fail-at` (use `--size` maior ou `--fail-at` menor).

## Saídas (`results/<topologia>_<roteamento>_exp<N>/` e `figures/`)
`bwm.csv` (vazão por interface a cada 1 s) · `flows.csv` (FCT por fluxo) · `summary.json`
· `controller_events.log` (LINK_DOWN, FLOWS_DELETED, ROUTES_REINSTALLED com timestamp) · `ryu.log`.
Figuras: `*_throughput.png/pdf` (vazão x tempo, todos os switches), `exp1_fct_bar.png/pdf`,
`exp2_metrics.csv` (queda, recuperação e tempo de reroute do controlador).

## Como o controlador funciona
1. **Grafo**: `EventSwitchEnter/LinkAdd/LinkDelete` -> `rebuild_graph()` -> `nx.DiGraph`
   (aresta `u->v` com a porta de saída de `u`).
2. **Hosts e ARP**: hosts aprendidos só em portas de borda; ARP/destino desconhecido é inundado
   apenas pelas portas de borda (sem loops na Torus).
3. **Rotas**: OSPF = primeiro menor caminho; ECMP = `all_shortest_paths` + hash de
   `(switch_in, switch_out)` (`get_route_ecmp`, crc32).
4. **Regras**: `install_path()` instala `match(eth_src, eth_dst) -> output` de trás para frente
   em cada switch do caminho (prioridade 10); table-miss com prioridade 0.
5. **Falhas**: `EventOFPPortStatus` (link down) -> remove arestas -> `OFPFC_DELETE` nos caminhos
   afetados -> recalcula e reinstala imediatamente.

## Topologias
- **Torus 3x3**: s1..s9, 18 enlaces (wrap-around), 1 host por switch. Falha: `s4-s5`.
- **Spine-Leaf**: spines s1,s2; leaves s3..s8 ligados aos dois spines; **2 hosts por leaf**.
  Falha: `s3-s1`. Com 1 host por leaf o gargalo seria o enlace do próprio host e OSPF e ECMP
  dariam o mesmo resultado; com 2, o tráfego de um leaf (20 Mbps) excede um uplink (10 Mbps),
  e o ECMP, que usa os dois spines, se diferencia do OSPF, que usa só um.

## Problemas comuns
| Mensagem | Solução |
|---|---|
| `Cannot find required executable ifconfig` | `sudo apt install -y net-tools` (o `setup.sh` faz) |
| `No module named 'mininet'` / `cannot import name 'warning'` | não instale Mininet via `pip`; use o do `apt` e `MN_PYTHON=/usr/bin/python3` |
| `Open vSwitch nao esta rodando` | `sudo systemctl enable --now openvswitch-switch` |
| `ryu-manager nao encontrado` | ative o venv do Ryu antes, ou `RYU_MANAGER=/caminho bash run_all.sh` |
| `pingAll nao chegou a 0%` | veja `results/.../ryu.log`; aumente `--discovery-wait 20` |
| Execução travada / interfaces antigas | `sudo mn -c` |
