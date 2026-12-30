"""Pruebas del servidor con OpenJev y Ollama simulados: no hacen falta GPU, torch ni Ollama.

Uso:
    python -m unittest pruebas.test_servidor -v      (desde la raíz del proyecto)
"""
import importlib.util
import json
import os
import re
import sys
import threading
import time
import types
import unittest
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

os.environ["SIM_RETARDO"] = "0"
RAIZ = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(RAIZ / "pruebas"))

import servidor_simulado  # noqa: E402  (deja OpenJev simulado y el directorio de trabajo en la raíz)
import app  # noqa: E402
import dspy  # noqa: E402
import httpx  # noqa: E402
import ollama  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from modules import models, observaciones_llm as obs  # noqa: E402

cliente = TestClient(app.app, raise_server_exceptions=False)
FIN = ["enseñar-explicar"]


def en_navegador(texto, inicio, fin):
    """texto.slice(inicio, fin) de JavaScript."""
    return texto.encode("utf-16-le")[2 * inicio:2 * fin].decode("utf-16-le")


class OllamaFalso:
    """Servidor HTTP que hace de Ollama. respuesta: texto del modelo, un código de error o None (no contesta)."""

    def __init__(self, *respuestas):
        self.respuestas = list(respuestas)
        self.peticiones = 0
        self.fin = threading.Event()
        falso = self

        class Manejador(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_POST(self):
                self.rfile.read(int(self.headers.get("Content-Length", 0)))
                if not self.path.endswith("/api/chat"):
                    self.send_error(404)
                    return
                r = falso.respuestas[min(falso.peticiones, len(falso.respuestas) - 1)]
                falso.peticiones += 1
                if r is None:
                    falso.fin.wait(20)
                    return
                if isinstance(r, int):
                    self.send_error(r)
                    return
                cuerpo = json.dumps({"model": "m", "created_at": "2026-01-01T00:00:00Z", "done": True,
                                     "message": {"role": "assistant", "content": r}}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(cuerpo)))
                self.end_headers()
                self.wfile.write(cuerpo)

        self.http = ThreadingHTTPServer(("127.0.0.1", 0), Manejador)
        self.http.daemon_threads = True
        self.url = f"http://127.0.0.1:{self.http.server_port}"

    def __enter__(self):
        threading.Thread(target=self.http.serve_forever, daemon=True).start()
        return self

    def __exit__(self, *a):
        self.fin.set()
        self.http.shutdown()
        self.http.server_close()


class Corrector(unittest.TestCase):
    def revisar(self, texto):
        r = cliente.post("/spellcheck", json={"texto": texto})
        self.assertEqual(r.status_code, 200)
        return r.json()["matches"]

    def ortografia(self, texto):
        return {en_navegador(texto, m["offset"], m["offset"] + m["length"]): m["replacements"]
                for m in self.revisar(texto) if m["tipo"] == "ortografia"}

    def puntuacion(self, texto):
        return [m["mensaje"] for m in self.revisar(texto) if m["tipo"] == "puntuacion"]

    def test_primero_las_tildes(self):
        for mal, bien in [("habian", "habían"), ("tambien", "también"), ("celula", "célula"), ("dia", "día"),
                          ("exámen", "examen")]:
            self.assertEqual(self.ortografia(f"La {mal} grande")[mal][0], bien)

    def test_por_frecuencia_y_limitados(self):
        candidatos = self.ortografia("La genoma grande")["genoma"]
        self.assertLessEqual(len(candidatos), 8)
        frecuencias = [app.spell[c] for c in candidatos]
        self.assertEqual(frecuencias, sorted(frecuencias, reverse=True))

    def test_desconocida_sin_candidatos(self):
        # Suelen ser términos correctos que faltan en el diccionario: no se marcan
        self.assertEqual(self.ortografia("La fotosíntesis y una xqzwkjh rara"), {})

    def test_siglas_enlaces_y_correos(self):
        for texto in ["La OMS y el PGOU en EE.UU. deciden", "Entra en https://www.unirioja.es/xqzw?a=zzq.htm.",
                      "Escribe a xqzw.kjh@unirioja.es, por favor", "Mira www.xqzwk.es y xqzwk.com/wkjh"]:
            self.assertEqual(self.revisar(texto), [], texto)

    def test_puntuacion(self):
        self.assertEqual(self.puntuacion("Y entonces ... nada"), [])
        self.assertEqual(self.puntuacion("Mide 3.14 metros"), [])
        self.assertEqual(self.puntuacion("La casa , grande"), ["No debe haber un espacio antes de «,»"])
        self.assertEqual(self.puntuacion("La casa.Es grande"), ["Debe haber un espacio después de «.»"])
        self.assertEqual(self.puntuacion("Mira https://a.es/b.Luego sal ."), ["No debe haber un espacio antes de «.»"])

    def test_posiciones_utf16(self):
        texto = "😀 La casa 😀 tambien , sí"
        partes = [en_navegador(texto, m["offset"], m["offset"] + m["length"]) for m in self.revisar(texto)]
        self.assertEqual(partes, ["tambien", " "])

    def test_cada_palabra_se_busca_una_vez(self):
        with mock.patch.object(app, "_revisar_palabra", side_effect=lambda p: time.sleep(0.05) or ["x"]) as f:
            with ThreadPoolExecutor(8) as hilos:
                list(hilos.map(lambda _: self.revisar("palabrainventadauno"), range(8)))
        self.assertEqual(f.call_count, 1)


