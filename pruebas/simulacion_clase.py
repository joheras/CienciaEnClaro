"""Simulación de una clase: N grupos que usan CienciaEnClaro a la vez, como en una práctica.

Cada grupo:
  1. llega en los primeros --llegada segundos y abre la web (si no carga, recarga);
  2. pega su texto (el corrector analiza el texto entero) y elige la intencionalidad;
  3. pulsa "Analizar": /analyse_document en paralelo con /analyse_paragraph párrafo a párrafo, como el
     navegador. Si el análisis falla o tarda más que su --paciencia, recarga la página y lo repite; el
     análisis abandonado sigue ocupando la GPU en el servidor, como pasa con usuarios reales;
  4. con los resultados, "trastea" hasta el final de la clase: pide sugerencias, corrige algún párrafo y
     pulsa "Recalcular comentarios" (/analyse_document y los párrafos cambiados).

Los textos se leen de --textos (un .txt por texto, un párrafo por línea) o, si no se indica, se usa
static/ejemplo.txt. Cada grupo marca sus párrafos para que no coincidan con los de otro grupo.

Uso:
    python pruebas/simulacion_clase.py --grupos 14 --duracion 1200 --textos carpeta_con_textos/
"""
import argparse
import asyncio
import random
import re
import statistics
import time
from pathlib import Path

import httpx

import prueba_carga as pc
from prueba_carga import medir, post, INTENCION, CRITERIOS

resumen_grupos = []  # una entrada por grupo


class TextoGrupo:
    """El texto que pega un grupo. Corregir un párrafo cambia solo ese párrafo."""

    def __init__(self, base, grupo):
        self.base = [p.strip() for p in base.split("\n") if p.strip()]
        self.grupo = grupo
        self.versiones = [0] * len(self.base)
        self._actualizar()

    def corregir(self):
        i = random.randrange(len(self.base))
        self.versiones[i] += 1
        self._actualizar()
        return i

    def _actualizar(self):
        # La marca hace únicos los párrafos de cada grupo y ejecución (la caché del servidor no los comparte)
        self.parrafos = [f"Grupo {self.grupo}-{pc.EJECUCION}, v{v}. {p}" for p, v in zip(self.base, self.versiones)]
        self.texto = "\n".join(self.parrafos)

    def inicio(self, i):
        return self.texto.index(self.parrafos[i])


async def analizar(c, doc, indices):
    """Como el navegador: consulta la cola, lanza el análisis global y analiza los párrafos uno a uno.
    Devuelve False si alguna petición falla (el navegador se queda colgado en la pantalla de espera)."""
    await medir("estado_cola", c.get("/estado_cola"))
    ok = True

    async def parrafos():
        nonlocal ok
        for i in indices:
            r = await medir("analyse_paragraph", post(c, "/analyse_paragraph",
                                                      {"parrafo": doc.parrafos[i], "start": doc.inicio(i),
                                                       "intencionalidad": INTENCION}))
            if r is None:
                ok = False
                return

    r, _ = await asyncio.gather(
        medir("analyse_document", post(c, "/analyse_document", {"texto": doc.texto, "intencionalidad": INTENCION})),
        parrafos(),
    )
    return ok and r is not None


async def abrir_web(c, fin):
    """Abre la página; si no carga, el grupo espera un poco y recarga."""
    while time.monotonic() < fin:
        if await medir("pagina", c.get("/")) is not None:
            return True
        await asyncio.sleep(random.uniform(10, 30))
    return False


