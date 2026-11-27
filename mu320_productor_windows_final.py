#!/usr/bin/env python3
"""Productor MU320 Windows: PTP L2/P2P experimental, SV y Kafka. Sin NTP.
No modifica el reloj Windows, no anuncia GM. Usar solo en red de laboratorio autorizada.
"""
from __future__ import annotations

import argparse
import ctypes as C
import json
import os
import re
import struct
import subprocess
import sys
import time
import socket
import ssl
import threading
import queue
import math
import heapq
import ctypes.util
import uuid
import statistics
from collections import deque
from datetime import datetime, timezone, timedelta
from collections import Counter
from pathlib import Path

MAC_DST = bytes.fromhex('010ccd040117')
SV_ETHERTYPE = 0x88BA
APPID = 0x4001
SV_ID = b'MU01_MU01'
VLAN_TYPES = {0x8100, 0x88A8, 0x9100}
HZ = 4800
NS = 1_000_000_000
SAMPLES_STRUCT = struct.Struct('>' + 'iI' * 8)
PCAP_ERRBUF = 256


def tlv(buf, pos, end):
    if pos + 2 > end:
        raise ValueError('TLV incompleto')
    tag = buf[pos]
    length = buf[pos + 1]
    pos += 2
    if length & 0x80:
        count = length & 0x7f
        if count == 0 or count > 4 or pos + count > end:
            raise ValueError('longitud BER invalida')
        length = int.from_bytes(buf[pos:pos + count], 'big')
        pos += count
    stop = pos + length
    if stop > end:
        raise ValueError('TLV fuera de limites')
    return tag, pos, stop


def decode_sv(frame: bytes):
    """Decodifica el flujo MU01_MU01, un ASDU 9-2LE PhsMeas1.

    Retorna lista de ASDUs del flujo configurado.
    Cada elemento es una tupla: (smpCnt, smpSynch, offsets_ns, currents_4,
    voltages_4, quality_8, sample_timestamp_utc_ns, confRev).
    """
    size = len(frame)
    if size < 40 or frame[:6] != MAC_DST:
        return []
    typ = struct.unpack_from('>H', frame, 12)[0]
    pos = 14
    tags = 0
    while typ in VLAN_TYPES:
        if pos + 4 > size or tags >= 2:
            raise ValueError('VLAN incompleta')
        typ = struct.unpack_from('>H', frame, pos + 2)[0]
        pos += 4
        tags += 1
    if typ != SV_ETHERTYPE:
        return []
    if pos + 8 > size:
        raise ValueError('cabecera SV incompleta')
    appid, length = struct.unpack_from('>HH', frame, pos)
    if appid != APPID:
        return []
    limit = pos + length
    if limit > size:
        raise ValueError("trama SV truncada")
    if length < 8 or limit <= pos + 8:
        raise ValueError('longitud SV invalida')
    tag, a, z = tlv(frame, pos + 8, limit)
    if tag != 0x60:
        raise ValueError('falta savPDU')
    seq = None
    while a < z:
        t, v, e = tlv(frame, a, z)
        if t == 0xA2:
            seq = (v, e)
        a = e
    if seq is None:
        raise ValueError('falta seqASDU')
    a, z = seq
    results = []
    while a < z:
        t, v, e = tlv(frame, a, z)
        if t != 0x30:
            raise ValueError('ASDU invalida')
        sv_id = None
        cnt = None
        sync = None
        sample_start = None
        conf_rev = None
        native_utc_ns = None
        a = e
        p = v
        while p < e:
            t, v2, e2 = tlv(frame, p, e)
            if t == 0x80:
                sv_id = frame[v2:e2]
            elif t == 0x82:
                cnt = int.from_bytes(frame[v2:e2], 'big')
            elif t == 0x83:
                conf_rev = int.from_bytes(frame[v2:e2], 'big')
            elif t == 0x85:
                sync = int.from_bytes(frame[v2:e2], 'big')
            elif t == 0x87:
                if e2 - v2 != 64:
                    raise ValueError('PhsMeas1 no mide 64 bytes')
                sample_start = v2
            elif t == 0x84 and e2 - v2 == 8:
                # IEC 61850 UtcTime: segundos desde epoch + fraccion de 24 bits.
                seconds = int.from_bytes(frame[v2:v2 + 4], 'big')
                fraction = int.from_bytes(frame[v2 + 4:v2 + 7], 'big')
                native_utc_ns = seconds * NS + fraction * NS // (1 << 24)
            p = e2
        if sv_id != SV_ID:
            continue
        if cnt is None or sync is None or sample_start is None:
            raise ValueError('ASDU sin campo obligatorio')
        words = SAMPLES_STRUCT.unpack_from(frame, sample_start)
        currents = tuple(words[i] * 0.001 for i in (0, 2, 4, 6))
        voltages = tuple(words[i] * 0.01 for i in (8, 10, 12, 14))
        quality = tuple(words[i] for i in range(1, 16, 2))
        offset_ns = cnt * NS // HZ
        results.append((cnt, sync, offset_ns, currents, voltages, quality, native_utc_ns, conf_rev))


    return results


class PcapHeader(C.Structure):
    class TimeVal(C.Structure):
        _fields_ = [('tv_sec', C.c_long), ('tv_usec', C.c_long)]
    _fields_ = [('ts', TimeVal), ('caplen', C.c_uint32), ('length', C.c_uint32)]


class BpfProgram(C.Structure):
    _fields_ = [('bf_len', C.c_uint), ('bf_insns', C.c_void_p)]