class Posiciones(unittest.TestCase):
    def test_conversor(self):
        self.assertEqual(app.longitud_utf16("año"), 3)
        self.assertEqual(app.longitud_utf16("😀a𝑥"), 5)
        convertir = app.conversor_utf16("a😀b")
        self.assertEqual([convertir(i) for i in range(4)], [0, 1, 3, 4])

    def test_frases_con_varios_espacios(self):
        texto = "Hola a todos.   Adiós a todos.\u00a0 Hola a todos."
        frases = list(app.localizar_frases(texto))
        self.assertEqual([f for _, f in frases], ["Hola a todos.", "Adiós a todos.", "Hola a todos."])
        for inicio, frase in frases:
            self.assertEqual(texto[inicio:inicio + len(frase)], frase)
        self.assertEqual(len({inicio for inicio, _ in frases}), 3)

    def test_parrafo_con_emojis_y_espacios(self):
        parrafo = "😀 La OMS es así.   El puente 😀 fue construido por los romanos.  Sin embargo es bonito."
        r = cliente.post("/analyse_paragraph", json={"parrafo": parrafo, "start": 100})
        comentarios = r.json()["comentarios"]

        def subrayado(nombre):
            return [en_navegador(parrafo, c["start"] - 100, c["end"] - 100)
                    for c in comentarios if c["name"] == nombre]

        self.assertEqual(subrayado("siglas"), ["OMS"])
        self.assertEqual(subrayado("estadística"), [parrafo])
        self.assertEqual([s.lower() for s in subrayado("conectoresPunt")], ["sin embargo"])
        self.assertTrue(subrayado("pasiva"))
        self.assertTrue(all("construido" in s for s in subrayado("pasiva")), subrayado("pasiva"))
        con_frase = [c for c in comentarios if c.get("oracion") and c.get("inicioFrase") is not None]
        self.assertTrue(con_frase)
        for c in con_frase:
            ini = c["inicioFrase"] - 100
            self.assertEqual(en_navegador(parrafo, ini, ini + app.longitud_utf16(c["oracion"])), c["oracion"])

    def test_analyse_text_avanza_en_utf16(self):
        texto = "Hola 😀😀 a todos.\n\nLa OMS 😀 es así."
        r = cliente.post("/analyse_text", json={"text": texto, "intencionalidad": FIN}).json()
        siglas = [c for c in r["3"]["comentarios"] if c["name"] == "siglas"]
        self.assertEqual([en_navegador(texto, c["start"], c["end"]) for c in siglas], ["OMS"])
        estad = r["global"]["comentarios"][0]["global"][0]
        self.assertEqual(en_navegador(texto, estad["start"], estad["end"]), texto)


