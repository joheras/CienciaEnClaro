"""Prueba de carga: simula N personas usando CienciaEnClaro a la vez.

Cada usuario virtual repite, con pausas aleatorias, lo que hace el navegador (static/app.js):
  - escribir: /spellcheck
  - analizar un párrafo: /analyse_document y /analyse_paragraph a la vez
  - analizar el texto completo: /analyse_document en paralelo con /analyse_paragraph párrafo a párrafo
  - pedir una sugerencia: /generar_sugerencia (el navegador la cancela a los 30 s)

Cada usuario trabaja con su propio texto y, antes de cada acción, lo edita con probabilidad
--prob-edicion: así las cachés del servidor solo aciertan cuando el texto no ha cambiado, como con
personas reales.

Uso:
    python pruebas/prueba_carga.py --url https://cienciaenclaro.unirioja.es --usuarios 20 --duracion 300
"""
import argparse
import asyncio
import random
import re
import statistics
import time
import uuid
from collections import defaultdict
from pathlib import Path

import httpx

TEXTO_BASE = (Path(__file__).resolve().parent.parent / "static" / "ejemplo.txt").read_text(encoding="utf-8").strip()
# Distinto en cada ejecución: si no, una prueba encontraría en la caché del servidor los textos de la anterior
EJECUCION = uuid.uuid4().hex[:6]
INTENCION = ["enseñar-explicar"]
TIMEOUT_SUGERENCIA = 30  # el frontend aborta la petición a los 30 s
CRITERIOS = ["lexFrec", "tecnicismo", "largas", "extranjerismo", "baul"]

tiempos = defaultdict(list)   # acción -> [segundos]
errores = defaultdict(list)   # acción -> [descripción]
estimaciones = []             # (estimado al empezar, real) de cada análisis completo, en segundos


def unidades_parrafo(texto):
    """Igual que contarUnidadesParrafo en static/app.js."""
    return len([o for o in re.findall(r"[^.!?\n]+[.!?]+|[^\n]+(?=\n|$)", texto) if o.strip()]) + 0.5


class Documento:
    """El texto de un usuario: el de ejemplo, con todos sus párrafos marcados como de ese usuario y esa
    ejecución, para que ningún párrafo coincida con el de otro usuario (con la caché por párrafo del
    servidor, párrafos compartidos harían la prueba más optimista que el uso real). Cada edición cambia
    un solo párrafo, elegido al azar, como cuando alguien corrige una frase."""

    LINEAS = TEXTO_BASE.split("\n")
    CON_TEXTO = [i for i, linea in enumerate(LINEAS) if linea.strip()]

    def __init__(self, usuario):
        self.usuario = usuario
        self.versiones = [0] * len(self.CON_TEXTO)
        self._actualizar()

    def editar(self):
        self.versiones[random.randrange(len(self.versiones))] += 1
        self._actualizar()

    def _actualizar(self):
        lineas = list(self.LINEAS)
        for k, i in enumerate(self.CON_TEXTO):
            lineas[i] = f"Borrador {self.usuario}-{EJECUCION}, versión {self.versiones[k]}. {lineas[i]}"
        self.texto = "\n".join(lineas)
        self.parrafos = [p for p in self.texto.split("\n") if p.strip()]

    def inicio(self, i):
        """Posición del párrafo i dentro del texto, como la calcula el editor."""
        return self.texto.index(self.parrafos[i])


async def medir(accion, coro):
    t = time.perf_counter()
    try:
        r = await coro
        if isinstance(r, httpx.Response):
            r.raise_for_status()
        tiempos[accion].append(time.perf_counter() - t)
        return r
    except Exception as e:
        errores[accion].append(f"{type(e).__name__}: {e}"[:200])
        return None


def post(c, ruta, datos, timeout=None):
    return c.post(ruta, json=datos, **({"timeout": timeout} if timeout else {}))


async def analizar_parrafo(c, doc):
    i = random.randrange(len(doc.parrafos))
    await asyncio.gather(
        medir("analyse_document", post(c, "/analyse_document", {"texto": doc.texto, "intencionalidad": INTENCION})),
        medir("analyse_paragraph", post(c, "/analyse_paragraph",
                                        {"parrafo": doc.parrafos[i], "start": doc.inicio(i), "intencionalidad": INTENCION})),
    )


async def analizar_texto(c, doc):
    # Primera estimación, calculada como el navegador antes de lanzar sus peticiones
    estimado = None
    try:
        estado = (await c.get("/estado_cola")).json()
        unidades = sum(unidades_parrafo(p) for p in doc.parrafos)
        estimado = unidades * estado["seg_por_unidad"] * (estado["peticiones_en_curso"] + 1)
    except Exception:
        pass
    t = time.perf_counter()

    async def parrafos():
        for i, p in enumerate(doc.parrafos):
            await medir("analyse_paragraph", post(c, "/analyse_paragraph",
                                                  {"parrafo": p, "start": doc.inicio(i), "intencionalidad": INTENCION}))
    await asyncio.gather(
        medir("analyse_document", post(c, "/analyse_document", {"texto": doc.texto, "intencionalidad": INTENCION})),
        parrafos(),
    )
    if estimado is not None:
        estimaciones.append((estimado, time.perf_counter() - t))