class PcapStats(C.Structure):
    _fields_ = [('ps_recv', C.c_uint32), ('ps_drop', C.c_uint32), ('ps_ifdrop', C.c_uint32)]


class LiveCapture:
    def __init__(self, interface_guid, buffer_mb=64):
        self.handle = None
        self.dll_dirs = []
        path = Path(os.environ.get('WINDIR', 'C:/Windows')) / 'System32' / 'Npcap'
        try:
            if sys.platform == 'win32':
                if path.exists() and hasattr(os, 'add_dll_directory'):
                    self.dll_dirs.append(os.add_dll_directory(str(path)))
                self.dll = C.CDLL('wpcap.dll')
            else:
                self.dll = C.CDLL(C.util.find_library('pcap') or 'libpcap.so.1')
        except (OSError, AttributeError) as exc:
            raise RuntimeError(
                'No se pudo cargar el controlador de captura Ethernet (Npcap/libpcap). '
                'Los contadores multicast de Windows NO contienen valores SV y '
                'no se pueden decodificar. Puedes ejecutar --mode nic para medir '
                'solo la tasa de la tarjeta; live requiere un controlador de '
                'captura autorizado. Error: ' + str(exc)
            ) from exc
        lib = self.dll
        def fn(name, result, *types):
            obj = getattr(lib, name)
            obj.argtypes = types
            obj.restype = result
            return obj
        self.create = fn('pcap_create', C.c_void_p, C.c_char_p, C.c_void_p)
        self.snap = fn('pcap_set_snaplen', C.c_int, C.c_void_p, C.c_int)
        self.promisc = fn('pcap_set_promisc', C.c_int, C.c_void_p, C.c_int)
        self.timeout = fn('pcap_set_timeout', C.c_int, C.c_void_p, C.c_int)
        self.buffer = fn('pcap_set_buffer_size', C.c_int, C.c_void_p, C.c_int)
        self.activate = fn('pcap_activate', C.c_int, C.c_void_p)
        self.datalink = fn('pcap_datalink', C.c_int, C.c_void_p)
        self.compile = fn('pcap_compile', C.c_int, C.c_void_p, C.POINTER(BpfProgram), C.c_char_p, C.c_int, C.c_uint32)
        self.setfilter = fn('pcap_setfilter', C.c_int, C.c_void_p, C.POINTER(BpfProgram))
        self.freecode = fn('pcap_freecode', None, C.POINTER(BpfProgram))
        self.next_ex = fn('pcap_next_ex', C.c_int, C.c_void_p, C.POINTER(C.POINTER(PcapHeader)), C.POINTER(C.c_void_p))
        self.inject = fn('pcap_sendpacket', C.c_int, C.c_void_p, C.c_void_p, C.c_int)
        self.stats = fn('pcap_stats', C.c_int, C.c_void_p, C.POINTER(PcapStats))
        self.geterr = fn('pcap_geterr', C.c_char_p, C.c_void_p)
        self.closefn = fn('pcap_close', None, C.c_void_p)
        err = C.create_string_buffer(PCAP_ERRBUF)
        handle = self.create(interface_guid.encode('ascii'), C.cast(err, C.c_void_p))
        if not handle:
            raise RuntimeError('Npcap no pudo abrir interfaz: ' + err.value.decode(errors='replace'))
        self.handle = handle
        try:
            for name, fun, val in [('snaplen', self.snap, 65535), ('promiscuo', self.promisc, 1),
                                   ('timeout', self.timeout, 100), ('buffer', self.buffer, buffer_mb * 1024 * 1024)]:
                r = fun(handle, val)
                if r != 0:
                    raise RuntimeError('Npcap no acepto %s: %s' % (name, r))
            # HOST timestamps: kernel/software arrival UTC, not SV hardware timestamps.
            if sys.platform.startswith('linux'):
                stamp = fn('pcap_set_tstamp_type', C.c_int, C.c_void_p, C.c_int)
                if stamp(handle, 0) != 0:
                    raise RuntimeError('libpcap no acepta timestamp HOST')
            code = self.activate(handle)
            if code < 0:
                raise RuntimeError('pcap_activate fallo: ' + self.error())
            nonblock = fn('pcap_setnonblock', C.c_int, C.c_void_p, C.c_int, C.c_void_p)
            if nonblock(handle, 1, C.cast(err, C.c_void_p)) != 0:
                raise RuntimeError('pcap_setnonblock: ' + self.error())
            if self.datalink(handle) != 1:
                raise RuntimeError('La interfaz seleccionada no es Ethernet')
            bpf = BpfProgram()
            # El filtro MAC no depende de si las tramas llegan con VLAN.
            if self.compile(handle, C.byref(bpf), b'ether dst 01:0c:cd:04:01:17 or ether[12:2] = 0x88f7 or ether[16:2] = 0x88f7 or ether[20:2] = 0x88f7', 1, 0xffffffff) != 0:
                raise RuntimeError('Filtro BPF: ' + self.error())
            try:
                if self.setfilter(handle, C.byref(bpf)) != 0:
                    raise RuntimeError('Aplicar BPF: ' + self.error())
            finally:
                self.freecode(C.byref(bpf))
        except Exception:
            self.close()
            raise
    def error(self):
        b = self.geterr(self.handle)
        return (b or b'error Npcap').decode(errors='replace')
    def read(self, head, packet):
        return self.next_ex(self.handle, C.byref(head), C.byref(packet))
    def send(self, frame):
        buf = C.create_string_buffer(frame)
        before = time.time_ns()
        rc = self.inject(self.handle, C.cast(buf, C.c_void_p), len(frame))
        after = time.time_ns()
        if rc != 0: raise RuntimeError(self.error())
        return (before + after)//2, after-before
    def get_stats(self):
        stats = PcapStats()
        if self.stats(self.handle, C.byref(stats)) != 0:
            return None
        return stats.ps_recv, stats.ps_drop, stats.ps_ifdrop
    def close(self):
        if self.handle:
            self.closefn(self.handle)
            self.handle = None
        for d in self.dll_dirs:
            d.close()