class Cache(unittest.TestCase):
    def test_un_solo_calculo(self):
        cache, llamadas = app.CacheLRU(4), []

        def calcular():
            llamadas.append(1)
            time.sleep(0.1)
            return None  # None también es un valor que se guarda

        with ThreadPoolExecutor(20) as hilos:
            self.assertEqual(list(hilos.map(lambda _: cache.obtener("a", calcular), range(20))), [None] * 20)
        self.assertEqual(len(llamadas), 1)
        self.assertIn("a", cache)

    def test_el_error_llega_a_todos_y_no_se_guarda(self):
        cache, llamadas = app.CacheLRU(4), []

        def fallar():
            llamadas.append(1)
            time.sleep(0.1)
            raise RuntimeError("sin memoria")

        with ThreadPoolExecutor(10) as hilos:
            futuros = [hilos.submit(cache.obtener, "a", fallar) for _ in range(10)]
            for f in futuros:
                self.assertRaises(RuntimeError, f.result, 5)
        self.assertEqual(len(llamadas), 1)
        self.assertNotIn("a", cache)
        self.assertEqual(cache.obtener("a", lambda: 7), 7)

    def test_claves_distintas_a_la_vez(self):
        cache, barrera = app.CacheLRU(4), threading.Barrier(2, timeout=5)
        with ThreadPoolExecutor(2) as hilos:  # si una clave bloquease a la otra, la barrera caducaría
            self.assertEqual(list(hilos.map(lambda k: cache.obtener(k, lambda: barrera.wait() * 0 + k), [1, 2])), [1, 2])

    def test_descarta_lo_menos_usado(self):
        cache = app.CacheLRU(2)
        for clave in ("a", "b", "a", "c"):
            cache.obtener(clave, lambda: clave)
        self.assertEqual([k in cache for k in "abc"], [True, False, True])

    def test_peticiones_simultaneas(self):
        parrafo, texto = "Un párrafo que nadie ha pedido antes.", "Un texto que nadie ha pedido antes."
        lento = lambda f: lambda *a: time.sleep(0.2) or f(*a)
        with mock.patch.object(app, "analizar_parrafo", side_effect=lento(app.analizar_parrafo)) as p, \
                mock.patch.object(app, "_calcular_globales", side_effect=lento(app._calcular_globales)) as g, \
                ThreadPoolExecutor(28) as hilos:
            parrafos = [hilos.submit(cliente.post, "/analyse_paragraph", json={"parrafo": parrafo, "start": i})
                        for i in range(14)]
            globales = [hilos.submit(cliente.post, "/analyse_document", json={"texto": texto, "intencionalidad": FIN})
                        for _ in range(14)]
            respuestas = [f.result(20).json() for f in parrafos]
            documentos = [f.result(20).json() for f in globales]
        self.assertEqual((p.call_count, g.call_count), (1, 1))
        self.assertEqual([r["comentarios"][0]["start"] for r in respuestas], list(range(14)))
        ids = [c["id"] for r in respuestas for c in r["comentarios"]]
        ids += [c["id"] for d in documentos for b in d["comentarios_globales"] for cs in b.values() for c in cs]
        self.assertEqual(len(ids), len(set(ids)))

    def test_lo_cacheado_no_cuenta_como_trabajo_de_gpu(self):
        estimador = app.EstimadorEspera()
        with estimador.trabajo(3), estimador.trabajo(0):
            self.assertEqual(estimador.estado()["peticiones_en_curso"], 1)
        self.assertEqual(estimador.estado()["peticiones_en_curso"], 0)


class Sugerencias(unittest.TestCase):
    PETICION = {"oracion": "Es una cosa rara.", "palabra": "cosa", "criterio": "baul"}

    def pedir(self, *respuestas, timeout=5):
        with OllamaFalso(*respuestas) as falso, \
                mock.patch.object(models, "cliente_ollama", ollama.Client(host=falso.url, timeout=timeout)), \
                mock.patch.object(models, "cargar_modelo_en_segundo_plano") as self.carga, \
                mock.patch.object(app, "obtenerSugerencia", models.obtenerSugerencia):
            return cliente.post("/generar_sugerencia", json=self.PETICION)

    def test_exito(self):
        r = self.pedir(" Es un objeto raro.\n")
        self.assertEqual((r.status_code, r.json()), (200, {"sugerencia": "Es un objeto raro."}))

    def test_sin_cambios(self):
        for respuesta in ("SIN_CAMBIOS", '"SIN_CAMBIOS".', "  "):
            r = self.pedir(respuesta)
            self.assertEqual(r.status_code, 200)
            self.assertIsNone(r.json()["sugerencia"])
            self.assertTrue(r.json()["mensaje"])

    def test_fallos_de_ollama(self):
        for respuesta in (500, 404, None):
            r = self.pedir(respuesta, timeout=0.3)
            self.assertEqual(r.status_code, 503, respuesta)
            self.assertTrue(r.json()["error"])
            # Solo si se agota el tiempo: puede que el modelo se estuviera cargando y el corte lo haya cancelado
            self.assertEqual(self.carga.called, respuesta is None)
        with mock.patch.object(models, "cliente_ollama", ollama.Client(host="http://127.0.0.1:9", timeout=1)), \
                mock.patch.object(app, "obtenerSugerencia", models.obtenerSugerencia):
            self.assertEqual(cliente.post("/generar_sugerencia", json=self.PETICION).status_code, 503)

    def test_configuracion(self):
        self.assertEqual(models.cliente_ollama._client.timeout.read, 25)
        for valor, esperado in [("", "http://ollama:11434"), ("gpu", "http://gpu:11434"),
                                ("gpu:80", "http://gpu:80"), ("https://gpu/x/", "https://gpu/x")]:
            with mock.patch.dict(os.environ, {"OLLAMA_HOST": valor}):
                self.assertEqual(models.url_ollama("http://ollama:11434"), esperado)


