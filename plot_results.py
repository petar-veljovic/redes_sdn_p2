#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
plot_results.py - gera os graficos do relatorio a partir de results/

  python3 plot_results.py --results results --out figures

Saidas (PNG 300 dpi + PDF vetorial):
  - <topologia>_<roteamento>_exp<N>_throughput.*  : vazao x tempo, todos os
    switches no mesmo grafico (exp 2 marca a falha e os eventos do controlador)
  - exp1_fct_bar.*                                : barras do FCT total (4 combinacoes)
  - exp2_metrics.csv                              : metricas de recuperacao
"""
import argparse
import json
import os
from collections import defaultdict

import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt

TOPO_NAME = {'torus': 'Torus 3x3', 'spineleaf': 'Spine-Leaf'}
ORDER = [('torus', 'ospf'), ('torus', 'ecmp'), ('spineleaf', 'ospf'), ('spineleaf', 'ecmp')]

plt.rcParams.update({'font.size': 10, 'axes.grid': True, 'grid.alpha': 0.3,
                     'figure.dpi': 100, 'savefig.dpi': 300})


def load_bwm(path):
    """{switch: {timestamp: bytes/s transmitidos pelas portas do switch}}"""
    data = defaultdict(lambda: defaultdict(float))
    with open(path) as f:
        for line in f:
            parts = line.strip().split(';')
            if len(parts) < 5:
                continue
            try:
                ts = float(parts[0])
                out_bytes = float(parts[2])      # bytes_out (por segundo)
            except ValueError:
                continue                          # cabecalho / linha invalida
            iface = parts[1]
            if '-eth' not in iface:
                continue                          # ignora 'total', 'lo', ...
            data[iface.split('-')[0]][ts] += out_bytes
    return data


def load_events(path):
    ev = []
    if os.path.exists(path):
        for line in open(path):
            p = line.split()
            if len(p) >= 2:
                ev.append((float(p[0]), p[1], p[2:]))
    return ev


def sw_num(s):
    return int(s[1:])


def save(fig, base):
    fig.savefig(base + '.png', bbox_inches='tight')
    fig.savefig(base + '.pdf', bbox_inches='tight')
    plt.close(fig)


def plot_throughput(rundir, summary, outdir):
    bwm = os.path.join(rundir, 'bwm.csv')
    if not os.path.exists(bwm) or not summary.get('t0'):
        return None
    data = load_bwm(bwm)
    t0, t_end = summary['t0'], summary['t_end'] or 0
    name = os.path.basename(rundir.rstrip('/'))
    fig, ax = plt.subplots(figsize=(8, 4.2))
    agg = defaultdict(float)
    for sw in sorted(data, key=sw_num):
        pts = sorted((ts - t0, b * 8 / 1e6) for ts, b in data[sw].items()
                     if t0 - 1 <= ts <= t_end + 1)
        if not pts:
            continue
        ax.plot([p[0] for p in pts], [p[1] for p in pts], lw=1.2, label=sw)
        for x, y in pts:
            agg[x] += y
    if summary.get('t_fail'):
        tf = summary['t_fail'] - t0
        ax.axvline(tf, color='red', ls='--', lw=1.6,
                   label='falha %s (t=%.0fs)' % (summary['fail_link'], tf))
        for t, evname, _ in load_events(os.path.join(rundir, 'controller_events.log')):
            if evname == 'ROUTES_REINSTALLED' and t >= summary['t_fail']:
                ax.axvline(t - t0, color='green', ls=':', lw=1.6,
                           label='rotas reinstaladas')
                break
    ax.set_xlabel('Tempo (s)')
    ax.set_ylabel('Vazao de saida por switch (Mbps)')
    ax.set_title('%s - %s - Exp. %d' % (TOPO_NAME[summary['topology']],
                                        summary['routing'].upper(), summary['exp']))
    ax.legend(ncol=2, fontsize=8, loc='center left', bbox_to_anchor=(1.01, 0.5))
    ax.set_xlim(left=-1)
    save(fig, os.path.join(outdir, name + '_throughput'))
    return agg


def exp2_metrics(rundir, summary, agg):
    """Queda e recuperacao da vazao agregada + tempos medidos no controlador."""
    t0, tf = summary['t0'], summary['t_fail'] - summary['t0']
    pre = [v for x, v in agg.items() if tf - 8 <= x < tf]
    post = sorted((x, v) for x, v in agg.items() if x >= tf)
    if not pre or not post:
        return None
    pre_mean = sum(pre) / len(pre)
    window = [(x, v) for x, v in post if x <= tf + 15] or post
    t_min, v_min = min(window, key=lambda p: p[1])
    rec = next((x - tf for x, v in post if x >= t_min and v >= 0.9 * pre_mean), None)
    ev = load_events(os.path.join(rundir, 'controller_events.log'))
    t_down = next((t for t, n, _ in ev if n == 'LINK_DOWN'), None)
    t_re = next((t for t, n, _ in ev if n == 'ROUTES_REINSTALLED'), None)
    affected = next((int(a.split('=')[1]) for t, n, r in ev if n == 'LINK_DOWN'
                     for a in r if a.startswith('affected=')), '')
    return {
        'topology': summary['topology'], 'routing': summary['routing'],
        'pre_fail_mean_mbps': round(pre_mean, 2), 'min_after_fail_mbps': round(v_min, 2),
        'drop_pct': round(100 * (1 - v_min / pre_mean), 1) if pre_mean else '',
        'recovery_s_(90pct)': round(rec, 1) if rec is not None else 'nao_recuperou',
        'detect_delay_ms': round((t_down - summary['t_fail']) * 1000, 1) if t_down else '',
        'controller_reroute_ms': round((t_re - t_down) * 1000, 2) if t_down and t_re else '',
        'flows_rerouted': affected,
    }


def plot_fct_bars(summaries, outdir):
    labels, vals = [], []
    for topo, routing in ORDER:
        s = summaries.get((topo, routing, 1))
        if s and s.get('total_fct'):
            labels.append('%s\n%s' % (TOPO_NAME[topo], routing.upper()))
            vals.append(s['total_fct'])
    if not vals:
        return
    fig, ax = plt.subplots(figsize=(6, 4))
    bars = ax.bar(labels, vals, color=['#4C72B0', '#55A868', '#C44E52', '#8172B2'][:len(vals)])
    for b, v in zip(bars, vals):
        ax.text(b.get_x() + b.get_width() / 2, v, '%.1f' % v, ha='center', va='bottom')
    ax.set_ylabel('Tempo de conclusao dos fluxos - FCT (s)')
    ax.set_title('Experimento 1: FCT todos-para-todos')
    ax.grid(axis='x', visible=False)
    save(fig, os.path.join(outdir, 'exp1_fct_bar'))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--results', default='results')
    ap.add_argument('--out', default='figures')
    args = ap.parse_args()
    os.makedirs(args.out, exist_ok=True)

    summaries, metrics = {}, []
    for d in sorted(os.listdir(args.results)):
        rundir = os.path.join(args.results, d)
        sp = os.path.join(rundir, 'summary.json')
        if not os.path.exists(sp):
            continue
        s = json.load(open(sp))
        summaries[(s['topology'], s['routing'], s['exp'])] = s
        agg = plot_throughput(rundir, s, args.out)
        if s['exp'] == 2 and s.get('t_fail') and agg:
            m = exp2_metrics(rundir, s, agg)
            if m:
                metrics.append(m)
    plot_fct_bars(summaries, args.out)
    if metrics:
        path = os.path.join(args.out, 'exp2_metrics.csv')
        with open(path, 'w') as f:
            f.write(','.join(metrics[0].keys()) + '\n')
            for m in metrics:
                f.write(','.join(str(v) for v in m.values()) + '\n')
        print('metricas ->', path)
    print('graficos em', args.out)


if __name__ == '__main__':
    main()
