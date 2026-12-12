#!/usr/bin/env python3
"""Tempo por tipo de linha de um G-code (sem aceleracao: serve para comparar proporcoes). Uso: analyze_gcode.py arquivo.gcode"""
import sys,re,math,collections
f=sys.argv[1]
t=collections.defaultdict(float); d=collections.defaultdict(float); e=collections.defaultdict(float)
typ='none'; x=y=0.0; F=1000/60*60; rel=False; ex_rel=True
layer=0; lt=collections.defaultdict(float)
for line in open(f,errors='ignore'):
    if line[0]==';':
        if line.startswith(';TYPE:'): typ=line[6:].strip()
        elif line.startswith(';LAYER_CHANGE'): layer+=1
        continue
    if line[:2] in('G1','G0'):
        m=dict((w[0],w[1:]) for w in line.split(';')[0].split()[1:])
        if 'F' in m: F=float(m['F'])/60
        nx=float(m['X']) if 'X' in m else x; ny=float(m['Y']) if 'Y' in m else y
        dist=math.hypot(nx-x,ny-y); x,y=nx,ny
        ev=float(m['E']) if 'E' in m else 0
        k=typ if ev>0 else 'travel/retract'
        if dist>0 and F>0:
            dt=dist/F; t[k]+=dt; d[k]+=dist; lt[layer]+=dt
        elif 'E' in m: pass
tot=sum(t.values())
print('total s (no accel)',round(tot), round(tot/3600,2),'h')
for k,v in sorted(t.items(),key=lambda a:-a[1]): print(f'{k:22s} {v/3600:6.2f} h  {100*v/tot:5.1f}%  dist {d[k]/1000:8.1f} m  avg {d[k]/v:6.1f} mm/s')
ls=sorted(lt.values()); n=len(ls)
print('layers',n,'median layer s',round(ls[n//2],1),'p10',round(ls[n//10],1),'p90',round(ls[9*n//10],1))
print('layers <10s:',sum(1 for v in ls if v<10),' <20s:',sum(1 for v in ls if v<20))
