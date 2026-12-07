#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Controlador Ryu - Trabalho SDN Parte 2
Roteamento dinamico (OSPF / ECMP) sobre grafo NetworkX + tolerancia a falhas.

Execucao (o metodo de roteamento vem da variavel de ambiente SDN_ROUTING):

    SDN_ROUTING=ecmp SDN_LOG=eventos.log \
        ryu-manager --observe-links sdn_controller.py

Visao geral
-----------
1. Descoberta: ryu.topology (--observe-links) emite EventSwitchEnter /
   EventLinkAdd / EventLinkDelete. A cada evento o grafo dirigido self.G
   (NetworkX) e reconstruido: no = dpid do switch, aresta u->v com o
   atributo 'port' = porta de saida de u em direcao a v.
2. Hosts: aprendidos por Packet-In, somente em portas de BORDA (portas que
   nao sao enlaces entre switches).  ARP / destino desconhecido e inundado
   apenas pelas portas de borda -> sem loops, mesmo na malha Torus.
3. Roteamento: find_route() usa
     - OSPF: primeiro menor caminho (ordem lexicografica, deterministico);
     - ECMP: todos os menores caminhos + escolha por hash (get_route_ecmp).
4. Instalacao proativa: install_path() instala, de tras para frente, uma
   regra (eth_src, eth_dst -> output) em cada switch do caminho.
5. Falhas: EventOFPPortStatus -> remove as arestas do grafo, apaga com
   OFPFC_DELETE as regras dos caminhos que usavam o enlace e reinstala
   imediatamente caminhos alternativos (recalculo imediato de rotas).