BOGOTA = timezone(timedelta(hours=-5))

def powershell_json(script):
    cp = subprocess.run(['powershell.exe', '-NoProfile', '-NonInteractive',
                         '-Command', script], capture_output=True, text=True,
                        errors='replace', timeout=20)
    if cp.returncode:
        raise RuntimeError('Error PowerShell: ' + (cp.stderr or cp.stdout).strip())
    return json.loads(cp.stdout.strip())


def interfaces():
    r = powershell_json('Get-NetAdapter | Select-Object Name,InterfaceDescription,Status,LinkSpeed,InterfaceGuid,MacAddress | ConvertTo-Json -Compress')
    return r if isinstance(r, list) else [r]


def resolve_interface(requested):
    nics = interfaces()
    matched = [x for x in nics if str(x.get('Name', '')).casefold() == requested.casefold()
               and str(x.get('Status', '')).casefold() == 'up']
    if len(matched) != 1:
        raise RuntimeError('Interfaz no encontrada/activa: %s. Usa --list.' % requested)
    nic = matched[0]
    guid = str(nic['InterfaceGuid']).strip('{}')
    if not re.fullmatch(r'[0-9A-Fa-f-]{36}', guid):
        raise RuntimeError('GUID invalido: ' + guid)
    return nic, r'\Device\NPF_{' + guid + '}'



PTP_TYPES = {0:'Sync',1:'Delay_Req',2:'Pdelay_Req',3:'Pdelay_Resp',8:'Follow_Up',9:'Delay_Resp',10:'Pdelay_Resp_Follow_Up',11:'Announce',12:'Signaling',13:'Management'}

def ethernet(frame):
    if len(frame)<14: raise ValueError('Ethernet truncado')
    typ=int.from_bytes(frame[12:14],'big'); pos=14; tags=[]
    while typ in VLAN_TYPES:
        if len(frame)<pos+4 or len(tags)>=2: raise ValueError('VLAN invalida')
        tci=int.from_bytes(frame[pos:pos+2],'big'); tags.append((tci&4095,tci>>13))
        typ=int.from_bytes(frame[pos+2:pos+4],'big'); pos+=4
    return typ,pos,tags

def parse_ptp(frame):
    typ,pos,tags=ethernet(frame)
    if typ!=0x88f7: return None
    b=frame[pos:]
    if len(b)<34 or b[1]&15!=2: raise ValueError('PTP invalido/no v2')
    n=int.from_bytes(b[2:4],'big')
    if not 34<=n<=len(b): raise ValueError('longitud PTP invalida')
    b=b[:n]; k=b[0]&15; flags=int.from_bytes(b[6:8],'big')
    r={'type':PTP_TYPES.get(k,str(k)), 'domain':b[4], 'transport_specific':b[0]>>4,
       'leap61':bool(flags&1), 'leap59':bool(flags&2), 'source_mac':frame[6:12].hex(':'), 'destination_mac':frame[:6].hex(':'),
       'source_clock':b[20:28].hex(), 'source_port':int.from_bytes(b[28:30],'big'),
       'sequence':int.from_bytes(b[30:32],'big'), 'two_step':bool(flags&0x0200),
       'correction_ns':int.from_bytes(b[8:16],'big',signed=True)/65536,
       'vlan_tags':[{'vid':v,'pcp':q} for v,q in tags]}
    if k in (0,2,3,8,9,10,11) and n>=44:
        r['origin_seconds']=int.from_bytes(b[34:40],'big'); r['origin_nanoseconds']=int.from_bytes(b[40:44],'big')
    r['correction_scaled'] = int.from_bytes(b[8:16], 'big', signed=True)
    if k in (3,10) and n>=54:
        r['requesting_port_identity'] = b[44:54].hex()
    if k==11 and n>=64:
        r.update(grandmaster=b[53:61].hex(), utc_offset=int.from_bytes(b[44:46],'big',signed=True),
                 utc_offset_valid=bool(flags&4), ptp_timescale=bool(flags&8),time_traceable=bool(flags&16),
                 clock_class=b[48],steps_removed=int.from_bytes(b[61:63],'big'))
    return r


PEER_MAC = bytes.fromhex('0180c200000e')
GM = 'f80278fffe10a883'
PEER = 'f80278fffe1977e10001'

def ts_pack(ns):
    s,n=divmod(ns,NS)
    return s.to_bytes(6,'big')+n.to_bytes(4,'big')

def ts_read(r):
    s,n=r['origin_seconds'],r['origin_nanoseconds']
    if not 0<=n<NS: raise ValueError('Timestamp PTP invalido')
    return s*NS+n

def pid(r):
    return r['source_clock']+r['source_port'].to_bytes(2,'big').hex()

def identity(mac):
    return mac[:3]+b'\xff\xfe'+mac[3:]+b'\x00\x01'