class Tablas(unittest.TestCase):
    BUENA = ("[[ ## es_posible ## ]]\nTrue.\n[[ ## caption ## ]]\nPeces & <b>algas</b>\n[[ ## tabla_html ## ]]\n"
             "<table class='x'><tr><td>1</td></tr></table>\n[[ ## razon ## ]]\nHay datos.\n[[ ## completed ## ]]")

    def pedir(self, *respuestas, timeout=5):
        with OllamaFalso(*respuestas) as falso:
            lm = dspy.LM(obs.lm.model, api_base=falso.url, think=False, timeout=timeout,
                         num_retries=obs.lm.num_retries, cache=False)
            with mock.patch.object(obs.generador_tabla, "lm", lm):
                return cliente.post("/generar_tabla", json={"texto": "Uno: 1"}), falso.peticiones

    def generar(self, **campos):
        resultado = types.SimpleNamespace(**{"es_posible": "True", "caption": "T", "tabla_html": "", "razon": "", **campos})
        with mock.patch.object(obs, "generador_tabla", return_value=resultado):
            return obs.generar_tabla_html("texto")

    def test_exito(self):
        r, _ = self.pedir(self.BUENA)
        self.assertEqual(r.status_code, 200)
        self.assertEqual(set(r.json()), {"success", "html", "caption", "message"})
        self.assertEqual(r.json()["html"].replace("\n", ""),
                         "<table><caption>Peces &amp; &lt;b&gt;algas&lt;/b&gt;</caption>"
                         "<tbody><tr><td>1</td></tr></tbody></table>")

    def test_sin_reintentos_si_tarda_o_falla(self):
        for respuesta in (None, 500):
            inicio = time.perf_counter()
            r, peticiones = self.pedir(respuesta, timeout=0.5)
            self.assertEqual((r.status_code, peticiones), (503, 1))
            self.assertTrue(r.json()["error"])
            self.assertLess(time.perf_counter() - inicio, 5)
        self.assertLess(obs.lm.kwargs["timeout"], 120)
        self.assertEqual(obs.lm.num_retries, 0)

    def test_repite_si_no_entiende_el_formato(self):
        en_json = json.dumps({"es_posible": "True", "caption": "T", "tabla_html": "<table><tr><td>1</table>", "razon": ""})
        r, peticiones = self.pedir("no sé seguir el formato", en_json)
        self.assertEqual((r.status_code, r.json()["success"], peticiones), (200, True, 2))
        self.assertEqual(self.pedir("nada")[0].status_code, 503)

    def test_lista_blanca(self):
        html = self.generar(tabla_html="""```html
            <table onclick="a()" border=1><thead><tr><th colspan="2" style="x" rowspan="1;x">A<script>alert(1)</script></th></tr></thead>
            <tbody><tr><td><img src=x onerror=alert(1)>1 &lt;i&gt;</td><td rowspan=2><a href="javascript:x">dos<br>tres</a></td></tr></tbody>
            <tfoot><tr><td>fin</td></tr></tfoot></table><iframe src=x></iframe>```""")["html"]
        self.assertEqual(html.replace("\n", ""),
                         '<table><caption>T</caption><thead><tr><th colspan="2">A</th></tr></thead><tbody><tr>'
                         '<td>1 &lt;i&gt;</td><td rowspan="2">dos tres</td></tr></tbody>'
                         '<tfoot><tr><td>fin</td></tr></tfoot></table>')

    def test_si_y_no(self):
        for si in ("True", "True.", "**true**", "Sí", True):
            self.assertTrue(obs.es_afirmativo(si), si)
        for no in ("False", "No", "", None, "Si hubiera datos, True"):
            self.assertFalse(obs.es_afirmativo(no), no)

    def test_tabla_vacia_no_es_exito(self):
        for html in (None, "", "None", "<table></table>", "<table><tr><td> </td></tr></table>"):
            r = self.generar(tabla_html=html, caption=None)
            self.assertFalse(r["success"], html)
            self.assertIsNone(r["html"])