async def sugerencia(c, doc):
    oraciones = [o for o in re.split(r"(?<=[.!?])\s+", doc.texto) if len(o.split()) > 5]
    oracion = random.choice(oraciones)
    palabra = max(re.findall(r"\w+", oracion), key=len)
    await medir("generar_sugerencia", post(c, "/generar_sugerencia",
                                           {"oracion": oracion, "palabra": palabra, "criterio": random.choice(CRITERIOS)},
                                           timeout=TIMEOUT_SUGERENCIA))


async def escribir(c, doc):
    i = random.randrange(len(doc.parrafos))
    for _ in range(random.randint(1, 3)):
        await medir("spellcheck", post(c, "/spellcheck", {"texto": doc.parrafos[i]}))
        await asyncio.sleep(random.uniform(1, 3))


async def usuario(n, url, fin, rampa, pesos, prob_edicion, corrector):
    await asyncio.sleep(rampa * n)  # las personas van entrando poco a poco
    doc = Documento(n)
    async with httpx.AsyncClient(base_url=url, timeout=600, follow_redirects=True) as c:
        await medir("pagina", c.get("/"))
        while time.monotonic() < fin:
            if random.random() < prob_edicion:
                doc.editar()
            if corrector:
                await escribir(c, doc)
            accion = random.choices([analizar_parrafo, sugerencia, analizar_texto],
                                    weights=pesos)[0]
            t = time.perf_counter()
            await accion(c, doc)
            tiempos["ACCIÓN " + accion.__name__].append(time.perf_counter() - t)
            await asyncio.sleep(random.uniform(5, 20))  # leer los comentarios


def percentil(xs, p):
    xs = sorted(xs)
    return xs[min(len(xs) - 1, int(round(p / 100 * (len(xs) - 1))))]


def informe(duracion_real):
    print(f"\nDuración real: {duracion_real:.0f} s\n")
    print(f"{'Petición / acción':32} {'n':>5} {'err':>5} {'media':>7} {'p50':>7} {'p95':>7} {'máx':>7}")
    for accion in sorted(set(tiempos) | set(errores), key=lambda a: (a.startswith("ACCIÓN"), a)):
        xs = tiempos.get(accion, [])
        fila = f"{accion:32} {len(xs):5} {len(errores.get(accion, [])):5}"
        if xs:
            fila += f" {statistics.mean(xs):6.1f}s {percentil(xs, 50):6.1f}s {percentil(xs, 95):6.1f}s {max(xs):6.1f}s"
        print(fila)
    if estimaciones:
        ratios = [real / est for est, real in estimaciones if est > 0]
        desvio = [abs(real - est) for est, real in estimaciones]
        print(f"\nEstimación inicial del tiempo de espera ({len(estimaciones)} análisis completos):")
        print(f"  real / estimado: mediana {statistics.median(ratios):.2f}, "
              f"p10 {percentil(ratios, 10):.2f}, p90 {percentil(ratios, 90):.2f}  (1.00 = exacto)")
        print(f"  error absoluto: mediana {statistics.median(desvio):.0f} s, p90 {percentil(desvio, 90):.0f} s")
    if errores:
        print("\nErrores (primeros de cada tipo):")
        for accion, es in errores.items():
            for e in sorted(set(es))[:3]:
                print(f"  {accion}: {e}  (x{es.count(e)})")


async def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="https://cienciaenclaro.unirioja.es")
    ap.add_argument("--usuarios", type=int, default=20)
    ap.add_argument("--duracion", type=int, default=300, help="segundos")
    ap.add_argument("--rampa", type=float, default=3, help="segundos entre la entrada de cada usuario")
    ap.add_argument("--sin-sugerencias", action="store_true", help="no pedir sugerencias a Ollama")
    ap.add_argument("--solo-texto-completo", action="store_true",
                    help="cada acción es un análisis del texto completo, sin corrector ni sugerencias")
    ap.add_argument("--prob-edicion", type=float, default=0.5,
                    help="probabilidad de que el usuario edite el texto antes de cada acción")
    a = ap.parse_args()
    pesos = [55, 0, 15] if a.sin_sugerencias else [55, 30, 15]
    if a.solo_texto_completo:
        pesos = [0, 0, 1]
    print(f"Prueba {EJECUCION}: {a.usuarios} usuarios contra {a.url} durante {a.duracion} s "
          f"({len(Documento(0).parrafos)} párrafos en el texto, prob. de edición {a.prob_edicion})")
    t0 = time.monotonic()
    fin = t0 + a.duracion
    await asyncio.gather(*(usuario(n, a.url, fin, a.rampa, pesos, a.prob_edicion, not a.solo_texto_completo) for n in range(a.usuarios)))
    informe(time.monotonic() - t0)


if __name__ == "__main__":
    asyncio.run(main())