def frame_ptp(mac, own, kind, seq, vlan, timestamp=0, requester=None, correction=0):
    if kind not in (2,3,10): raise ValueError('Solo mensajes Pdelay permitidos')
    b=bytearray(54)
    b[0]=kind; b[1]=2; b[2:4]=len(b).to_bytes(2,'big')
    b[6:8]=(0x0200 if kind==3 else 0).to_bytes(2,'big')
    b[8:16]=correction.to_bytes(8,'big',signed=True)
    b[20:30]=own; b[30:32]=seq.to_bytes(2,'big'); b[32]=5
    b[33]=0 if kind==2 else 0x7f
    if kind!=2:
        b[34:44]=ts_pack(timestamp); b[44:54]=requester
    eth=PEER_MAC+mac
    if vlan: eth+=struct.pack('!HH',0x8100,(6<<13)|vlan)
    return eth+b'\x88\xf7'+b

def estimate_second(cnt, rx_utc, max_age_ns=150_000_000, tolerance_ns=10_000_000):
    if not 0<=cnt<HZ: return None
    phase=cnt*NS//HZ
    s=(rx_utc-phase)//NS
    cand=[(k*NS+phase) for k in (s-1,s,s+1) if -tolerance_ns<=rx_utc-(k*NS+phase)<=max_age_ns+tolerance_ns]
    return cand[0] if len(cand)==1 else None

def correction(r):
    return r['correction_scaled']//65536


BOGOTA = timezone(timedelta(hours=-5))
def utc_ns_str(value, bogota=False, legacy=False):
    sec, nanos = divmod(int(value), NS)
    dt = datetime.fromtimestamp(sec, tz=timezone.utc)
    if bogota:
        dt = dt.astimezone(BOGOTA)
    if legacy:
        return dt.strftime('%Y/%m/%d %H:%M:%S') + '.%09d' % nanos
    return dt.strftime('%Y-%m-%dT%H:%M:%S') + '.%09d' % nanos + 'Z'


def make_message(sample, sample_ns, time_status, age_ns, pc_capture_ns):
    cnt, sync, offset, currents, volts, qualities, native_ns, conf_rev = sample
    # En los consumidores existentes se usan tres fases, y timeStamp LEGACY
    # se interpreta como hora de Bogota. Los campos nuevos SIEMPRE llevan UTC.
    message = {
        'schema_version': 'mu320-sv-v1', 'MeasurePoint': 'MU01_MU01',
        'svID': 'MU01_MU01', 'appid': APPID, 'confRev': conf_rev,
        'smpCnt': cnt, 'smpSynch': sync, 'sample_rate_hz': HZ,
        'sample_offset_ns': offset,
        'currents': list(currents[:3]), 'voltages': list(volts[:3]),
        'current_neutral': currents[3], 'voltage_neutral': volts[3],
        'qualities': list(qualities),
        'sample_timestamp_utc': utc_ns_str(sample_ns) if sample_ns is not None else None,
        'sample_timestamp_epoch_ns': sample_ns,
        'timestamp_source': time_status,
        'timestamp_validated': False,  # Requiere validacion PTP/PPS externa.
        'gps_sample_age_est_ms': round(age_ns / 1e6, 4) if age_ns is not None else None,
        'capture_timestamp_pc_utc': utc_ns_str(pc_capture_ns),
        'native_sv_time_present': native_ns is not None,
    }
    if sample_ns is not None:
        message['timeStamp'] = utc_ns_str(sample_ns, bogota=True, legacy=True)
    if native_ns is not None:
        message['native_sv_reference_time_utc'] = utc_ns_str(native_ns)
    return message



