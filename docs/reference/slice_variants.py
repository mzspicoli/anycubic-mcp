#!/usr/bin/env python3
"""Fatia variantes de um 3MF com a linha de comando do AnycubicSlicerNext e compara tempo e gramas reais.
Uso: slice_variants.py projeto.3mf saida/ 'nome:chave=valor,chave=valor' ['nome2:...']   ('nome:' sem chaves = original)
Nunca altera o projeto original; cada variante vira saida/<nome>.3mf e saida/<nome>/plate_1.gcode."""
import sys, os, re, json, zipfile, subprocess
from concurrent.futures import ThreadPoolExecutor
BIN = os.environ.get("SLICER_BIN", "/Applications/AnycubicSlicerNext.app/Contents/MacOS/AnycubicSlicerNext")
CFG = "Metadata/project_settings.config"

def build(src, dst, changes):
    with zipfile.ZipFile(src) as zi, zipfile.ZipFile(dst, "w", zipfile.ZIP_DEFLATED, compresslevel=1) as zo:
        for i in zi.infolist():
            data = zi.read(i.filename)
            if i.filename == CFG:
                c = json.loads(data)
                for k, v in changes.items():
                    if k not in c: sys.exit(f"chave desconhecida no projeto: {k}")
                    c[k] = [v] * len(c[k]) if isinstance(c[k], list) else v
                data = json.dumps(c, indent=4, ensure_ascii=False).encode()
            zo.writestr(i.filename, data)

def run(src, out, spec):
    name, _, rest = spec.partition(":")
    ch = dict(p.split("=", 1) for p in rest.split(",") if p)
    f = os.path.join(out, name + ".3mf"); d = os.path.join(out, name); dd = os.path.join(out, "data_" + name)
    os.makedirs(d, exist_ok=True); os.makedirs(dd, exist_ok=True)
    build(src, f, ch)
    with open(os.path.join(out, name + ".log"), "w") as log:
        rc = subprocess.run([BIN, "--debug", "1", "--datadir", dd, "--slice", "0", "--outputdir", d, f],
                            stdout=log, stderr=log, timeout=1200).returncode
    g = os.path.join(d, "plate_1.gcode")
    if rc or not os.path.exists(g): return f"{name:14s} FALHOU (rc={rc}), ver {name}.log"
    txt = subprocess.run(["grep", "-aE", r"^; (estimated printing time|total layer number|filament used \[g\])", g],
                         capture_output=True, text=True).stdout
    get = lambda p: (re.search(p, txt) or [None, "?"])[1]
    return (f"{name:14s} normal={get(r'normal mode[^=]*= (.*)'):12s} sport={get(r'sport mode[^=]*= (.*)'):12s} "
            f"g={get(r'used .g. = (.*)'):7s} camadas={get(r'layer number: (.*)'):5s} {rest}")

if __name__ == "__main__":
    src, out, specs = sys.argv[1], sys.argv[2], sys.argv[3:]
    os.makedirs(out, exist_ok=True)
    with ThreadPoolExecutor(int(os.environ.get("JOBS", "3"))) as ex:
        for r in ex.map(lambda s: run(src, out, s), specs): print(r, flush=True)
