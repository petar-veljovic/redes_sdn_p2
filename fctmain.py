#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
fctmain.py - Trabalho SDN Parte 2 (automacao dos experimentos)

    sudo python3 fctmain.py --topology torus    --routing ecmp --exp 1
    sudo python3 fctmain.py --topology spineleaf --routing ospf --exp 2

Passos: inicializacao -> descoberta (pingAll) -> monitoramento (bwm-ng) ->
estresse (iperf todos-para-todos, blocos fixos) -> experimento (--exp 1: FCT;
--exp 2: derruba um enlace de nucleo no meio do teste) -> finalizacao.

O script inicia o ryu-manager sozinho (use --no-ryu para usar um controlador
ja em execucao).  Resultados em results/<topologia>_<roteamento>_exp<N>/.
"""
import argparse
import json
import os
import shutil
import socket
import subprocess
import sys
import time
from functools import partial

# 'sudo env PATH=...' remove /sbin e /usr/sbin, onde ficam ifconfig, ovs-*, etc.
os.environ['PATH'] += ':/usr/local/sbin:/usr/sbin:/sbin'

from mininet.clean import cleanup
from mininet.cli import CLI
from mininet.link import TCLink
from mininet.log import setLogLevel, info, warning, error
from mininet.net import Mininet
from mininet.node import RemoteController, OVSSwitch
from mininet.topo import Topo

HERE = os.path.dirname(os.path.abspath(__file__))
IPERF_PORT = 5001

# enlace derrubado no experimento 2 (enunciado)
FAIL_LINK = {'torus': ('s4', 's5'), 'spineleaf': ('s3', 's1')}


# ----------------------------------------------------------------------
# Topologias
# ----------------------------------------------------------------------
def torus_edges(n=3):
    """Torus n x n: grade com as extremidades ligadas (18 enlaces se n=3)."""
    edges = set()
    for r in range(n):
        for c in range(n):
            a = r * n + c + 1
            right = r * n + (c + 1) % n + 1
            down = ((r + 1) % n) * n + c + 1
            edges.add(tuple(sorted((a, right))))
            edges.add(tuple(sorted((a, down))))
    return sorted(edges)


def spineleaf_edges(spines=2, leaves=6):
    """Spines s1..s2, leaves s3..s8; cada leaf liga-se aos dois spines."""
    return [(sp, spines + lf) for lf in range(1, leaves + 1)
            for sp in range(1, spines + 1)]


class FabricTopo(Topo):
    """Torus 3x3 (9 switches) ou Spine-Leaf (2 spines + 6 leaves).

    Hosts: hps hosts por switch de borda (todos no Torus; apenas leaves no
    Spine-Leaf).  Todos os enlaces usam TCLink com 'bw' Mbps.
    """

    def build(self, name='torus', hps=1, bw=10):
        if name == 'torus':
            switches = list(range(1, 10))
            edges = torus_edges(3)
            edge_switches = switches
        else:
            switches = list(range(1, 9))
            edges = spineleaf_edges(2, 6)
            edge_switches = list(range(3, 9))
        for s in switches:
            self.addSwitch('s%d' % s)
        for a, b in edges:
            self.addLink('s%d' % a, 's%d' % b, bw=bw)
        h = 1
        for s in edge_switches:
            for _ in range(hps):
                self.addHost('h%d' % h)
                self.addLink('h%d' % h, 's%d' % s, bw=bw)
                h += 1


# ----------------------------------------------------------------------
# Auxiliares
# ----------------------------------------------------------------------
def disable_ipv6(net):
    """Desabilita IPv6 nos hosts e nos switches (interfaces no ns raiz)."""
    for h in net.hosts:
        h.cmd('sysctl -w -q net.ipv6.conf.all.disable_ipv6=1 '
              'net.ipv6.conf.default.disable_ipv6=1 '
              'net.ipv6.conf.lo.disable_ipv6=1')
        for intf in h.intfNames():
            h.cmd('sysctl -w -q net.ipv6.conf.%s.disable_ipv6=1' % intf)
    for s in net.switches:
        for intf in [s.name] + [i for i in s.intfNames() if i != 'lo']:
            s.cmd('sysctl -w -q net.ipv6.conf.%s.disable_ipv6=1' % intf)


def ryu_interpreter(exe):
    """Interpretador Python usado pelo ryu-manager (le o shebang)."""
    try:
        with open(exe) as f:
            first = f.readline().strip()
    except (OSError, UnicodeDecodeError):
        return None
    if not first.startswith('#!'):
        return None
    parts = first[2:].split()
    if parts and parts[0].endswith('/env') and len(parts) > 1:
        return shutil.which(parts[1])
    return parts[0] if parts else None


def preflight(args):
    """Confere todas as dependencias ANTES de subir a rede."""
    problems = []
    for exe, pkg in [('ifconfig', 'net-tools'), ('iperf', 'iperf'),
                     ('bwm-ng', 'bwm-ng'), ('ovs-vsctl', 'openvswitch-switch'),
                     ('mnexec', 'mininet'), ('tc', 'iproute2'), ('ip', 'iproute2')]:
        if not shutil.which(exe):
            problems.append("falta '%s'  ->  sudo apt install -y %s" % (exe, pkg))
    if shutil.which('ovs-vsctl'):
        r = subprocess.run(['ovs-vsctl', '--timeout=3', 'show'],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        if r.returncode != 0:
            problems.append('Open vSwitch nao esta rodando  ->  '
                            'sudo systemctl enable --now openvswitch-switch')
    if not args.no_ryu:
        if not args.ryu_manager:
            problems.append('ryu-manager nao encontrado  ->  ative o venv do Ryu '
                            'ou use --ryu-manager /caminho/ryu-manager')
        else:
            py = ryu_interpreter(args.ryu_manager)
            if not py:
                problems.append('nao consegui descobrir o Python de %s' % args.ryu_manager)
            else:
                r = subprocess.run([py, '-c', 'import networkx, ryu.base.app_manager, ryu.topology.event'],
                                   stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
                if r.returncode != 0:
                    problems.append('o Python do Ryu (%s) nao importa networkx/ryu '
                                    '->  %s -m pip install networkx\n      (%s)'
                                    % (py, py, r.stdout.decode().strip().splitlines()[-1]))
    if problems:
        error('\n*** Dependencias com problema:\n')
        for pr in problems:
            error('  - %s\n' % pr)
        error('\nDica: bash setup.sh resolve a maioria.\n')
        sys.exit(1)


def start_ryu(app, routing, outdir, port, exe):
    env = dict(os.environ, SDN_ROUTING=routing,
               SDN_LOG=os.path.join(outdir, 'controller_events.log'))
    log = open(os.path.join(outdir, 'ryu.log'), 'w')
    proc = subprocess.Popen([exe, '--observe-links', '--ofp-tcp-listen-port',
                             str(port), app],
                            env=env, stdout=log, stderr=subprocess.STDOUT)
    for _ in range(60):                      # espera a porta OpenFlow abrir
        if proc.poll() is not None:
            error('ryu-manager terminou; veja %s/ryu.log\n' % outdir)
            sys.exit(1)
        try:
            socket.create_connection(('127.0.0.1', port), timeout=0.5).close()
            return proc
        except OSError:
            time.sleep(0.5)
    error('ryu-manager nao abriu a porta %d\n' % port)
    proc.terminate()
    sys.exit(1)


def write_client_script(path):
    """Cliente iperf que registra instantes de inicio e fim (para o FCT)."""
    with open(path, 'w') as f:
        f.write('#!/bin/bash\n'
                '# uso: client.sh <ip_destino> <porta> <bytes> <prefixo_saida>\n'
                'S=$(date +%s.%N)\n'
                'iperf -c "$1" -p "$2" -n "$3" > "$4.iperf" 2>&1\n'
                'E=$(date +%s.%N)\n'
                'echo "$S $E" > "$4.time"\n')
    os.chmod(path, 0o755)


def collect_flows(flowdir, t0):
    flows, missing = [], []
    for name in sorted(os.listdir(flowdir)):
        if not name.endswith('.time'):
            continue
        src, dst = name[:-5].split('_')
        try:
            s, e = [float(x) for x in open(os.path.join(flowdir, name)).read().split()]
        except ValueError:
            missing.append(name)
            continue
        flows.append({'src': src, 'dst': dst, 'start': s - t0,
                      'end': e - t0, 'fct': e - s})
    return flows, missing


# ----------------------------------------------------------------------
# Experimento
# ----------------------------------------------------------------------
def run(args):
    preflight(args)
    if args.hps is None:             # Spine-Leaf: 2 hosts/leaf cria contencao no nucleo
        args.hps = 1 if args.topology == 'torus' else 2
    name = '%s_%s_exp%d' % (args.topology, args.routing, args.exp)
    outdir = os.path.join(args.outdir, name)
    flowdir = os.path.join(outdir, 'flows')
    os.makedirs(flowdir, exist_ok=True)
    for f in os.listdir(flowdir):            # limpa execucao anterior
        os.remove(os.path.join(flowdir, f))
    ev_log = os.path.join(outdir, 'controller_events.log')
    if os.path.exists(ev_log):
        os.remove(ev_log)

    setLogLevel('warning')
    cleanup()                                # processos/interfaces antigos
    setLogLevel('info')
    ryu = None
    if not args.no_ryu:
        info('*** Iniciando Ryu (%s)\n' % args.routing)
        ryu = start_ryu(args.ryu_app, args.routing, outdir, args.controller_port,
                        args.ryu_manager)

    net = bwm = None
    servers, clients = [], []
    summary = {'topology': args.topology, 'routing': args.routing,
               'exp': args.exp, 'bw_mbps': args.bw, 'size': args.size,
               'hosts_per_switch': args.hps, 'fail_link': None,
               't0': None, 't_fail': None, 't_end': None,
               'total_fct': None, 'flows': 0, 'flows_missing': 0}
    try:
        # 1) Inicializacao ------------------------------------------------
        topo = FabricTopo(name=args.topology, hps=args.hps, bw=args.bw)
        net = Mininet(topo=topo, link=TCLink, autoSetMacs=True, build=False,
                      switch=partial(OVSSwitch, protocols='OpenFlow13'),
                      controller=None)
        net.addController('c0', controller=RemoteController,
                          ip=args.controller_ip, port=args.controller_port)
        net.build()
        net.start()
        disable_ipv6(net)

        # 2) Descoberta ---------------------------------------------------
        info('*** Aguardando descoberta de topologia (%ds)\n' % args.discovery_wait)
        time.sleep(args.discovery_wait)
        for attempt in range(3):
            loss = net.pingAll()
            if loss == 0:
                break
            warning('*** pingAll com %.0f%% de perda (tentativa %d)\n'
                    % (loss, attempt + 1))
            time.sleep(3)
        else:
            raise RuntimeError('pingAll nao chegou a 0%% de perda; veja %s/ryu.log'
                               % outdir)
        if args.cli:
            CLI(net)

        # 3) Monitoramento (bwm-ng em background, interfaces dos switches) --
        ifaces = [i for s in net.switches for i in s.intfNames() if i != 'lo']
        cmd = ['bwm-ng', '-o', 'csv', '-t', '1000', '-u', 'bytes',
               '-T', 'rate', '-I', ','.join(ifaces)]
        if shutil.which('stdbuf'):
            cmd = ['stdbuf', '-oL'] + cmd
        bwm_out = open(os.path.join(outdir, 'bwm.csv'), 'w')
        bwm = subprocess.Popen(cmd, stdout=bwm_out, stderr=subprocess.DEVNULL)
        time.sleep(2)

        # 4) Estresse: iperf todos-para-todos -------------------------------
        client_sh = os.path.join(outdir, 'client.sh')
        write_client_script(client_sh)
        for h in net.hosts:
            servers.append(h.popen(['iperf', '-s', '-p', str(IPERF_PORT)],
                                   stdout=subprocess.DEVNULL,
                                   stderr=subprocess.DEVNULL,
                                   stdin=subprocess.DEVNULL))
        time.sleep(1)
        t0 = time.time()
        summary['t0'] = t0
        info('*** Iniciando %d fluxos de %s (todos-para-todos)\n'
             % (len(net.hosts) * (len(net.hosts) - 1), args.size))
        for src in net.hosts:
            for dst in net.hosts:
                if src is dst:
                    continue
                prefix = os.path.join(flowdir, '%s_%s' % (src.name, dst.name))
                clients.append(src.popen(
                    ['bash', client_sh, dst.IP(), str(IPERF_PORT), args.size, prefix],
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                    stdin=subprocess.DEVNULL))

        # 5) Experimento selecionado ----------------------------------------
        a, b = FAIL_LINK[args.topology]
        failed = False
        while any(p.poll() is None for p in clients):
            now = time.time()
            if args.exp == 2 and not failed and now - t0 >= args.fail_at:
                info('*** [exp2] derrubando enlace %s-%s em t=%.1fs\n'
                     % (a, b, now - t0))
                summary['t_fail'] = time.time()
                net.configLinkStatus(a, b, 'down')
                summary['fail_link'] = '%s-%s' % (a, b)
                failed = True
            if now - t0 > args.timeout:
                warning('*** timeout de %ds; encerrando fluxos restantes\n'
                        % args.timeout)
                break
            time.sleep(0.2)
        if args.exp == 2 and not failed:
            warning('*** Os fluxos terminaram antes de --fail-at=%ds: falha NAO '
                    'injetada. Use --size maior ou --fail-at menor.\n' % args.fail_at)
        time.sleep(3)                        # ultimas amostras do bwm-ng
        summary['t_end'] = time.time()

        flows, missing = collect_flows(flowdir, t0)
        summary['flows'] = len(flows)
        summary['flows_missing'] = len(missing)
        if flows:
            summary['total_fct'] = max(f['end'] for f in flows)
            summary['mean_fct'] = sum(f['fct'] for f in flows) / len(flows)
            summary['max_flow_fct'] = max(f['fct'] for f in flows)
        with open(os.path.join(outdir, 'flows.csv'), 'w') as f:
            f.write('src,dst,start_s,end_s,fct_s\n')
            for fl in flows:
                f.write('%s,%s,%.3f,%.3f,%.3f\n' % (fl['src'], fl['dst'],
                                                     fl['start'], fl['end'], fl['fct']))
        info('*** %d fluxos concluidos (%d sem resultado). Tempo total: %s s\n'
             % (len(flows), len(missing),
                '%.2f' % summary['total_fct'] if flows else 'n/d'))
    finally:
        # 6) Finalizacao ------------------------------------------------------
        info('*** Encerrando processos\n')
        for p in clients + servers:
            if p.poll() is None:
                p.terminate()
        subprocess.call(['pkill', '-x', 'iperf'], stderr=subprocess.DEVNULL)
        if bwm:
            bwm.terminate()
            bwm.wait()
        if net:
            net.stop()
        if ryu:
            ryu.terminate()
            try:
                ryu.wait(5)
            except subprocess.TimeoutExpired:
                ryu.kill()
        with open(os.path.join(outdir, 'summary.json'), 'w') as f:
            json.dump(summary, f, indent=2)
        info('*** Resultados em %s\n' % outdir)
    if not summary['flows']:
        error('*** Nenhum fluxo concluido: execucao invalida.\n')
        sys.exit(2)
    if args.exp == 2 and not summary['t_fail']:
        error('*** Falha nao injetada (fluxos terminaram antes de %ds): execucao '
              'invalida para o exp. 2.\n' % args.fail_at)
        sys.exit(3)


def parse_args():
    p = argparse.ArgumentParser(description='Experimentos SDN (FCT e falhas)')
    p.add_argument('--topology', choices=['torus', 'spineleaf'], required=True)
    p.add_argument('--routing', choices=['ospf', 'ecmp'], required=True)
    p.add_argument('--exp', type=int, choices=[1, 2], required=True)
    p.add_argument('--size', default='5M', help='bloco por fluxo (iperf -n), ex.: 5M')
    p.add_argument('--bw', type=float, default=10, help='banda dos enlaces (Mbps)')
    p.add_argument('--hps', type=int, default=None,
                   help='hosts por switch de borda (padrao: torus=1, spineleaf=2)')
    p.add_argument('--fail-at', type=float, default=20, dest='fail_at',
                   help='instante da falha no exp 2 (s apos o inicio do estresse)')
    p.add_argument('--discovery-wait', type=float, default=12, dest='discovery_wait')
    p.add_argument('--timeout', type=float, default=600, help='limite do estresse (s)')
    p.add_argument('--outdir', default=os.path.join(HERE, 'results'))
    p.add_argument('--controller-ip', default='127.0.0.1', dest='controller_ip')
    p.add_argument('--controller-port', type=int, default=6653, dest='controller_port')
    p.add_argument('--ryu-app', default=os.path.join(HERE, 'sdn_controller.py'),
                   dest='ryu_app')
    p.add_argument('--ryu-manager', default=shutil.which('ryu-manager'),
                   dest='ryu_manager', help='caminho do ryu-manager')
    p.add_argument('--no-ryu', action='store_true', dest='no_ryu',
                   help='nao iniciar o Ryu (controlador externo ja rodando)')
    p.add_argument('--cli', action='store_true', help='abre o CLI antes do estresse')
    return p.parse_args()


if __name__ == '__main__':
    if os.geteuid() != 0:
        sys.exit('Execute com sudo.')
    setLogLevel('info')
    run(parse_args())