class PTPClock:
    """Estimador de offset, no servo IEEE certificado. RX y TX por software."""
    def __init__(self, args, counts):
        self.a=args; self.c=counts; self.ann=None; self.requests={}; self.syncs={}
        self.delays=deque(maxlen=15); self.offsets=deque(maxlen=8)
        self.log=deque(maxlen=30); self.seq=0; self.next_req=0; self.wall=None
        self.last_rx=None; self.completed_syncs=deque(maxlen=64); self.last_reason='NO_SYNC'; self.generation=0
    def invalidate(self):
        self.offsets.clear(); self.delays.clear(); self.syncs.clear(); self.requests.clear(); self.completed_syncs.clear(); self.generation+=1
    def tick(self, cap, mac, own, now):
        wall=time.time_ns()-time.monotonic_ns()
        if self.wall is not None and abs(wall-self.wall)>20_000_000:
            self.c['pc_clock_jump']+=1; self.invalidate()
        self.wall=wall
        for d in (self.requests,self.syncs):
            for k in list(d):
                if now-d[k]['at']>4: del d[k]
        if self.offsets and now-self.offsets[-1][0]>3:
            self.offsets.clear(); self.generation+=1
        if self.a.active and now>=self.next_req:
            self.seq=(self.seq+1)%65536
            t1,d=cap.send(frame_ptp(mac,own,2,self.seq,self.a.vlan))
            self.requests[self.seq]={'at':now,'t1':t1,'tx_call':d}
            self.c['pdelay_req_tx']+=1; self.next_req=now+1
    def valid_announce(self,now):
        if not self.ann or now-self.ann[1]>4: return False
        r=self.ann[0]
        return (r['grandmaster']==self.a.gm_id and r['source_clock']==self.a.gm_id and
                r['clock_class']==6 and r['utc_offset_valid'] and r['ptp_timescale'] and r['time_traceable']
                and not (r['leap59'] or r['leap61']))
    def recent_delay(self,now):
        return [v for t,v in self.delays if now-t<=4]
    def handle(self,r,rx,now,cap,mac,own):
        k=r['type']; self.c['rx_'+k]+=1
        if r['domain']!=0 or r['transport_specific']!=0: return
        if r.get('vlan_tags') and r['vlan_tags'][-1]['vid'] != self.a.vlan: return
        if k=='Announce' and r.get('grandmaster')==self.a.gm_id and r['source_clock']==self.a.gm_id:
            old=self.ann[0] if self.ann else None
            if old and any(r.get(x)!=old.get(x) for x in ('utc_offset','utc_offset_valid','ptp_timescale','clock_class','time_traceable','leap59','leap61')): self.invalidate()
            self.ann=(r,now)
        elif k=='Pdelay_Req' and pid(r)==self.a.peer_id and self.a.active:
            peer=bytes.fromhex(pid(r))
            # Ambos timestamps del mismo reloj local. Epoch absoluto irrelevante para t3-t2.
            t3,d=cap.send(frame_ptp(mac,own,3,r['sequence'],self.a.vlan,rx,peer))
            cap.send(frame_ptp(mac,own,10,r['sequence'],self.a.vlan,t3,peer,r['correction_scaled']))
            self.c['pdelay_resp_tx']+=1; self.c['pdelay_follow_up_tx']+=1
            if d>2_000_000: self.c['slow_tx']+=1
        elif k in ('Pdelay_Resp','Pdelay_Resp_Follow_Up') and pid(r)==self.a.peer_id and r.get('requesting_port_identity')==own.hex():
            q=self.requests.get(r['sequence'])
            if q is None: return
            if k=='Pdelay_Resp': q.update(resp=r,t4=rx)
            else: q['fup']=r
            if 'resp' in q and (not q['resp']['two_step'] or 'fup' in q):
                del self.requests[r['sequence']]
                turn=ts_read(q['fup'])-ts_read(q['resp']) if q['resp']['two_step'] else 0
                cf=correction(q['resp'])+(correction(q['fup']) if q['resp']['two_step'] else 0)
                delay=(q['t4']-q['t1']-turn-cf)//2
                if 0<=delay<=self.a.max_peer_us*1000 and q['tx_call']<=2_000_000 and turn>=0:
                    self.delays.append((now,delay)); self.c['peer_pairs_ok']+=1
                else: self.c['peer_pairs_rejected']+=1
        elif k in ('Sync','Follow_Up') and r['source_clock']==self.a.gm_id:
            key=(pid(r),r['sequence'])
            if key in self.completed_syncs: return
            q=self.syncs.setdefault(key,{'at':now})
            if k=='Sync': q.update(sync=r,rx=rx)
            else: q['fup']=r
            if 'sync' in q and (not q['sync']['two_step'] or 'fup' in q):
                del self.syncs[key]; self.completed_syncs.append(key); self.c['sync_pairs']+=1
                if not self.valid_announce(now) or q['sync']['source_port']!=self.ann[0]['source_port']:
                    self.c['sync_rejected_announce']+=1; return
                d=self.recent_delay(now)
                if len(d)<2: self.c['sync_rejected_peer']+=1; return
                origin=q['fup'] if q['sync']['two_step'] else q['sync']
                cf=(q['sync']['correction_scaled']+(q['fup']['correction_scaled'] if q['sync']['two_step'] else 0))//65536
                utc=ts_read(origin)+cf-self.ann[0]['utc_offset']*NS+int(statistics.median(d))
                off=utc-q['rx']
                if ts_read(origin)<=0 or not 946684800*NS<=utc<=4102444800*NS:
                    self.c['sync_invalid_time']+=1; return
                self.offsets.append((now,off)); self.log.append({'sequence':r['sequence'],'origin_ptp_ns':ts_read(origin),'rx_pc_ns':q['rx'],'offset_est_ns':off,'correction_ns':cf})
                self.c['sync_accepted']+=1
    def status(self,now):
        ds=self.recent_delay(now); os_=[v for t,v in self.offsets if now-t<=6]
        spread=max(os_)-min(os_) if os_ else None
        if not self.valid_announce(now): reason='NO_VALID_ANNOUNCE'
        elif not self.offsets: reason='NO_USABLE_SYNC'
        elif now-self.offsets[-1][0]>3: reason='SYNC_STALE'
        elif len(ds)<2: reason='PEER_STALE'
        elif len(os_)<3: reason='WARMUP'
        elif spread>self.a.max_offset_spread_ms*1e6: reason='OFFSET_UNSTABLE'
        else: reason='PTP_SOFTWARE_ESTIMATE_READY'
        self.last_reason=reason
        return {'state':reason,'ptp_reference_ready':reason=='PTP_SOFTWARE_ESTIMATE_READY',
                'ptpLocked':False,'timestamp_validated':False,'peer_delay_median_ns':int(statistics.median(ds)) if ds else None,
                'offset_median_ns':int(statistics.median(os_)) if os_ else None,'offset_spread_ns':spread,
                'sync_age_s':now-self.offsets[-1][0] if self.offsets else None,'grandmaster':self.a.gm_id,'generation':self.generation}