async def grupo(n, base, url, inicio, fin, llegada, paciencia):
    estado = {"grupo": n, "parrafos": 0, "recargas": 0, "espera_resultados": None,
              "sugerencias": 0, "recalculos": 0}
    resumen_grupos.append(estado)
    await asyncio.sleep(random.uniform(0, llegada))
    doc = TextoGrupo(base, n)
    estado["parrafos"] = len(doc.parrafos)
    async with httpx.AsyncClient(base_url=url, timeout=900, follow_redirects=True) as c:
        if not await abrir_web(c, fin):
            return
        # Pegar el texto: el corrector revisa el texto entero
        await asyncio.sleep(random.uniform(20, 60))
        await medir("spellcheck", post(c, "/spellcheck", {"texto": doc.texto}))
        await asyncio.sleep(random.uniform(5, 20))  # elegir la intencionalidad y pulsar "Guardar y analizar"

        clic = time.monotonic()
        while time.monotonic() < fin:
            t = time.perf_counter()
            tarea = asyncio.create_task(analizar(c, doc, range(len(doc.parrafos))))
            terminado, _ = await asyncio.wait({tarea}, timeout=paciencia)
            if terminado and tarea.result():
                pc.tiempos["ACCIÓN analizar_texto"].append(time.perf_counter() - t)
                estado["espera_resultados"] = time.monotonic() - clic
                break
            # Colgado o demasiado lento: se espera a agotar la paciencia, se recarga y se vuelve a analizar
            if not terminado:
                tarea.cancel()
            else:
                await asyncio.sleep(max(0, paciencia - (time.perf_counter() - t)))
            estado["recargas"] += 1
            await asyncio.sleep(random.uniform(5, 15))
            if not await abrir_web(c, fin):
                return
            await asyncio.sleep(random.uniform(10, 30))  # volver a pegar el texto
        else:
            return

        # Trastear con los resultados hasta el final de la clase
        while time.monotonic() < fin:
            await asyncio.sleep(random.uniform(30, 120))
            if time.monotonic() >= fin:
                break
            if random.random() < 0.6:
                oraciones = [o for o in re.split(r"(?<=[.!?])\s+", doc.texto) if len(o.split()) > 5]
                oracion = random.choice(oraciones)
                await medir("generar_sugerencia", post(c, "/generar_sugerencia",
                                                       {"oracion": oracion, "palabra": max(re.findall(r"\w+", oracion), key=len),
                                                        "criterio": random.choice(CRITERIOS)},
                                                       timeout=pc.TIMEOUT_SUGERENCIA))
                estado["sugerencias"] += 1
            else:
                cambiados = sorted({doc.corregir() for _ in range(random.randint(1, 2))})
                await medir("spellcheck", post(c, "/spellcheck", {"texto": doc.texto}))
                t = time.perf_counter()
                if await analizar(c, doc, cambiados):
                    pc.tiempos["ACCIÓN recalcular"].append(time.perf_counter() - t)
                estado["recalculos"] += 1


def informe_grupos(fin_rel):
    print("\nPor grupo (espera = desde que pulsan «Analizar» hasta tener los resultados):")
    print(f"{'grupo':>6} {'párrafos':>9} {'recargas':>9} {'espera':>9} {'sugerencias':>12} {'recálculos':>11}")
    for e in sorted(resumen_grupos, key=lambda e: e["grupo"]):
        espera = f"{e['espera_resultados']:.0f} s" if e["espera_resultados"] is not None else "NUNCA"
        print(f"{e['grupo']:>6} {e['parrafos']:>9} {e['recargas']:>9} {espera:>9} {e['sugerencias']:>12} {e['recalculos']:>11}")
    esperas = [e["espera_resultados"] for e in resumen_grupos if e["espera_resultados"] is not None]
    sin = len(resumen_grupos) - len(esperas)
    print(f"\nGrupos con resultados: {len(esperas)} de {len(resumen_grupos)}"
          + (f" ({sin} no llegaron a tenerlos)" if sin else ""))
    if esperas:
        print(f"Espera hasta los resultados: mediana {statistics.median(esperas):.0f} s, máxima {max(esperas):.0f} s")


async def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="https://cienciaenclaro.unirioja.es")
    ap.add_argument("--grupos", type=int, default=14)
    ap.add_argument("--duracion", type=int, default=1200, help="segundos de clase")
    ap.add_argument("--llegada", type=float, default=120, help="los grupos empiezan dentro de estos segundos")
    ap.add_argument("--paciencia", type=float, default=300,
                    help="segundos que un grupo espera un análisis antes de recargar la página")
    ap.add_argument("--textos", help="carpeta con un .txt por texto (si no, static/ejemplo.txt)")
    a = ap.parse_args()

    if a.textos:
        textos = [p.read_text(encoding="utf-8") for p in sorted(Path(a.textos).glob("*.txt"))]
    else:
        textos = [pc.TEXTO_BASE]
    print(f"Clase {pc.EJECUCION}: {a.grupos} grupos contra {a.url}, {a.duracion} s de clase, "
          f"{len(textos)} textos distintos, paciencia {a.paciencia:.0f} s")
    t0 = time.monotonic()
    fin = t0 + a.duracion
    await asyncio.gather(*(grupo(n, textos[(n - 1) % len(textos)], a.url, t0, fin, a.llegada, a.paciencia)
                           for n in range(1, a.grupos + 1)))
    pc.informe(time.monotonic() - t0)
    informe_grupos(time.monotonic() - t0)


if __name__ == "__main__":
    asyncio.run(main())
