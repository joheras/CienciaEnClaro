"""Lanza una única petición de análisis que tarda varios minutos, para comprobar si algún proxy entre
el navegador y la app corta las respuestas largas (504 a los 120 s, por ejemplo).

Uso:
    python pruebas/peticion_larga.py --url https://cienciaenclaro.unirioja.es --repeticiones 10
"""
import argparse
import json
import time
from pathlib import Path

import httpx

TEXTO = (Path(__file__).resolve().parent.parent / "static" / "ejemplo.txt").read_text(encoding="utf-8").strip()

ap = argparse.ArgumentParser()
ap.add_argument("--url", default="https://cienciaenclaro.unirioja.es")
ap.add_argument("--repeticiones", type=int, default=10, help="veces que se repite el texto de ejemplo")
a = ap.parse_args()

texto = "\n".join([TEXTO] * a.repeticiones)
print(f"/analyse_text con {texto.count(chr(10)) + 1} párrafos...")
t0 = time.perf_counter()
primeros, espacios_iniciales = None, 0
with httpx.Client(base_url=a.url, timeout=900) as c:
    with c.stream("POST", "/analyse_text", json={"text": texto, "intencionalidad": ["enseñar-explicar"]}) as r:
        cuerpo = b""
        for trozo in r.iter_bytes():
            if primeros is None:
                primeros = time.perf_counter() - t0
            cuerpo += trozo
duracion = time.perf_counter() - t0
print(f"HTTP {r.status_code} en {duracion:.0f} s; primeros bytes a los {primeros or 0:.0f} s")
try:
    datos = json.loads(cuerpo)
    espacios_iniciales = len(cuerpo) - len(cuerpo.lstrip())
    print(f"JSON válido con {len(datos) - 1} párrafos analizados; {espacios_iniciales} espacios de latido al principio")
except ValueError:
    print("La respuesta no es JSON:", cuerpo[:300])