class Sequence:
    """Capture order preserved. Gaps provisional, late arrivals tagged, no fabricated samples."""
    def __init__(self): self.high=None; self.key=None; self.seen=set(); self.order=deque()
    def update(self,stamp,cnt,key):
        if stamp is None:
            self.high=None; self.key=None; self.seen.clear(); self.order.clear()
            return None,None,'AMBIGUOUS'
        idx=(stamp//NS)*HZ+cnt
        if self.key!=key:
            self.key=key; self.high=None; self.seen.clear(); self.order.clear()
        gap=None
        if idx in self.seen: state='DUPLICATE'
        elif self.high is None: state='START'
        elif idx<=self.high: state='LATE_OR_RESET'
        else:
            gap=idx-self.high-1; state='GAP' if gap else 'CONTIGUOUS'
        if idx not in self.seen:
            self.seen.add(idx); self.order.append(idx)
            if len(self.order)>2*HZ: self.seen.discard(self.order.popleft())
        self.high=idx if self.high is None else max(idx,self.high)
        return idx,gap,state

class Publisher:
    """Kafka por muestra; lotes de hasta 48 en cola. Registros sin PTP y fallos a disco."""
    def __init__(self,a,stop):
        self.a=a; self.stop=stop; self.q=queue.Queue(a.queue_batches); self.c=Counter(); self.failure=None
        self.kafka=None; self.local=None; self.t=None
        if a.transport=='kafka':
            from confluent_kafka import Producer
            cfg={'bootstrap.servers':a.target,'enable.idempotence':True,'acks':'all','linger.ms':5,'message.timeout.ms':20000,'compression.type':'lz4'}
            for k,e in [('security.protocol','KAFKA_SECURITY_PROTOCOL'),('sasl.mechanism','KAFKA_SASL_MECHANISM'),('sasl.username','KAFKA_USER'),('sasl.password','KAFKA_PASSWORD'),('ssl.ca.location','KAFKA_SSL_CA_LOCATION')]:
                if os.getenv(e): cfg[k]=os.environ[e]
            self.kafka=Producer(cfg)
        self.local=open(a.spool,'ab',buffering=1024*1024)
        self.t=threading.Thread(target=self.run,name='kafka-sender'); self.t.start()
    def spool(self,b): self.local.write(b+b'\n'); self.c['spooled']+=1
    def ack(self,err,msg):
        if err is None: self.c['kafka_acks']+=1
        else:
            self.c['kafka_delivery_error']+=1; self.spool(msg.value()); self.failure='Kafka delivery error'; self.stop.set()
    def run(self):
        try:
            while True:
                try: batch=self.q.get(timeout=.1)
                except queue.Empty:
                    if self.kafka: self.kafka.poll(0)
                    continue
                if batch is None: break
                for r in batch:
                    r['producerSentTime']=datetime.now(timezone.utc).strftime('%Y/%m/%d %H:%M:%S.%f')
                    r['producer_timestamp_source']='WINDOWS_SYSTEM_CLOCK_NOT_PTP'
                    r['producer_enqueue_delay_us']=max(0,(time.perf_counter_ns()-r.pop('_decoded_perf_ns'))//1000)
                    b=json.dumps(r,separators=(',',':'),ensure_ascii=False).encode()
                    topic=self.a.topic if r['timestamp_source']=='PTP_SOFTWARE_DERIVED_UNVERIFIED' else self.a.unsynced_topic
                    if self.a.transport=='null' or not topic or self.failure:
                        self.spool(b); continue
                    deadline=time.monotonic()+2
                    while True:
                        try:
                            self.kafka.produce(topic,key=SV_ID,value=b,on_delivery=self.ack)
                            self.c['kafka_enqueued']+=1; break
                        except BufferError:
                            self.kafka.poll(.05)
                            if time.monotonic()>=deadline:
                                self.c['kafka_buffer_full']+=1; self.spool(b); self.failure='Kafka queue full'; self.stop.set(); break
                        except Exception as e:
                            self.c['kafka_enqueue_error']+=1; self.spool(b); self.failure=str(e); self.stop.set(); break
                    self.kafka.poll(0)
                self.local.flush()
            if self.kafka:
                pending=self.kafka.flush(25)
                if pending: self.c['kafka_unconfirmed']=pending; self.failure='Kafka ACKs pendientes'
        except Exception as e:
            self.failure=str(e); self.stop.set()
        finally:
            self.local.close()
    def submit(self,batch):
        if not batch: return
        try: self.q.put(batch,timeout=.2)
        except queue.Full:
            self.c['output_queue_dropped']+=len(batch); self.failure='Cola de salida saturada'; self.stop.set()
    def close(self):
        while self.t.is_alive():
            try: self.q.put(None,timeout=.2); break
            except queue.Full: pass
        self.t.join()
        while True:
            try: pending=self.q.get_nowait()
            except queue.Empty: break
            if pending: self.c['unprocessed_records']+=len(pending)


def build_record(s,rx,st,a,sequence):
    ref=st['ptp_reference_ready']; corrected=rx+st['offset_median_ns'] if ref else None
    stamp=None; source='UNAVAILABLE_NO_PTP'
    if ref and s[1]==2:
        stamp=estimate_second(s[0],corrected,int(a.max_age_ms*1e6),int(a.association_tolerance_ms*1e6))
        source='PTP_SOFTWARE_DERIVED_UNVERIFIED' if stamp is not None else 'AMBIGUOUS_SV_SECOND'
    elif ref: source='MU_NOT_GLOBAL_SYNC'
    # Fallback is explicitly opt-in, NEVER marked as PTP, and only for the separate topic.
    if stamp is None and a.pc_fallback and s[1]==2 and st['state']!='CAPTURE_CLOCK_OR_BACKLOG':
        stamp=estimate_second(s[0],rx,int(a.max_age_ms*1e6),int(a.association_tolerance_ms*1e6))
        if stamp is not None: source='PC_CLOCK_SV_DERIVED_UNVERIFIED'
    age=(corrected-stamp) if corrected is not None and source=='PTP_SOFTWARE_DERIVED_UNVERIFIED' else None
    r=make_message(s,stamp,source,age,rx)
    idx,gap,state=sequence.update(stamp,s[0],(source,s[7],st['generation']))
    r.update(ptpLocked=False,ptp_locked=False,ptp_reference_ready=ref,ptp_state=st['state'],ptp_grandmaster=st['grandmaster'],
             ptp_offset_est_ns=st['offset_median_ns'],ptp_offset_spread_ns=st['offset_spread_ns'],
             peer_delay_est_ns=st['peer_delay_median_ns'],capture_timestamp_ptp_utc=utc_ns_str(corrected) if corrected is not None else None,
             sample_age_ptp_est_ms=round(age/1e6,4) if age is not None else None,
             sample_index_absolute=idx,missingBefore=gap,missing_count_provisional=True,sequence_state=state,
             _decoded_perf_ns=time.perf_counter_ns())
    return r


def self_test():
    from types import SimpleNamespace as A
    a=A(max_age_ms=150,association_tolerance_ms=10,pc_fallback=False,gm_id=GM,peer_id=PEER,active=True,vlan=8,max_peer_us=10000,max_offset_spread_ms=2)
    seq=Sequence(); c=Counter(); clock=PTPClock(a,c); s=100*NS
    assert seq.update(s+4100*NS//HZ,4100,'p')[2]=='START'
    assert seq.update(s+NS+2*NS//HZ,2,'p')[1]==701
    assert seq.update(s+NS+2*NS//HZ,2,'p')[2]=='DUPLICATE'
    assert seq.update(s+NS+NS//HZ,1,'p')[2]=='LATE_OR_RESET'
    assert seq.update(None,3,'p')[2]=='AMBIGUOUS'
    assert estimate_second(4799,s+1_000_000)==s-NS+4799*NS//HZ
    own=identity(bytes.fromhex('001122334455')); r=parse_ptp(frame_ptp(bytes.fromhex('001122334455'),own,2,1,8)); assert r['vlan_tags']==[{'vid':8,'pcp':6}]
    sample=(2,2,416666,(1,2,3,4),(5,6,7,8),(0,)*8,None,1)
    st=clock.status(100); rec=build_record(sample,s+1_000_000,st,a,Sequence()); assert rec['sample_timestamp_epoch_ns'] is None and not rec['ptpLocked']
    a.pc_fallback=True; rec=build_record(sample,s+1_000_000,st,a,Sequence()); assert rec['timestamp_source']=='PC_CLOCK_SV_DERIVED_UNVERIFIED'
    clock.ann=({'grandmaster':GM,'source_clock':GM,'clock_class':6,'utc_offset_valid':True,'ptp_timescale':True,'time_traceable':True,'leap59':False,'leap61':False},100)
    clock.delays.extend([(99,400000),(100,420000)]); clock.offsets.extend([(98,1000),(99,1100),(100,1050)])
    st=clock.status(100); assert st['ptp_reference_ready']; rec=build_record(sample,s+1_000_000,st,a,Sequence()); assert rec['sample_timestamp_epoch_ns']==s+416666 and not rec['timestamp_validated']
    assert not clock.status(104)['ptp_reference_ready']
    def f(tag,data): return bytes([tag,len(data)])+data
    payload=b''.join(struct.pack('!iI',i*1000,i) for i in range(8)); asdu=f(0x30,f(0x80,SV_ID)+f(0x82,b'\x00\x02')+f(0x83,b'\x00\x00\x00\x01')+f(0x85,b'\x02')+f(0x87,payload)); pdu=f(0x60,f(0x80,b'\x01')+f(0xA2,asdu)); frame=MAC_DST+b'\x00'*6+struct.pack('!HHHHH',SV_ETHERTYPE,APPID,8+len(pdu),0,0)+pdu
    dec=decode_sv(frame)[0]; assert dec[0]==2 and dec[3][1]==1 and dec[4][0]==40 and dec[5]==tuple(range(8))
    print('AUTOTEST OK: BER, Pdelay VLAN, huecos, duplicados, desorden, referencia y fallback separado.')


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--self-test',action='store_true'); p.add_argument('--list',action='store_true')
    p.add_argument('--adapter',default='Ethernet'); p.add_argument('--active',action='store_true',help='Autoriza Pdelay experimental en laboratorio')
    p.add_argument('--vlan',type=int,default=8); p.add_argument('--gm-id',default=GM); p.add_argument('--peer-id',default=PEER)
    p.add_argument('--seconds',type=float,default=60,help='0=indefinido'); p.add_argument('--transport',choices=['kafka','null'],default='null')
    p.add_argument('--target',default=os.getenv('KAFKA_BOOTSTRAP','')); p.add_argument('--topic',default=os.getenv('default_topic','CWSproyect'))
    p.add_argument('--unsynced-topic',default='',help='Topic separado para muestras sin referencia PTP'); p.add_argument('--pc-fallback',action='store_true',help='Usar reloj PC + smpCnt estimado solo en topic no PTP')
    p.add_argument('--spool',default='mu320_pendientes.jsonl'); p.add_argument('--report',default='mu320_reporte.json'); p.add_argument('--queue-batches',type=int,default=512)
    p.add_argument('--max-peer-us',type=float,default=10000); p.add_argument('--max-offset-spread-ms',type=float,default=2); p.add_argument('--max-age-ms',type=float,default=150); p.add_argument('--association-tolerance-ms',type=float,default=10)
    a=p.parse_args(); a.gm_id=a.gm_id.lower(); a.peer_id=a.peer_id.lower()
    if a.self_test: self_test(); return 0
    if sys.platform!='win32': p.error('Captura en vivo Windows/Npcap')
    if a.list:
        for n in interfaces(): print(n)
        return 0
    if a.seconds<0 or not 0<=a.vlan<=4094 or not re.fullmatch('[0-9a-f]{16}',a.gm_id) or not re.fullmatch('[0-9a-f]{20}',a.peer_id) or a.queue_batches<1 or min(a.max_peer_us,a.max_offset_spread_ms,a.max_age_ms,a.association_tolerance_ms)<=0 or a.max_age_ms+2*a.association_tolerance_ms>=1000: p.error('Argumentos invalidos')
    if a.transport=='kafka' and not a.target: p.error('--target HOST:9092 o KAFKA_BOOTSTRAP requerido')
    if a.unsynced_topic==a.topic: p.error('El topic no PTP debe ser diferente al principal')
    if a.pc_fallback and a.transport=='kafka' and not a.unsynced_topic: p.error('--pc-fallback requiere --unsynced-topic para Kafka')
    nic,iface=resolve_interface(a.adapter); mac=bytes.fromhex(re.sub('[^0-9a-fA-F]','',nic.get('MacAddress') or ''))
    if len(mac)!=6: raise ValueError('MAC local invalida')
    own=identity(mac); cap=LiveCapture(iface); stop=threading.Event(); counts=Counter(); clock=PTPClock(a,counts); seq=Sequence(); batch=[]; examples=deque(maxlen=10)
    try: pub=Publisher(a,stop)
    except Exception: cap.close(); raise
    start=time.monotonic(); last=start; last_flush=start; old_count=0; last_status_at=0; st=clock.status(start); error=None
    hdr=C.POINTER(PcapHeader)(); ptr=C.c_void_p()
    print('MU320 Windows | PTP experimental | GM',a.gm_id,'| destino',a.target,'| topic',a.topic,'| sin PTP:',a.unsynced_topic or a.spool,flush=True)
    try:
        while not stop.is_set():
            now=time.monotonic()
            if a.seconds and now-start>=a.seconds: break
            # Control temporal y Pdelay sin bloquear el hilo de captura con Kafka.
            if now-last_status_at>=.05:
                clock.tick(cap,mac,own,now); st=clock.status(now); last_status_at=now
            result=cap.read(hdr,ptr)
            if result<0: raise RuntimeError(cap.error())
            if result==1:
                h=hdr.contents; f=C.string_at(ptr.value,h.caplen); rx=int(h.ts.tv_sec)*NS+int(h.ts.tv_usec)*1000
                try:
                    typ,_,_=ethernet(f)
                    if typ==0x88f7 and f[6:12]!=mac:
                        if abs(time.time_ns()-rx)<=500_000_000:
                            clock.handle(parse_ptp(f),rx,now,cap,mac,own); st=clock.status(now)
                        else: counts['ptp_capture_stale']+=1
                    elif typ==SV_ETHERTYPE:
                        for s in decode_sv(f):
                            counts['sv_samples']+=1; counts['sv_global_sync']+=int(s[1]==2)
                            # Reject delayed capture buffers outside freshness window before using a PTP offset.
                            local_st=st
                            if abs(time.time_ns()-rx)>500_000_000:
                                local_st=dict(st,ptp_reference_ready=False,state='CAPTURE_CLOCK_OR_BACKLOG'); counts['capture_stale']+=1
                            r=build_record(s,rx,local_st,a,seq); counts['source_'+r['timestamp_source']]+=1; counts['seq_'+r['sequence_state']]+=1
                            if r['missingBefore'] is not None: counts['provisional_missing']+=r['missingBefore']
                            if len(examples)<10 or counts['sv_samples']%HZ==0: examples.append({k:v for k,v in r.items() if not k.startswith('_')})
                            batch.append(r)
                            if len(batch)>=48: pub.submit(batch); batch=[]; last_flush=now
                except (ValueError,KeyError,struct.error,IndexError,OverflowError): counts['parse_errors']+=1
            else: time.sleep(.0005)
            if batch and now-last_flush>=.01: pub.submit(batch); batch=[]; last_flush=now
            if now-last>=1:
                if int(now-start)//15>int(last-start)//15 and not st['ptp_reference_ready']:
                    print('AVISO PTP:',st['state'],'| revise show ptp 1 port-state si no llega Sync; las muestras no PTP van a la ruta separada.',flush=True)
                fps=(counts['sv_samples']-old_count)/(now-last); old_count=counts['sv_samples']; last=now
                print(f'{now-start:.1f}s | SV {fps:.0f}/s | Sync {counts["rx_Sync"]} | Pdelay OK {counts["peer_pairs_ok"]} | {st["state"]} | ACK {pub.c["kafka_acks"]} | local {pub.c["spooled"]}',flush=True)
    except KeyboardInterrupt: pass
    except Exception as e: error=str(e); print('ERROR:',e,file=sys.stderr)
    finally:
        stop.set(); pub.submit(batch); npstats=cap.get_stats(); cap.close(); pub.close()
        st=clock.status(time.monotonic()); elapsed=time.monotonic()-start
        report={'adapter':nic,'elapsed_s':elapsed,'counts':dict(counts),'publisher':dict(pub.c),'ptp':st,'announce':clock.ann[0] if clock.ann else None,'sync_examples':list(clock.log),'sample_examples':list(examples),'npcap_stats':npstats,'error':error or pub.failure,'timestamp_validated':False,'limitations':'PTP software experimental, sin cota de error, no modifica reloj Windows. Gaps provisionales y orden de captura. Spool no se reenvia automaticamente.'}
        Path(a.report).write_text(json.dumps(report,indent=2),encoding='utf-8'); print('Informe:',a.report,'| pendientes/local:',a.spool,'| ACK:',pub.c['kafka_acks'],'|',st['state'],flush=True)
    return 2 if error or pub.failure else 0

if __name__=='__main__':
    try: sys.exit(main())
    except (OSError,RuntimeError,ValueError,ImportError) as e: print('ERROR:',e,file=sys.stderr); sys.exit(2)