class Peticiones(unittest.TestCase):
    def test_resumen_sin_palabras(self):
        for texto in ("", "...", "😀😀", " \n", "Hola a todos."):
            r = cliente.post("/resumen", json={"text": texto})
            self.assertEqual(r.status_code, 200, texto)
            self.assertIn("Índice de Fernández-Huerta", r.json())

    def test_analisis_sin_palabras(self):
        for texto in ("", "...", "😀", "\n\n"):
            r = cliente.post("/analyse_text", json={"text": texto, "intencionalidad": FIN})
            self.assertEqual(r.status_code, 200, texto)

    def test_peticiones_invalidas(self):
        rutas = {
            "/spellcheck": [{}, {"texto": 3}],
            "/resumen": [{}, {"text": None}],
            "/analyse_paragraph": [{}, {"parrafo": "a"}, {"parrafo": 1, "start": 0}, {"parrafo": "a", "start": None},
                                   {"parrafo": "a", "start": "0"}],
            "/analyse_document": [{}, {"texto": "a"}, {"texto": "a", "intencionalidad": [{}]}],
            "/analyse_text": [{}, {"text": "a"}, {"text": [], "intencionalidad": FIN}],
            "/generar_sugerencia": [{}, {"oracion": "a", "criterio": []}, {"oracion": " ", "criterio": "baul"}],
            "/generar_tabla": [{}, {"texto": {}}],
        }
        for ruta, cuerpos in rutas.items():
            for cuerpo in cuerpos:
                r = cliente.post(ruta, json=cuerpo)
                self.assertEqual(r.status_code, 400, (ruta, cuerpo))
                self.assertTrue(r.json()["error"])
            for roto in (b"{", b"", b"[1]", b"\xff"):
                r = cliente.post(ruta, content=roto, headers={"Content-Type": "application/json"})
                self.assertIn(r.status_code, (400, 422), (ruta, roto))
                self.assertTrue(r.json())

    def test_medio_emoji(self):
        r = cliente.post("/analyse_paragraph", content=b'{"parrafo": "Hola \\ud83d a la OMS.", "start": 0}')
        self.assertEqual(r.status_code, 200)

    def test_legibilidad_cero_no_es_un_aviso(self):
        with mock.patch.object(app, "indice_szigriszt_pazos", return_value=(0, "")):
            self.assertNotIn("szigrisztPazos", [c["name"] for c in app.legibility_paragraph("...", 0)])


class Ventanas(unittest.TestCase):
    def test_ventanas(self):
        simulados = {"torch": types.ModuleType("torch"), "modeling_openjev": types.ModuleType("modeling_openjev")}
        simulados["modeling_openjev"].ENT = 0
        simulados["modeling_openjev"].OpenJevCrossEncoder = object
        spec = importlib.util.spec_from_file_location("openjev_real", RAIZ / "openjev_decide.py")
        modulo = importlib.util.module_from_spec(spec)
        with mock.patch.dict(sys.modules, simulados):
            spec.loader.exec_module(modulo)
        jev = modulo.OpenJev(types.SimpleNamespace(tok=None, max_len=4096))
        texto = "".join(chr(0x4E00 + i % 20000) for i in range(30000))
        ventanas = jev._windows(texto)
        self.assertTrue(all(len(v) <= 11000 for v in ventanas))
        for a, b in zip(ventanas, ventanas[1:]):
            self.assertEqual(a[-2000:], b[:2000])
        self.assertEqual(ventanas[0] + "".join(v[2000:] for v in ventanas[1:]), texto)


if __name__ == "__main__":
    unittest.main()