"""
import os
import time
import zlib

import networkx as nx

from ryu.base import app_manager
from ryu.controller import ofp_event
from ryu.controller.handler import (CONFIG_DISPATCHER, MAIN_DISPATCHER,
                                    DEAD_DISPATCHER, set_ev_cls)
from ryu.ofproto import ofproto_v1_3
from ryu.lib.packet import packet, ethernet, ether_types
from ryu.topology import event
from ryu.topology.api import get_switch, get_link

PRIO_TABLE_MISS = 0
PRIO_PATH = 10
BROADCAST = 'ff:ff:ff:ff:ff:ff'


def get_route_ecmp(switch_in, switch_out, paths):
    """Escolhe um dos menores caminhos por hash de (origem, destino).

    Usa crc32 (inteiro, deterministico entre execucoes) em vez do hash()
    embutido, para que os experimentos sejam reprodutiveis.
    """
    path = None
    if paths:
        hash_val = zlib.crc32(("%d-%d" % (switch_in, switch_out)).encode())
        choice = hash_val % len(paths)
        path = sorted(paths)[choice]
    return path


def is_multicast(mac):
    return int(mac.split(':')[0], 16) & 1 == 1


class SdnRouting(app_manager.RyuApp):
    OFP_VERSIONS = [ofproto_v1_3.OFP_VERSION]

    def __init__(self, *args, **kwargs):
        super(SdnRouting, self).__init__(*args, **kwargs)
        self.method = os.environ.get('SDN_ROUTING', 'ospf').lower()
        self.logfile = os.environ.get('SDN_LOG')
        self.G = nx.DiGraph()        # grafo de switches
        self.datapaths = {}          # dpid -> datapath
        self.hosts = {}              # mac -> (dpid, porta de borda)
        self.paths = {}              # (mac_src, mac_dst) -> {'path', 'hops'}
        self.port_neighbor = {}      # (dpid, porta) -> dpid vizinho
        self.edge_port = {}          # (u, v) -> porta de u que leva a v
        self.down_ports = set()      # {(dpid, porta)} com enlace caido
        self.log_event('CONTROLLER_START', method=self.method)

    # ------------------------------------------------------------------
    # Utilitarios
    # ------------------------------------------------------------------
    def log_event(self, name, **kw):
        """Registra evento com timestamp (usado na analise de recuperacao)."""
        msg = "%.6f %s %s" % (time.time(), name,
                              " ".join("%s=%s" % kv for kv in sorted(kw.items())))
        self.logger.info(msg)
        if self.logfile:
            with open(self.logfile, 'a') as f:
                f.write(msg + "\n")

    def is_edge_port(self, dpid, port):
        key = (dpid, port)
        return key not in self.port_neighbor and key not in self.down_ports

    def edge_ports(self, dpid):
        """Portas de um switch que levam a hosts (nao a outros switches)."""
        sws = get_switch(self, dpid)
        if not sws:
            return []
        ofp = self.datapaths[dpid].ofproto
        return [p.port_no for p in sws[0].ports
                if p.port_no < ofp.OFPP_MAX and self.is_edge_port(dpid, p.port_no)]

    # ------------------------------------------------------------------
    # Conexao dos switches
    # ------------------------------------------------------------------
    @set_ev_cls(ofp_event.EventOFPSwitchFeatures, CONFIG_DISPATCHER)
    def switch_features_handler(self, ev):
        dp = ev.msg.datapath
        ofp, parser = dp.ofproto, dp.ofproto_parser
        # table-miss: o que nao casar vai ao controlador
        match = parser.OFPMatch()
        actions = [parser.OFPActionOutput(ofp.OFPP_CONTROLLER, ofp.OFPCML_NO_BUFFER)]
        self.add_flow(dp, PRIO_TABLE_MISS, match, actions)

    @set_ev_cls(ofp_event.EventOFPStateChange, [MAIN_DISPATCHER, DEAD_DISPATCHER])
    def state_change_handler(self, ev):
        dp = ev.datapath
        if ev.state == MAIN_DISPATCHER:
            self.datapaths[dp.id] = dp
        elif ev.state == DEAD_DISPATCHER:
            self.datapaths.pop(dp.id, None)

    def add_flow(self, dp, priority, match, actions):
        ofp, parser = dp.ofproto, dp.ofproto_parser
        inst = [parser.OFPInstructionActions(ofp.OFPIT_APPLY_ACTIONS, actions)]
        dp.send_msg(parser.OFPFlowMod(datapath=dp, priority=priority,
                                      match=match, instructions=inst))

    def delete_flow(self, dp, src, dst):
        """OFPFC_DELETE das regras (eth_src, eth_dst) em um switch."""
        ofp, parser = dp.ofproto, dp.ofproto_parser
        match = parser.OFPMatch(eth_src=src, eth_dst=dst)
        dp.send_msg(parser.OFPFlowMod(datapath=dp, command=ofp.OFPFC_DELETE,
                                      out_port=ofp.OFPP_ANY,
                                      out_group=ofp.OFPG_ANY, match=match))

    # ------------------------------------------------------------------
    # Descoberta de topologia -> grafo NetworkX
    # ------------------------------------------------------------------
    @set_ev_cls([event.EventSwitchEnter, event.EventSwitchLeave,
                 event.EventLinkAdd, event.EventLinkDelete])
    def topology_change_handler(self, ev):
        self.rebuild_graph()

    def rebuild_graph(self):
        G = nx.DiGraph()
        for sw in get_switch(self, None):
            G.add_node(sw.dp.id)
        for link in get_link(self, None):
            u, v = link.src.dpid, link.dst.dpid
            pu, pv = link.src.port_no, link.dst.port_no
            # memoria de vizinhanca (mantida mesmo se o enlace cair)
            self.port_neighbor[(u, pu)] = v
            self.port_neighbor[(v, pv)] = u
            self.edge_port[(u, v)] = pu
            self.edge_port[(v, u)] = pv
            if (u, pu) in self.down_ports or (v, pv) in self.down_ports:
                continue
            G.add_edge(u, v, port=pu)
        self.G = G
        self.logger.info("grafo: %d switches, %d arestas dirigidas",
                         G.number_of_nodes(), G.number_of_edges())

    # ------------------------------------------------------------------
    # Roteamento
    # ------------------------------------------------------------------
    def find_route(self, switch_in, switch_out, method=None):
        """Retorna lista de dpids de switch_in ate switch_out (ou None)."""
        method = method or self.method
        if switch_in == switch_out:
            return [switch_in]
        try:
            paths = [list(p) for p in
                     nx.all_shortest_paths(self.G, switch_in, switch_out)]
        except (nx.NetworkXNoPath, nx.NodeNotFound):
            return None
        if method == 'ecmp':
            return get_route_ecmp(switch_in, switch_out, paths)
        return sorted(paths)[0]          # OSPF: primeiro menor caminho

    def install_path(self, src, dst, path, dst_port):
        """Instala (de tras para frente) as regras do caminho em cada switch."""
        out_ports, hops = [], []
        for i, dpid in enumerate(path):
            if i < len(path) - 1:
                out = self.G[dpid][path[i + 1]]['port']
                hops.append((dpid, out))
            else:
                out = dst_port
            out_ports.append((dpid, out))
        for dpid, out in reversed(out_ports):
            dp = self.datapaths[dpid]
            parser = dp.ofproto_parser
            match = parser.OFPMatch(eth_src=src, eth_dst=dst)
            self.add_flow(dp, PRIO_PATH, match, [parser.OFPActionOutput(out)])
        self.paths[(src, dst)] = {'path': path, 'hops': hops}
        self.logger.debug("path %s->%s: %s (%s)", src, dst, path, self.method)

    # ------------------------------------------------------------------
    # Packet-In
    # ------------------------------------------------------------------
    @set_ev_cls(ofp_event.EventOFPPacketIn, MAIN_DISPATCHER)
    def packet_in_handler(self, ev):
        msg = ev.msg
        dp = msg.datapath
        in_port = msg.match['in_port']
        eth = packet.Packet(msg.data).get_protocol(ethernet.ethernet)
        # so ARP e IPv4 interessam (ignora LLDP, IPv6, etc.)
        if eth is None or eth.ethertype not in (ether_types.ETH_TYPE_ARP,
                                                ether_types.ETH_TYPE_IP):
            return
        if not self.port_neighbor:       # descoberta de links ainda nao terminou
            return
        src, dst = eth.src, eth.dst
        edge = self.is_edge_port(dp.id, in_port)

        # aprende o host somente em porta de borda
        if edge and self.hosts.get(src) != (dp.id, in_port):
            self.hosts[src] = (dp.id, in_port)
            self.logger.info("host %s em s%d porta %d", src, dp.id, in_port)

        if src in self.hosts and dst in self.hosts:
            self.forward_known(msg, dp, in_port, src, dst)
        elif edge and (dst == BROADCAST
                       or (not is_multicast(dst) and dst not in self.hosts)):
            self.flood_edge(msg, dp, in_port)    # ARP / destino desconhecido
        # demais casos: descarta

    def forward_known(self, msg, dp, in_port, src, dst):
        src_sw, _ = self.hosts[src]
        dst_sw, dst_port = self.hosts[dst]
        path = self.find_route(src_sw, dst_sw)
        if path is None:
            self.log_event('NO_PATH', src=src, dst=dst)
            return
        self.install_path(src, dst, path, dst_port)

        # entrega o pacote que gerou o Packet-In (Packet-Out)
        out_port = self.out_port_at(dp.id, path, dst_sw, dst_port)
        if out_port is None:
            return
        ofp, parser = dp.ofproto, dp.ofproto_parser
        data = msg.data if msg.buffer_id == ofp.OFP_NO_BUFFER else None
        dp.send_msg(parser.OFPPacketOut(
            datapath=dp, buffer_id=msg.buffer_id, in_port=in_port,
            actions=[parser.OFPActionOutput(out_port)], data=data))

    def out_port_at(self, dpid, path, dst_sw, dst_port):
        if dpid in path:
            i = path.index(dpid)
            return dst_port if i == len(path) - 1 else self.G[dpid][path[i + 1]]['port']
        alt = self.find_route(dpid, dst_sw)      # Packet-In em switch fora do caminho
        if alt is None:
            return None
        return dst_port if len(alt) == 1 else self.G[dpid][alt[1]]['port']

    def flood_edge(self, msg, in_dp, in_port):
        """Inunda o pacote apenas pelas portas de borda de todos os switches."""
        for dpid, dp in self.datapaths.items():
            ports = self.edge_ports(dpid)
            if dpid == in_dp.id:
                ports = [p for p in ports if p != in_port]
            if not ports:
                continue
            ofp, parser = dp.ofproto, dp.ofproto_parser
            dp.send_msg(parser.OFPPacketOut(
                datapath=dp, buffer_id=ofp.OFP_NO_BUFFER,
                in_port=ofp.OFPP_CONTROLLER,
                actions=[parser.OFPActionOutput(p) for p in ports],
                data=msg.data))

    # ------------------------------------------------------------------
    # Tolerancia a falhas
    # ------------------------------------------------------------------
    @set_ev_cls(ofp_event.EventOFPPortStatus, MAIN_DISPATCHER)
    def port_status_handler(self, ev):
        msg = ev.msg
        dp = msg.datapath
        ofp = dp.ofproto
        port_no = msg.desc.port_no
        if port_no >= ofp.OFPP_MAX:
            return
        down = bool(msg.desc.state & ofp.OFPPS_LINK_DOWN) \
            or bool(msg.desc.config & ofp.OFPPC_PORT_DOWN) \
            or msg.reason == ofp.OFPPR_DELETE
        key = (dp.id, port_no)
        if down:
            if key in self.down_ports:       # o outro extremo ja tratou
                return
            self.handle_port_down(dp.id, port_no)
        else:
            if key in self.down_ports:
                self.down_ports.discard(key)
                self.log_event('PORT_UP', dpid=dp.id, port=port_no)
            # o enlace volta ao grafo via EventLinkAdd (LLDP)

    def handle_port_down(self, dpid, port_no):
        t0 = time.time()
        failed = {(dpid, port_no)}
        peer = self.port_neighbor.get((dpid, port_no))
        if peer is not None:
            peer_port = self.edge_port.get((peer, dpid))
            if peer_port is not None:
                failed.add((peer, peer_port))
            for u, v in ((dpid, peer), (peer, dpid)):    # atualiza o grafo
                if self.G.has_edge(u, v):
                    self.G.remove_edge(u, v)
        self.down_ports.update(failed)

        # caminhos que usavam o enlace
        affected = [k for k, e in self.paths.items()
                    if any(h in failed for h in e['hops'])]
        self.log_event('LINK_DOWN', dpid=dpid, port=port_no, peer=peer,
                       affected=len(affected))

        # 1) limpa fluxos rompidos (OFPFC_DELETE) em todos os switches do caminho
        for k in affected:
            for sw in self.paths[k]['path']:
                if sw in self.datapaths:
                    self.delete_flow(self.datapaths[sw], k[0], k[1])
        self.log_event('FLOWS_DELETED', n=len(affected))

        # 2) recalcula e reinstala imediatamente rotas alternativas
        ok = 0
        for k in affected:
            del self.paths[k]
            src, dst = k
            if src in self.hosts and dst in self.hosts:
                path = self.find_route(self.hosts[src][0], self.hosts[dst][0])
                if path:
                    self.install_path(src, dst, path, self.hosts[dst][1])
                    ok += 1
                else:
                    self.log_event('NO_PATH', src=src, dst=dst)
        self.log_event('ROUTES_REINSTALLED', ok=ok, total=len(affected),
                       elapsed_ms="%.2f" % ((time.time() - t0) * 1000))
