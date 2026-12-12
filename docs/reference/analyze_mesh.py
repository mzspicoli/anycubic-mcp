#!/usr/bin/env python3
"""Analisa STL/3MF: dimensões, volume, estanque, balanços, espessura mínima. Uso: analyze_mesh.py arquivo"""
import sys, json
try:
    import numpy as np, trimesh
except ImportError:
    sys.exit("faltam numpy/trimesh: python3 -m venv .venv && .venv/bin/pip install trimesh numpy")
def load_3mf_fast(path):
    """3MF grandes (centenas de MB de XML, milhoes de triangulos) travam o loader do trimesh: ler por linha."""
    import zipfile
    z = zipfile.ZipFile(path); V = []; F = []; off = 0
    for n in z.namelist():
        if not n.endswith(".model"): continue
        v = []; t = []
        with z.open(n) as fh:
            for line in fh:
                if b"<vertex " in line:
                    q = line.split(b'"'); v.append((q[1], q[3], q[5]))
                elif b"<triangle " in line:
                    q = line.split(b'"'); t.append((q[1], q[3], q[5]))
        if v and t:
            V.append(np.array(v, dtype=float)); F.append(np.array(t, dtype=int) + off); off += len(v)
    return trimesh.Trimesh(np.vstack(V), np.vstack(F), process=False)
m = load_3mf_fast(sys.argv[1]) if sys.argv[1].lower().endswith(".3mf") else trimesh.load(sys.argv[1], force="mesh")
b = m.bounds; ext = (b[1] - b[0]).tolist()
n = m.face_normals; a = m.area_faces
down = -n[:, 2]  # 1 = face apontando para baixo
out = {"arquivo": sys.argv[1], "dimensoes_mm": [round(v, 1) for v in ext],
       "volume_cm3": round(abs(m.volume) / 1000, 2), "estanque": bool(m.is_watertight),
       "faces": int(len(m.faces))}
if len(m.faces) <= 400000:
    out["partes_soltas"] = int(len(m.split(only_watertight=False)))
z = m.triangles_center[:, 2]; ground = z > (b[0][2] + 0.3)
for ang in (30, 40, 45, 60):
    sel = (down > np.sin(np.radians(ang))) & ground  # inclinada mais que ang a partir da vertical
    out[f"area_balanco_{ang}graus_cm2"] = round(float(a[sel].sum()) / 100, 2)
out["area_total_cm2"] = round(float(a.sum()) / 100, 2)
if len(m.faces) > 400000 and "--thickness" not in sys.argv:
    out["espessura"] = "pulada (malha com %d faces; use --thickness para forcar, e lento)" % len(m.faces)
else:
  try:  # espessura estimada: raio de raios internos a partir de amostras
    pts, fi = trimesh.sample.sample_surface(m, 2000)
    nrm = -m.face_normals[fi]
    hits, ri, _ = m.ray.intersects_location(pts + nrm * 1e-3, nrm, multiple_hits=False)
    d = np.linalg.norm(hits - pts[ri], axis=1)
    out["espessura_p5_mm"] = round(float(np.percentile(d, 5)), 2)
    out["espessura_mediana_mm"] = round(float(np.median(d)), 2)
    out["pontos_finos_<0.8mm_pct"] = round(float((d < 0.8).mean() * 100), 1)
  except Exception as e:
    out["espessura"] = f"não calculada: {e}"
print(json.dumps(out, ensure_ascii=False, indent=2))
