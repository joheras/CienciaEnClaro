import copy
import threading
import uuid
from bisect import bisect_left
from collections import OrderedDict
from concurrent.futures import Future

import functools
import json
import traceback

import anyio

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
import uvicorn
import asyncio

import dspy
import nltk
# Importamos los módulos
from modules.morfosintaxis import *
from modules.lexsem import *
from modules.legibility import *
from modules.models import *
from modules.pragdisc import *
from modules.observaciones_llm import *
from modules.filtro_observaciones import *
from modules.cola import EstimadorEspera, unidades_parrafo, unidades_documento

from spellchecker import SpellChecker
import re
from openjev_decide import OpenJev

jev = OpenJev.from_pretrained("AlexWortega/openjev", subfolder="qwen3.5-4b-nli-v5", device="cuda")

spell = SpellChecker(language="es")
#vocabulario_spacy = [
#    lexema.text.lower()
#    for lexema in nlp.vocab
#    if lexema.is_alpha
#]
#spell.word_frequency.load_words(vocabulario_spacy)

# Datos con los que nltk separa las oraciones. Solo se descargan si faltan: así arranca también sin conexión.
try:
    nltk.data.find("tokenizers/punkt_tab")
except LookupError:
    nltk.download("punkt_tab")

app = FastAPI()
estimador = EstimadorEspera()

# Los análisis y las llamadas a Ollama pasan casi todo el tiempo esperando turno en la GPU. Si usaran el
# grupo de hilos por defecto (40), con muchos en cola lo ocuparían entero y dejarían sin hilo a todo lo
# demás: servir la página y los estáticos, el corrector, /estado_cola. Por eso tienen su propio grupo.
hilos_modelos = anyio.CapacityLimiter(200)


async def en_hilo_modelos(func, *args):
    return await anyio.to_thread.run_sync(functools.partial(func, *args), limiter=hilos_modelos)


# El proxy de la universidad que hay delante de Apache corta las respuestas que pasan 120 s sin enviar
# nada (504). Con mucha carga, un análisis puede esperar más que eso su turno en la GPU.
LATIDO_SEG = 15


async def respuesta_con_latido(unidades, func, *args):
    """Ejecuta un análisis y devuelve su resultado como JSON. Si tarda más de LATIDO_SEG, envía un espacio
    cada LATIDO_SEG segundos mientras espera y después el JSON: los espacios iniciales no cambian el JSON,
    así que el navegador lo lee igual, y la conexión nunca pasa 120 s callada."""
    async def trabajo():
        with estimador.trabajo(unidades):
            return await en_hilo_modelos(func, *args)

    tarea = asyncio.create_task(trabajo())
    tarea.add_done_callback(lambda t: t.cancelled() or t.exception())  # sin avisos si el cliente se va
    terminadas, _ = await asyncio.wait({tarea}, timeout=LATIDO_SEG)
    if terminadas:
        return JSONResponse(content=tarea.result())  # rápido: como siempre, errores incluidos

    async def cuerpo():
        # A partir de aquí el código de estado ya es 200: si el análisis falla, se avisa en el propio JSON
        yield b" "
        while not (await asyncio.wait({tarea}, timeout=LATIDO_SEG))[0]:
            yield b" "
        try:
            resultado = tarea.result()
        except Exception:
            traceback.print_exc()
            resultado = {"error": "Error interno del servidor"}
        yield json.dumps(resultado, ensure_ascii=False, separators=(",", ":")).encode("utf-8")

    return StreamingResponse(cuerpo(), media_type="application/json")


@app.middleware("http")
async def frontend_sin_cache(request: Request, call_next):
    """Sin Cache-Control, cada navegador decide cuánto reutiliza app.js y compañía, y tras un despliegue
    puede seguir con la versión vieja. Con no-cache comprueba siempre si hay una nueva (si no la hay,
    el servidor responde 304 y reutiliza su copia)."""
    response = await call_next(request)
    if request.url.path == "/" or request.url.path.startswith("/static/"):
        response.headers["Cache-Control"] = "no-cache"
    return response


@app.get("/estado_cola")
async def estado_cola():
    """Datos para que el navegador estime cuánto tardará un análisis: tiempo = unidades x seg_por_unidad x
    (peticiones_en_curso + 1). Las unidades se cuentan igual que en modules/cola.py."""
    return estimador.estado()

@app.get("/")
async def root():
    return FileResponse("static/index.html")

# Servir estáticos
app.mount("/static", StaticFiles(directory="static"), name="static")

def conversor_utf16(texto):
    """Devuelve una función que pasa una posición de texto en Python a la del navegador. Python cuenta puntos
    de código y JavaScript unidades UTF-16, donde un emoji y otros caracteres poco habituales ocupan dos."""
    if not texto or max(texto) <= "\uffff":
        return lambda posicion: posicion
    dobles = [i for i, caracter in enumerate(texto) if caracter > "\uffff"]
    return lambda posicion: posicion + bisect_left(dobles, posicion)


def longitud_utf16(texto):
    return conversor_utf16(texto)(len(texto))


def posiciones_a_utf16(comentarios, texto):
    """Convierte las posiciones de los comentarios, que deben ser relativas a texto."""
    convertir = conversor_utf16(texto)
    for comentario in comentarios:
        for campo in ("start", "end", "inicioFrase"):
            if isinstance(comentario.get(campo), int):
                comentario[campo] = convertir(comentario[campo])


def localizar_frases(texto):
    """Oraciones de nltk con su posición real en texto: entre dos oraciones puede haber varios espacios."""
    cursor = 0
    for frase in nltk.sent_tokenize(texto, language="spanish"):
        inicio = texto.find(frase, cursor)
        if inicio == -1:
            inicio = cursor
        cursor = inicio + len(frase)
        yield inicio, frase


class PeticionInvalida(Exception):
    """El cuerpo de la petición no tiene la forma esperada."""


@app.exception_handler(PeticionInvalida)
async def responder_peticion_invalida(request: Request, exc: PeticionInvalida):
    return JSONResponse({"error": str(exc)}, status_code=400)


async def leer_json(request: Request):
    try:
        data = await request.json()
    except (ValueError, RecursionError):
        raise PeticionInvalida("El cuerpo de la petición no es un JSON válido.")
    if not isinstance(data, dict):
        raise PeticionInvalida("El cuerpo de la petición debe ser un objeto JSON.")
    return data


def campo_texto(data, campo):
    valor = data.get(campo)
    if not isinstance(valor, str):
        raise PeticionInvalida(f"Falta el campo «{campo}» o no es un texto.")
    # Una selección puede cortar un emoji por la mitad, y ese medio carácter no se puede codificar al responder
    return re.sub("[\ud800-\udfff]", "\ufffd", valor)


def campo_intencionalidad(data):
    fin = data.get("intencionalidad")
    if isinstance(fin, str) or (isinstance(fin, list) and all(isinstance(f, str) for f in fin)):
        return fin
    raise PeticionInvalida("Falta el campo «intencionalidad» o no es una lista de textos.")


MAX_CANDIDATOS = 8
_TILDES = str.maketrans("áéíóú", "aeiou")
_VOCAL_CON_TILDE = dict(zip("aeiou", "áéíóú"))

# Direcciones web, correos y siglas con puntos (EE.UU.): ni sus palabras ni su puntuación se corrigen.
# Un dominio sin http ni www solo se reconoce si no puede ser una frase sin espacio tras el punto («fin.es»).
_NO_CORREGIR = re.compile(
    r"(?:https?://|www\.)[^\s<>«»\"]*[^\s<>«»\".,;:!?()]"
    r"|(?<![\w.+-])[\w.+-]+@[\w-]+(?:\.[\w-]+)+"
    r"|(?<![\w.-])[\w-]+(?:\.[\w-]+)*\.(?:com|org|net|edu|gov|eu|info)\b(?:/[^\s<>«»\"]*[^\s<>«»\".,;:!?()])?"
    r"|(?<![\w.-])[\w-]+(?:\.[\w-]+)+\.es\b(?:/[^\s<>«»\"]*[^\s<>«»\".,;:!?()])?"
    r"|\b(?:[A-ZÁÉÍÓÚÜÑ]{1,2}\.)+[A-ZÁÉÍÓÚÜÑ]{1,2}\b",
)


def _lema_conocido(palabra):
    doc = nlp(palabra)
    return bool(doc) and bool(spell.known([doc[0].lemma_.lower()]))


def _variantes_de_tilde(palabra):
    """Formas válidas que solo se diferencian de palabra en las tildes: habian -> habían."""
    base = palabra.translate(_TILDES)
    formas = {base} | {base[:i] + _VOCAL_CON_TILDE[c] + base[i + 1:]
                       for i, c in enumerate(base) if c in _VOCAL_CON_TILDE}
    formas.discard(palabra)
    return {forma for forma in formas if spell.known([forma]) or _lema_conocido(forma)}


def _revisar_palabra(palabra):
    """Devuelve None si la palabra (en minúsculas) es correcta, o la lista de candidatos para corregirla."""
    # Comprobar la palabra completa
    if spell.known([palabra]):
        return None

    # Si el lema es conocido, la forma puede ser una variante morfológica válida
    doc = nlp(palabra)
    if not doc or doc[0].morph.get("VerbForm") == ["Part"] or _lema_conocido(palabra):
        return None

    # Si ni la palabra ni su lema son conocidos, la consideramos posible error. Buscar a dos letras de
    # distancia es lo más lento, y si basta con poner una tilde no hace falta.
    tildes = _variantes_de_tilde(palabra)
    if tildes:
        candidatos = tildes | set(spell.known(spell.edit_distance_1(palabra)))
    else:
        candidatos = spell.candidates(palabra) or set()
    sin_tildes = palabra.translate(_TILDES)
    return sorted(candidatos, key=lambda c: (c.translate(_TILDES) != sin_tildes, -spell[c], c))[:MAX_CANDIDATOS]


def revisar_palabra(palabra):
    """Como _revisar_palabra, pero cada palabra se busca una sola vez: el navegador envía el texto entero
    cada vez que se deja de escribir."""
    return _cache_palabras.obtener(palabra, lambda: _revisar_palabra(palabra))


@app.post("/spellcheck")
def spellcheck(data: dict):
    texto = campo_texto(data, "texto")
    utf16 = conversor_utf16(texto)
    # Lo que no se corrige se tapa con ceros, que conservan las posiciones y no dan ningún aviso
    texto = _NO_CORREGIR.sub(lambda m: "0" * len(m.group()), texto)

    matches = []

    # ORTOGRAFÍA
    for match in re.finditer(r"\b[\wáéíóúüñÁÉÍÓÚÜÑ]+\b", texto):
        palabra = match.group()

        # Ni números y fórmulas (CO2, 10km) ni siglas en mayúsculas (OMS)
        if any(c.isdigit() for c in palabra) or (len(palabra) > 1 and palabra.isupper()):
            continue

        # Sin candidatos suele ser un término correcto que falta en el diccionario («fotosíntesis»): no se marca
        candidatos = revisar_palabra(palabra.lower())
        if not candidatos:
            continue

        matches.append({
            "offset": match.start(),
            "length": len(palabra),
            "tipo": "ortografia",
            "mensaje": f"Posible error ortográfico: {palabra}",
            "replacements": candidatos
        })

    # -------------------------------------------------
    # PUNTUACIÓN
    # -------------------------------------------------

    # Espacio antes de , . ; : ! ?
    for match in re.finditer(r"\s+[,.!?;:]", texto):
        signo = match.group().strip()

        # Unos puntos suspensivos sí pueden ir tras un espacio: «y entonces ...»
        if texto.startswith("...", match.end() - 1):
            continue

        # El rango que subrayamos será solo el espacio
        offset = match.start()
        length = len(match.group()) - 1

        matches.append({
            "offset": offset,
            "length": length,
            "tipo": "puntuacion",
            "mensaje": f"No debe haber un espacio antes de «{signo}»",
            "replacements": []
        })

    # Falta de espacio después de , . ; :
    for match in re.finditer(r"[,.;:!?][A-Za-zÁÉÍÓÚÜÑáéíóúüñ]", texto):
        signo = match.group()[0]

        # No marcar signos que forman números como 3.14
        if signo == "." and match.start() > 0:
            anterior = texto[match.start() - 1]
            siguiente = match.group()[1]

            if anterior.isdigit() and siguiente.isdigit():
                continue

        matches.append({
            "offset": match.start(),
            "length": 2,
            "tipo": "puntuacion",
            "mensaje": f"Debe haber un espacio después de «{signo}»",
            "replacements": []
        })

    for m in matches:
        inicio = utf16(m["offset"])
        m["length"] = utf16(m["offset"] + m["length"]) - inicio
        m["offset"] = inicio

    return {"matches": matches}


#Cuando nos pidan analizar el texto completo lo que vamos a hacer es dividir el texto en
# párrafos y hacer el análisis de cada uno de esos párrafos.
def dividir_parrafos(texto):
    return texto.split("\n")

# Nos analiza todos los índices para un párrafo dado
def analizar_parrafo(jev,texto, inicioParrafo, texto_completo=None):
    result = []

    evaluaciones_llm = evaluate_sentences(jev,texto)
    evaluaciones_palabras_llm = evaluate_words(jev,texto)

    total_oraciones = 0
    oraciones_largas = 0

    resultado_morf = morfosintaxis_paragraph(texto, inicioParrafo, evaluaciones_llm)
    resultado_lexsem = lexsem_paragraph(texto, inicioParrafo, evaluaciones_llm, evaluaciones_palabras_llm)
    resultado_pragdis = pragdisc_paragraph(texto, inicioParrafo, evaluaciones_llm)
    resultado_estad = stadistics_paragraph(texto, inicioParrafo)

    # Contar métricas
    frases = nltk.sent_tokenize(texto, language="spanish")
    total_oraciones = len(frases)

    for frase in frases:
        if oracion_larga(frase)[0]:
            oraciones_largas += 1

    result.extend(resultado_estad)
    result.extend(resultado_morf)
    result.extend(resultado_lexsem)
    result.extend(resultado_pragdis)
    errores_por_tipo = {}
    for item in resultado_morf:
        tipo = item["name"]
        if tipo not in errores_por_tipo:
            errores_por_tipo[tipo] = set()
        errores_por_tipo[tipo].add(item["start"]) # Para saber qué oracion es

    porcentajes = {}
    for tipo, errores in errores_por_tipo.items():
        if total_oraciones > 0:
            porcentajes[tipo] = round((len(errores) / total_oraciones) * 100, 1)
        else:
            porcentajes[tipo] = 0
    #result.extend(legibility_paragraph(texto, inicioParrafo))

    return {
        "comentarios": result,
        "stats": {
            "total_oraciones": total_oraciones,
            "porcentajes": porcentajes
        }
    }

@app.post("/analyse_document")
async def analyse_document(request: Request):
    data = await leer_json(request)
    texto = campo_texto(data, "texto")
    fin = campo_intencionalidad(data)
    unidades = 0 if globales_en_cache(texto, fin) else unidades_documento(texto)
    return await respuesta_con_latido(unidades, analizar_documento, texto, fin)


def analizar_documento(texto, fin):
    return {"comentarios_globales": globales(texto, fin)}

@app.post("/analyse_paragraph")
async def analyse_paragraph(request: Request):
    """ Dado un párrafo devuelve un resumen de dicho párrafo con los índices que no cumplen las características deseadas"""
    data = await leer_json(request)
    texto = campo_texto(data, "parrafo")
    inicioParrafo = data.get("start")
    if type(inicioParrafo) is not int:
        raise PeticionInvalida("Falta el campo «start» o no es un número entero.")
    unidades = 0 if parrafo_en_cache(texto) else unidades_parrafo(texto)
    return await respuesta_con_latido(unidades, analizar_parrafo_cacheado, jev, texto, inicioParrafo)


# Nos analiza todos los índices para todo el texto
@app.post("/analyse_text")
async def analyse_text(request: Request):
    """ Dado un texto devuelve un resumen de dicho texto con los índices que no cumplen las características deseadas"""
    data = await leer_json(request)
    texto = campo_texto(data, "text")
    fin = campo_intencionalidad(data)

    unidades = sum(unidades_parrafo(p) for p in dividir_parrafos(texto)) + unidades_documento(texto)
    return await respuesta_con_latido(unidades, analizar_texto, texto, fin)


def analizar_texto(texto, fin):
    parrafos = dividir_parrafos(texto)
    resultados = {} # Aquí voy a almacenar todos los comentarios por parrafo

    inicio = 0
    for i, parrafo in enumerate(parrafos, start=1):
        data_parrafo = analizar_parrafo_cacheado(jev, parrafo, inicio)
        resultados[i] = {
            "comentarios": data_parrafo["comentarios"],
            "stats": data_parrafo["stats"]
        }
        inicio = inicio + longitud_utf16(parrafo) + 1 # +1 por el salto de línea
    resultados["global"] = {
        #"comentarios": stadistics_text(texto),
        "comentarios": globales(texto, fin),
    "stats": ""}
    return resultados


def morfosintaxis_paragraph(texto, inicioParrafo, evaluaciones_llm=None):
    """ Dado un párrafo devuelve un resumen de dicho párrafo con los índices morfosintácticos que no cumplen las características deseadas"""
    result = []
    oraciones_llm = evaluaciones_llm.get('oracion', []) if evaluaciones_llm else []
    parrafos_llm = evaluaciones_llm.get('parrafo', []) if evaluaciones_llm else []
    if texto != '\n' and texto!='':
        finParrafo = inicioParrafo + len(texto)

        parrafoCorto = parrafo_corto(texto)
        if parrafoCorto[0]:
            resumen = {
                "id": str(uuid.uuid4()),
                "start": inicioParrafo,
                "end": finParrafo,
                "text": "Párrafo-oración",
                "description": f"El párrafo es demasiado corto, debería tener mínimo dos oraciones y tiene {parrafoCorto[1]}.",
                "type": "morfosintaxis",
                "name": "parrafoCorto",
                "suggestion": "false"
            }
            result.append(resumen)
        parrafoLargo = parrafo_largo(texto)
        if parrafoLargo[0]:
            resumen = {
                "id": str(uuid.uuid4()),
                "start": inicioParrafo,
                "end": finParrafo,
                "text": "Párrafo largo",
                "description": f"El párrafo es demasiado largo, debería tener máximo cinco oraciones y tiene {parrafoLargo[1]}.",
                "type": "morfosintaxis",
                "name": "parrafoLargo",
                "suggestion": "false"
            }
            result.append(resumen)
        for ora in oraciones_llm:
            if ora["aspecto"] == "inciso":
                resumen = {
                    "id": str(uuid.uuid4()),
                    "start": inicioParrafo + ora['inicio'],
                    "end": inicioParrafo + ora['inicio'] + len(ora['oracion']),
                    "text": "Uso de incisos o aclaraciones",
                    "type": "morfosintaxis",
                    "name": "inciso",
                    "description": ora["razonamiento"],
                    "suggestion": "false"
                }
                result.append(resumen)
            if ora["aspecto"] == "modificador":
                resumen = {
                    "id": str(uuid.uuid4()),
                    "start": inicioParrafo + ora['inicio'],
                    "end": inicioParrafo + ora['inicio'] + len(ora['oracion']),
                    "text": "Uso de modificadores o complementos entre sujeto y verbo",
                    "type": "morfosintaxis",
                    "name": "modificador",
                    "description": ora["razonamiento"],
                    "suggestion": "false"
                }
                result.append(resumen)
            if ora["aspecto"] == "coordinada":
                resumen = {
                    "id": str(uuid.uuid4()),
                    "start": inicioParrafo + ora['inicio'],
                    "end": inicioParrafo + ora['inicio'] + len(ora['oracion']),
                    "text": "Exceso de coordinaciones",
                    "description": f"Se debe evitar el abuso de oraciones coordinadas.",
                    "type": "morfosintaxis",
                    "name": "coordinada",
                    "suggestion": "false"
                }
                result.append(resumen)
            if ora["aspecto"] == "yuxtaposicion":
                resumen = {
                    "id": str(uuid.uuid4()),
                    "start": inicioParrafo + ora['inicio'],
                    "end": inicioParrafo + ora['inicio'] + len(ora['oracion']),
                    "text": "Exceso de yuxtaposiciones",
                    "description": f"Se debe evitar el abuso de oraciones yuxtapuestas.",
                    "type": "morfosintaxis",
                    "name": "yuxtapuesta",
                    "suggestion": "false"
                }
                result.append(resumen)
            if ora["aspecto"] == "concordancia":
                resumen = {
                    "id": str(uuid.uuid4()),
                   "start": inicioParrafo + ora['inicio'],
                    "end": inicioParrafo + ora['inicio'] + len(ora['oracion']),
                    "text": "Falta de concordancia",
                    "description": f"No debe haber faltas de concordancia.",
                    "type": "morfosintaxis",
                    "name": "concordancia"
                }
                result.append(resumen)
            if ora["aspecto"] == "gerundio":
                resumen = {
                    "id": str(uuid.uuid4()),
                    "start": inicioParrafo + ora['inicio'],
                    "end": inicioParrafo + ora['inicio'] + len(ora['oracion']),
                    "text": "Uso erróneo del gerundio",
                    "description": f"No debe usarse el gerundio de posterioridad.",
                    "type": "morfosintaxis",
                    "name": "gerundio"
                }
                result.append(resumen)
            if ora["aspecto"] == "negativas":
                resumen = {
                    "id": str(uuid.uuid4()),
                    "start": inicioParrafo + ora['inicio'],
                    "end": inicioParrafo + ora['inicio'] + len(ora['oracion']),
                    "text": "Acumulación de negaciones en la oración",
                    "description": f"No deben acumularse las palabras de modalidad negativa en una misma oracion.",
                    "type": "morfosintaxis",
                    "name": "negacion"
                }
                result.append(resumen)
            if ora["aspecto"] == "relativa":
                resumen = {
                    "id": str(uuid.uuid4()),
                        "start": inicioParrafo + ora['inicio'],
                        "end": inicioParrafo + ora['inicio'] + len(ora['oracion']),
                        "text": "Oración de relativo compleja",
                        "description": f"Se debe evitar el uso de relativos complejos.",
                        "type": "morfosintaxis",
                        "name": "relativo",
                     "suggestion": "false"
                }
                result.append(resumen)
        for parraf in parrafos_llm:
            if parraf['aspecto'] == "uso_abundante_negativas":
                resumen = {
                    "id": str(uuid.uuid4()),
                    "start": inicioParrafo,
                    "end": finParrafo,
                    "text": "Uso abundante de formulaciones negativas en el texto",
                    "description": f"No deben acumularse oraciones con varias palabras de modalidad negativa.",
                    "type": "morfosintaxis",
                    "name": "negacion"
                }
                result.append(resumen)
        eliptico = sujeto_eliptico(texto)
        if eliptico:
            resumen = {
                "id": str(uuid.uuid4()),
                "start": inicioParrafo,
                "end": finParrafo,
                "text": "Sujeto elíptico reiterado",
                "description": f"El párrafo contiene varias oraciones seguidas con sujeto elíptico.",
                "type": "morfosintaxis",
                "name": "eliptico",
                "suggestion": "false"
            }
            result.append(resumen)

        frases = list(localizar_frases(texto))

        CHUNK_SIZE = 2 # Procesamos 5 frases por vez
        for i in range(0, len(frases), CHUNK_SIZE):
            chunk = frases[i:i+CHUNK_SIZE]
            for posicion, frase in chunk:
                inicioFrase = inicioParrafo + posicion
                finFrase = inicioFrase + len(frase)
                oracionLarga = oracion_larga(frase)
                if oracionLarga[0]:
                    resumen = {
                        "id": str(uuid.uuid4()),
                        "start": inicioFrase,
                        "end": finFrase,
                        "text": "Oración larga",
                        "description": oracionLarga[1],
                        "type": "morfosintaxis",
                        "name": "oracionLarga",
                "suggestion": "false"
                    }
                    result.append(resumen)
                orden = orden_incorrecto(frase)
                if orden:
                    resumen = {
                        "id": str(uuid.uuid4()),
                        "start": inicioFrase,
                        "end": finFrase,
                        "text": "Orden sintáctico complejo",
                        "description": f"La oración no sigue el orden sintáctico adecuado, debería seguir la estructura sujeto-verbo-complementos.",
                        "type": "morfosintaxis",
                        "name": "orden",
                "suggestion": "false"
                    }
                    result.append(resumen)
                #coordinada = oracion_coordinada(frase)
                #if coordinada[0]:
                #    resumen = {
                #        "id": str(uuid.uuid4()),
                #        "start": inicioFrase,
                #        "end": finFrase,
                #        "text": "Exceso de coordinaciones",
                #        "description": f"Se debe evitar el abuso de oraciones coordinadas.",
                #        "type": "morfosintaxis",
                #        "name": "coordinada",
                #"suggestion": "false"
                #    }
                #    result.append(resumen)
                #yuxtapuesta = oracion_yuxtapuesta(frase)
                #if yuxtapuesta[0]:
                #    resumen = {
                #        "id": str(uuid.uuid4()),
                #        "start": inicioFrase,
                #        "end": finFrase,
                #        "text": "Exceso de yuxtaposiciones",
                #        "description": f"Se debe evitar el abuso de oraciones yuxtapuestas.",
                #        "type": "morfosintaxis",
                #        "name": "yuxtapuesta",
                #"suggestion": "false"
                #    }
                #    result.append(resumen)

                #tieneInciso = tiene_inciso(frase)
                #if tieneInciso:
                #    resumen = {
                #        "id": str(uuid.uuid4()),
                #        "start": inicioFrase,
                #        "end": finFrase,
                #        "text": "Uso de incisos o aclaraciones",
                #        "description": f"Se debe evitar el abuso de incisos.",
                #        "type": "morfosintaxis",
                #        "name": "inciso",
                #"suggestion": "false"
                 #   }
                    #result.append(resumen)

                #if falta_concordancia(frase):
                #    resumen = {
                #        "id": str(uuid.uuid4()),
                #       "start": inicioFrase,
                #        "end": finFrase,
                #        "text": "Falta de concordancia",
                #        "description": f"No debe haber faltas de concordancia.",
                #        "type": "morfosintaxis",
                #        "name": "concordancia"
                #    }
                    #result.append(resumen)

                #relativoLejos = relativo_lejano(frase)
                #if relativoLejos:
                #    resumen = {
                #    "id": str(uuid.uuid4()),
                #    "start": inicioFrase,
                #    "end": finFrase,
                #    "text": "Oración de relativo compleja",
                #    "description": f"Se debe evitar el uso de relativos complejos.",
                #    "type": "morfosintaxis",
                #    "name": "relativo",
                #"suggestion": "false"
                #    }
                #    result.append(resumen)

                pasiva = voz_pasiva(frase)
                if pasiva:
                    inicioPasiva, finPasiva = pasiva
                    resumen = {
                        "id": str(uuid.uuid4()),
                        "start": inicioFrase + inicioPasiva,
                        "end": inicioFrase + finPasiva,
                        "text": "Uso de voz pasiva",
                        "description": f"Se debe evitar el abuso de oraciones pasivas.",
                        "type": "morfosintaxis",
                        "name": "pasiva",
                "suggestion": "false"
                    }
                    result.append(resumen)

                noConjugados = verbos_no_conjugados(frase)
                for token in noConjugados:
                    inicio = inicioFrase + token.idx
                    fin = inicio + len(token.text)
                    resumen = {
                        "id": str(uuid.uuid4()),
                        "start": inicio,
                        "end": fin,
                        "text": "Uso de formas no personales",
                        "description": f"Se debe evitar el abuso de formas no personales.",
                        "type": "morfosintaxis",
                        "name": "nopersonal",
                        "suggestion": "false"
                    }
                    result.append(resumen)

    return result


async def morfosintaxis_text(request: Request):
    """ Dado un texto devuelve un resumen de dicho texto con los índices morfosintácticos que no cumplen las características deseadas"""
    data = await request.json()
    texto = data.get("text", "")

    parrafos = dividir_parrafos(texto)
    resultados = {} # Aquí voy a almacenar todos los comentarios por parrafo

    inicio = 0
    for i, parrafo in enumerate(parrafos, start=1):
        resultados[i] = morfosintaxis_paragraph(parrafo, inicio)
        inicio = inicio + len(parrafo) + 1
    return resultados


def lexsem_paragraph(texto, inicioParrafo, evaluaciones_llm=None, evaluaciones_palabra_llm=None):
    """ Dado un párrafo devuelve un resumen de dicho párrafo con los índices léxico-semánticos que no cumplen las características deseadas"""
    result = []
    oraciones_llm = evaluaciones_llm.get('oracion', []) if evaluaciones_llm else []
    parrafos_llm = evaluaciones_llm.get('parrafo', []) if evaluaciones_llm else []
    palabras_llm = evaluaciones_palabra_llm or []

    doc  = nlp(texto)
    finParrafo = inicioParrafo + len(texto)
    elementos_complejidad = []
    for token in doc:
        if token.is_alpha and nominalizada(token.text):
            elementos_complejidad.append({
                "tipo": "nominalziacion",
                "start": token.idx,
                "end": token.idx + len(token.text),
            })

    for ora in oraciones_llm:
        if ora["aspecto"] in ("coordinada", "relativa"):
            elementos_complejidad.append({
                "tipo": ora["aspecto"],
                "start": ora['inicio'],
                "end": ora['inicio'] + len(ora['oracion'])
            })
        if ora["aspecto"] == "info_secundaria":
            elementos_complejidad.append({
                "tipo": ora["aspecto"],
                "start": ora['inicio'],
                "end": ora['inicio'] + len(ora['oracion']),
            })
        if ora["aspecto"] == "rodeos":
            resumen = {
                "id": str(uuid.uuid4()),
                "start": inicioParrafo + ora['inicio'],
                "end": inicioParrafo + ora['inicio'] + len(ora['oracion']),
                "text": "Uso de rodeos expresivos",
                "type": "léxico-semántico",
                "name": "rodeos",
                "description": ora["razonamiento"],
                "suggestion": "false"
            }
            result.append(resumen)
    for ora in parrafos_llm:
        if ora["aspecto"] == "perdida_referente":
            resumen = {
                "id": str(uuid.uuid4()),
                "start": inicioParrafo,
                "end": finParrafo,
                "text": "Pérdida del referente",
                "type": "léxico-semántico",
                "name": "referente",
                "description": ora["razonamiento"],
                "suggestion": "false"
            }
            result.append(resumen)
    for palabra_llm in palabras_llm:
        inicioPalabra = inicioParrafo + palabra_llm['inicio']
        finPalabra = inicioParrafo + palabra_llm['fin']
        aspecto = palabra_llm["aspecto"]
        palabra = palabra_llm["palabra"]
        oracion = palabra_llm["oracion"]
        inicioFrase = inicioParrafo + palabra_llm['inicioFrase']
        #if aspecto=="sigla":
        #    resumen = {
        #        "id": str(uuid.uuid4()),
        #        "start": inicioPalabra,
        #        "end": finPalabra,
        #        "text": "Uso de siglas",
        #        "description": "Evita el uso de siglas sin descripción",
        #        "type": "léxico-semántico",
        #        "name": "siglas",
        #        "suggestion": "false",
        #        "oracion": oracion,
        #        "inicioFrase": inicioFrase
        #    }
        #    result.append(resumen)

        if aspecto == "lexico_poco_frecuente":
            resumen = {
                "id": str(uuid.uuid4()),
                "start": inicioPalabra,
                "end": finPalabra,
                "text": "Léxico poco frecuente",
                "description": "Evita el uso de léxico poco frecuente",
                "type": "léxico-semántico",
                "name": "lexFrec",
                "suggestion": "true",
                "palabra": palabra,
                "oracion": oracion,
                "inicioFrase": inicioFrase
            }
            result.append(resumen)

        if aspecto == "palabra_baul":
            resumen = {
                "id": str(uuid.uuid4()),
                "start": inicioPalabra,
                "end": finPalabra,
                "text": "Palabras imprecisas o palabras baúl",
                "description": "Evita el uso de palabras baúl sin significado preciso",
                "type": "léxico-semántico",
                "name": "baul",
                "suggestion": "true",
                "palabra": palabra,
                "oracion": oracion,
                "inicioFrase": inicioFrase
            }
            result.append(resumen)

        if aspecto == "extranjerismo":
            resumen = {
                "id": str(uuid.uuid4()),
                "start": inicioPalabra,
                "end": finPalabra,
                "text": "Presencia de extranjerismos, latinismos o arcaísmos",
                "description": "Evita el uso de extranjerismos",
                "type": "léxico-semántico",
                "name": "extranjerismo",
                "suggestion": "true",
                "palabra": palabra,
                "oracion": oracion,
                "inicioFrase": inicioFrase
            }
            result.append(resumen)

        if aspecto == "ambigua":
            resumen = {
                "id": str(uuid.uuid4()),
                "start": inicioPalabra,
                "end": finPalabra,
                "text": "Ambigüedad",
                "description": "Evita el uso de palabras que admiten varias interpretaciones",
                "type": "léxico-semántico",
                "name": "ambiguo",
                "suggestion": "true",
                "palabra": palabra,
                "oracion": oracion,
                "inicioFrase": inicioFrase
            }
            result.append(resumen)

        if aspecto == "elemento_valorativo":
            resumen = {
                "id": str(uuid.uuid4()),
                "start": inicioPalabra,
                "end": finPalabra,
                "text": "Revisar el uso de elementos valorativos",
                "description": "Evita el uso de elementos subjetivos y valorativos",
                "type": "léxico-semántico",
                "name": "elemValor",
                "suggestion": "false",
                "oracion": oracion,
                "inicioFrase": inicioFrase
            }
            result.append(resumen)

        if aspecto == "tecnicismo":
            resumen = {
                "id": str(uuid.uuid4()),
                "start": inicioPalabra,
                "end": finPalabra,
                "text": "Uso de tecnicismos",
                "description": "Evita el uso de términos especializados",
                "type": "léxico-semántico",
                "name": "tecnicismo",
                "suggestion": "true",
                "palabra": palabra,
                "oracion": oracion,
                "inicioFrase": inicioFrase
            }
            result.append(resumen)

        if aspecto == "coloquialismo":
            resumen = {
                "id": str(uuid.uuid4()),
                "start": inicioPalabra,
                "end": finPalabra,
                "text": "Revisar coloquialismos",
                "description": "Evita el uso de expresiones excesivamente informales",
                "type": "léxico-semántico",
                "name": "coloquialismo",
                "suggestion": "true",
                "palabra": palabra,
                "oracion": oracion,
                "inicioFrase": inicioFrase
            }
            result.append(resumen)

        if aspecto == "vulgarismo":
            resumen = {
                "id": str(uuid.uuid4()),
                "start": inicioPalabra,
                "end": finPalabra,
                "text": "Revisar vulgarismos o giros inapropiados",
                "description": "Evita el uso de expresiones vulgares o inapropiadas",
                "type": "léxico-semántico",
                "name": "vulgarismo",
                "suggestion": "true",
                "palabra": palabra,
                "oracion": oracion,
                "inicioFrase": inicioFrase
            }
            result.append(resumen)
    if len(elementos_complejidad) >= 5:
        for elemento in elementos_complejidad:
            resumen = {
                "id": str(uuid.uuid4()),
                "start": inicioParrafo + elemento["start"],
                "end": inicioParrafo + elemento["end"],
                "text": "Párrafo complejo",
                "description": f"Se deben evitar párrafos demasiado complejos.",
                "type": "léxico-semántico",
                "name": "parrafoComplejo",
                    "suggestion": "false"
            }
            result.append(resumen)

    for sent in doc.sents:
        oracion = sent.text
        for match in re.finditer(r'\w+', oracion, re.UNICODE):
            palabra = match.group()
            inicioPalabra = inicioParrafo + sent.start_char + match.start()
            finPalabra = inicioParrafo + sent.start_char + match.end()

#            es_extranjerismo = extranjerismos(palabra)

#            if es_extranjerismo:
#                resumen = {
#                    "id": str(uuid.uuid4()),
#                    "start": inicioPalabra,
#                    "end": finPalabra,
#                    "text": "Extranjerismo",
#                    "description": f"Se debe evitar el abuso de extranjerismos.",
#                    "type": "léxico-semántico",
#                    "name": "extranjerismo",
#                    "suggestion": "true",
#                    "oracion": oracion,
#                    "palabra": palabra,
#                    "inicioFrase":inicioParrafo + sent.start_char
#                }
#                result.append(resumen)

#            es_baul = detectar_palabras_baul(texto, palabra)
#            if es_baul:
#                resumen = {
#                    "id": str(uuid.uuid4()),
#                    "start": inicioPalabra,
#                    "end": finPalabra,
#                    "text": "Palabras baúl",
#                    "description": f"Se debe evitar el abuso de palabra baúl.",
#                    "type": "léxico-semántico",
#                    "name": "baul",
#                "suggestion": "true",
#                    "oracion": oracion,
#                    "palabra": palabra,
#                    "inicioFrase":inicioParrafo + sent.start_char
#                }
#                result.append(resumen)
            if palabraLarga(palabra):
                resumen = {
                    "id": str(uuid.uuid4()),
                    "start": inicioPalabra,
                    "end": finPalabra,
                    "text": "Revisar uso de palabras largas o derivados",
                    "description": f"Se debe evitar el uso de palabras muy largas.",
                    "type": "léxico-semántico",
                    "name": "largas",
                "suggestion": "true",
                    "oracion": oracion,
                    "palabra": palabra,
                    "inicioFrase":inicioParrafo + sent.start_char
                }
                result.append(resumen)

            if sigla(palabra):
                resumen = {
                    "id": str(uuid.uuid4()),
                    "start": inicioPalabra,
                    "end": finPalabra,
                    "text": "Uso de siglas",
                    "description": "Evita el uso de siglas sin descripción",
                    "type": "léxico-semántico",
                    "name": "siglas",
                    "suggestion": "false",
                    "oracion": oracion,
                    "inicioFrase": inicioParrafo + sent.start_char
                }
                result.append(resumen)
#            if latinism(palabra):
#                resumen = {
#                    "id": str(uuid.uuid4()),
#                    "start": inicioPalabra,
#                    "end": finPalabra,
#                    "text": "Latinismos",
#                    "description": f"Se debe evitar el uso de latinismos.",
#                    "type": "léxico-semántico",
#                    "name": "latinismo",
#                "suggestion": "true",
#                    "oracion": oracion,
#                    "palabra": palabra,
#                    "inicioFrase":inicioParrafo + sent.start_char
#                }
#                result.append(resumen)
#            if tecnisimos(palabra):
#                resumen = {
#                    "id": str(uuid.uuid4()),
#                    "start": inicioPalabra,
#                    "end": finPalabra,
#                    "text": "Uso de tecnicismos",
#                    "description": f"Se debe evitar el uso de tecnicismos.",
#                    "type": "léxico-semántico",
#                    "name": "tecnicismo",
#                "suggestion": "true",
#                    "oracion": oracion,
#                    "palabra": palabra,
#                    "inicioFrase":inicioParrafo + sent.start_char
#                }
#                result.append(resumen)

    return result

async def lexsem_text(request: Request):
    """ Dado un texto devuelve un resumen de dicho texto con los índices léxico-semánticos que no cumplen las características deseadas"""
    data = await request.json()
    texto = data.get("text", "")

    parrafos = dividir_parrafos(texto)
    resultados = {} # Aquí voy a almacenar todos los comentarios por parrafo

    inicio = 0
    for i, parrafo in enumerate(parrafos, start=1):
        resultados[i] = lexsem_paragraph(parrafo, inicio)
        inicio = inicio + len(parrafo) + 1
    return resultados


def pragdisc_paragraph(texto, inicioParrafo, evaluaciones_llm=None):
    """ Dado un párrafo devuelve un resumen de dicho párrafo con los índices pragmático-discursivos que no cumplen las características deseadas"""
    result = []
    finParrafo = inicioParrafo + len(texto)

    oraciones_llm = evaluaciones_llm.get('oracion', []) if evaluaciones_llm else []

    for ora in oraciones_llm:
        if ora["aspecto"] == "info_secundaria":
            resumen = {
                "id": str(uuid.uuid4()),
                "start": inicioParrafo + ora["inicio"],
                "end": inicioParrafo + ora["inicio"] + len(ora["oracion"]),
                "text": "Presencia de información secundaria en la oración",
                "description": ora["razonamiento"],
                "type": "pragmático-discursivo",
                "name": "secun",
                "suggestion": "false"
            }
            result.append(resumen)

        if ora["aspecto"] == "enfasis" or ora["aspecto"] == "redundancia":
            resumen = {
                "id": str(uuid.uuid4()),
                "start": inicioParrafo + ora["inicio"],
                "end": inicioParrafo + ora["inicio"] + len(ora["oracion"]),
                "text": "Redundancias y/o formulaciones enfáticas",
                "description": ora["razonamiento"],
                "type": "pragmático-discursivo",
                "name": "redundancias",
                "suggestion": "false"
            }
            result.append(resumen)

    cone = falta_conectores(texto)
    if cone:
        resumen = {
            "id": str(uuid.uuid4()),
            "start": inicioParrafo,
            "end": inicioParrafo + len(texto),
            "text": "Ausencia de conectores",
            "description": f"Se debe incentivar el uso de conectores.",
            "type": "pragmático-discursivo",
            "name": "conector",
            "suggestion": "false"
        }
        result.append(resumen)

    if conectores_repe(texto):
        resumen = {
            "id": str(uuid.uuid4()),
            "start": inicioParrafo,
            "end": inicioParrafo + len(texto),
            "text": "Repetición de conector",
            "description": f"Se debe incentivar el uso de conectores variados.",
            "type": "pragmático-discursivo",
            "name": "conectorRepe",
            "suggestion": "false"
        }
        result.append(resumen)

    for posicion, frase in localizar_frases(texto):
        inicioFrase = inicioParrafo + posicion

        puntuacion = conectores_punt(frase)
        if puntuacion:
            resumen = {
                "id": str(uuid.uuid4()),
                "start": inicioFrase + puntuacion[1],
                "end": inicioFrase + puntuacion[1]+len(puntuacion[2]),
                "text": "Revisar la puntuación del conector",
                "description": f"Los conectores deben ir con buena puntuación.",
                "type": "pragmático-discursivo",
                "name": "conectoresPunt",
            "suggestion": "false"
            }
            result.append(resumen)

    return result

async def pragdisc_text(request: Request):
    """ Dado un texto devuelve un resumen de dicho texto con los índices pragmático-discursivos que no cumplen las características deseadas"""
    data = await request.json()
    texto = data.get("text", "")

    parrafos = dividir_parrafos(texto)
    resultados = {} # Aquí voy a almacenar todos los comentarios por parrafo

    inicio = 0
    for i, parrafo in enumerate(parrafos, start=1):
        resultados[i] = pragdisc_paragraph(parrafo, inicio)
        inicio = inicio + len(parrafo) + 1
    return resultados

def legibility_paragraph(texto, inicioParrafo, evaluaciones_llm=None):
    " Dado un párrafo devuelve un resumen de dicho párrafo con los índices de legibilidad que no cumplen las características deseadas"
    result = []
    oraciones_llm = evaluaciones_llm.get('oracion', []) if evaluaciones_llm else []
    parrafos_llm = evaluaciones_llm.get('parrafo', []) if evaluaciones_llm else []
    finParrafo = inicioParrafo + len(texto)
    inicioFrase = inicioParrafo
    fernandezHuerta = indice_fernandezHuerta(texto)
    if fernandezHuerta[0]<60 and fernandezHuerta[0]!=0:
        resumen = {
            "id": str(uuid.uuid4()),
            "start": inicioParrafo,
            "end": finParrafo,
            "text": "Incumplimiento de umbrales de legibilidad (índice de Fernández-Huerta)",
            "description": fernandezHuerta[1],
            "type": "legibility",
            "name": "fernandezHuerta",
                "suggestion": "false"
        }
        result.append(resumen)
    szigrisztPazos = indice_szigriszt_pazos(texto)
    if szigrisztPazos[0]<50 and szigrisztPazos[0]!=0:
        resumen = {
            "id": str(uuid.uuid4()),
            "start": inicioParrafo,
            "end": finParrafo,
            "text": "Incumplimiento de umbrales de legibilidad (índice de Szigriszt-Pazos)",
            "description": szigrisztPazos[1],
            "type": "legibility",
            "name": "szigrisztPazos",
                "suggestion": "false"
        }
        result.append(resumen)
    for ora in oraciones_llm:
        if ora['aspecto'] == "idea_principal":
            resumen = {
                "id": str(uuid.uuid4()),
                "start": inicioParrafo,
                "end": finParrafo,
                "text": "Priorizar la idea principal",
                "type": "léxico-semántico",
                "name": "rodeos",
                "description": "La idea principal del párrafo debe ir al principio del mismo.",
                "suggestion": "false"
            }
            result.append(resumen)
        """
    frases = nltk.sent_tokenize(texto, language="spanish")
    for frase in frases:
        finFrase = inicioFrase + len(frase)
        palabrasFrase = media_palabras_frases(frase)
        resumen = {
            "id": str(uuid.uuid4()),
            "start": inicioFrase,
            "end": finFrase,
            "text": "Media palabras-frase",
            "description": f"El párrafo contiene una media de {palabrasFrase} palabras por frase",
            "type": "legibility",
            "name": "palabrasFrase"
        }
        result.append(resumen)
        silabasPalabra = media_silabas_palabras(frase)
        resumen = {
            "id": str(uuid.uuid4()),
            "start": inicioFrase,
            "end": finFrase,
            "text": "Media sílabas-palabra",
            "description": f"El párrafo contiene una media de {silabasPalabra} sílabas por palabra",
            "type": "legibility",
            "name": "silabasPalabra"
        }
        result.append(resumen)
        """

    return result


def legibility_text(texto):
    " Dado un texto devuelve un resumen de dicho texto con los índices de legibilidad que no cumplen las características deseadas"
    #data = await request.json()
    #texto = data.get("text", "")

    parrafos = dividir_parrafos(texto)
    resultados = {} # Aquí voy a almacenar todos los comentarios por parrafo
    inicioParrafo = 0
    finParrafo = inicioParrafo + len(texto)
    inicio = 0
    resultados['global'] = []
    fernandezHuerta = indice_fernandezHuerta(texto)
    if (fernandezHuerta[0] < 60 and fernandezHuerta[0]!=0):
        resumen = {
            "id": str(uuid.uuid4()),
            "start": inicioParrafo,
            "end": finParrafo,
            "text": "Incumplimiento de umbrales de legibilidad (índice de Fernández-Huerta)",
            "description": fernandezHuerta[1],
            "type": "legibility",
            "name": "fernandezHuerta",
                "suggestion": "false"
        }
        resultados['global'].append(resumen)

    szigrisztPazos = indice_szigriszt_pazos(texto)
    if (szigrisztPazos[0] < 50 and szigrisztPazos[0]!=0):
        resumen = {
            "id": str(uuid.uuid4()),
            "start": inicioParrafo,
            "end": finParrafo,
            "text": "Incumplimiento de umbrales de legibilidad (índice de Szigriszt-Pazos)",
            "description": szigrisztPazos[1],
            "type": "legibility",
            "name": "szigrisztPazos",
                "suggestion": "false"
        }
        resultados['global'].append(resumen)
    long = longitud(texto)
    if long > 2000:
        resumen = {
            "id": str(uuid.uuid4()),
            "start": 0,
            "end": len(texto),
            "text": "Texto largo",
            "type": "legibility",
            "name": "textoLargo",
            "description": "El texto es demasiado largo",
            "suggestion": "false"
        }
        resultados['global'].append(resumen)

    # for i, parrafo in enumerate(parrafos, start=1):
    #     resultados[i] = legibility_paragraph(parrafo, inicio)
    #     inicio = inicio + len(parrafo) + 1
    return resultados

@app.post("/resumen")
async def summary(request: Request):
    data = campo_texto(await leer_json(request), "text")
    caracteres = len(data)
    silabas = textstat.syllable_count(data, lang="es")
    palabras = textstat.lexicon_count(data, removepunct=True)
    frases = textstat.sentence_count(data)

    def media(total, cantidad):
        # Un texto vacío o con solo signos o emojis no tiene palabras
        return str(round(total / cantidad, 2) if cantidad else 0)

    texto = "Número de caracteres: " + str(caracteres)
    texto = texto + '\n' + 'Número de sílabas: ' + str(silabas)
    texto = texto + '\n' + 'Número de palabras: ' + str(palabras)
    texto = texto + '\n' + 'Número de frases: ' + str(frases)
    texto = texto + '\n' + 'Media de caracteres por palabra: ' + media(caracteres, palabras)
    texto = texto + '\n' + 'Media de sílabas por palabra: ' + media(silabas, palabras)
    texto = texto + '\n' + 'Media de palabras por frase: ' + media(palabras, frases)
    texto = texto + '\n' + "Índice de Fernández-Huerta: " + str(round(textstat.fernandez_huerta(data), 2))

    return JSONResponse(content=texto)


def stadistics_paragraph(texto, inicioParrafo):
    # Dado un párrafo devuelve un resumen de dicho párrafo con los índices estadísticos
    result = []
    finParrafo = inicioParrafo + len(texto)

    caracteres = len(texto)
    silabas = textstat.syllable_count(texto, lang="es")
    palabras = textstat.lexicon_count(texto, removepunct=True)
    frases = textstat.sentence_count(texto)
    resumen = {
        "id": str(uuid.uuid4()),
        "start": inicioParrafo,
        "end": finParrafo,
        "text": "Estadísticas del párrafo",
        "description": f"El párrafo tiene:<br>- {caracteres} caracteres<br>- {silabas} sílabas<br>- {palabras} palabras<br>- {frases} oraciones",
        "type": "estadistica",
        "name": "estadística",
                "suggestion": "false"
    }
    result.append(resumen)
    return result


def stadistics_text(texto):
    " Dado un texto devuelve un resumen de dicho texto con los índices estadísticos"
    result = []
    inicioParrafo = 0
    finParrafo = inicioParrafo + len(texto)

    caracteres = len(texto)
    silabas = textstat.syllable_count(texto, lang="es")
    palabras = textstat.lexicon_count(texto, removepunct=True)
    frases = textstat.sentence_count(texto)
    fernandez= str(round(fernandez_huerta(texto), 2)).replace(".", ",")
    pazos = str(round(szigriszt_pazos(texto), 2)).replace(".", ",")
    resumen = {
        "id": str(uuid.uuid4()),
        "start": inicioParrafo,
        "end": finParrafo,
        "text": "Estadísticas del texto",
        "description": f"El texto tiene:<br>- {caracteres} caracteres<br>- {silabas} sílabas<br>- {palabras} palabras<br>- {frases} frases<br><br>Test de legibilidad:<br>- Índice de Fernández-Huerta: {fernandez} (en textos dirigidos al público general se recomienda una puntuación de entre 60 y 70).<br>- Índice de Szigriszt-Pazos: {pazos} (en textos dirigidos al público general se recomienda una puntuación de entre 51 y 65).",
        "type": "estadistica",
        "name": "estadística",
                "suggestion": "false"
    }
    result.append(resumen)
    return {"global": result}

def llm_text(jev,texto, fin):
    """ Dado un texto devuelve un resumen de dicho texto con los índices pragmático-discursivos que no cumplen las características deseadas evaluadas por un LLM"""
    result = []
    inicioParrafo = 0
    finParrafo = inicioParrafo + len(texto)
    analisis = evaluate_text(jev, texto, fin)
    if analisis[0]['noul']>0.5:
        resumen = {
            "id": str(uuid.uuid4()),
            "start": inicioParrafo,
            "end": finParrafo,
            "text": "Falta de coherencia interna",
            "description": analisis[0],
            "type": "pragmático-discursivo",
            "name": "coherenciaInt",
                "suggestion": "false"
        }
        result.append(resumen)
    if analisis[1]['noul']>0.5:
        resumen = {
            "id": str(uuid.uuid4()),
            "start": inicioParrafo,
            "end": finParrafo,
            "text": "Falta de progresión temática",
            "description": analisis[1],
            "type": "pragmático-discursivo",
            "name": "progresion",
                "suggestion": "false"
        }
        result.append(resumen)
    if analisis[2]['noul']>0.5:
        resumen = {
            "id": str(uuid.uuid4()),
            "start": inicioParrafo,
            "end": finParrafo,
            "text": "Falta de conexión entre ideas",
            "description": analisis[2],
            "type": "pragmático-discursivo",
            "name": "claridad",
                "suggestion": "false"
        }
        result.append(resumen)
    if analisis[3]['noul']>0.5:
        resumen = {
            "id": str(uuid.uuid4()),
            "start": inicioParrafo,
            "end": finParrafo,
            "text": "Falta de coherencia externa",
            "description": analisis[3],
            "type": "pragmático-discursivo",
            "name": "coherenciaExt",
                "suggestion": "false"
        }
        result.append(resumen)
    if analisis[4]['noul']>0.5:
        resumen = {
            "id": str(uuid.uuid4()),
            "start": inicioParrafo,
            "end": finParrafo,
            "text": "Posible digresión",
            "description": analisis[4],
            "type": "pragmático-discursivo",
            "name": "digresion",
                "suggestion": "false"
        }
        result.append(resumen)
    if analisis[5]['noul']>0.5:
        resumen = {
            "id": str(uuid.uuid4()),
            "start": inicioParrafo,
            "end": finParrafo,
            "text": "Falta de adecuación a la finalidad comunicativa",
            "description": analisis[5],
            "type": "pragmático-discursivo",
            "name": "finalidad",
                "suggestion": "false"
        }
        result.append(resumen)
    if analisis[6]['noul']>0.5:
        resumen = {
            "id": str(uuid.uuid4()),
            "start": inicioParrafo,
            "end": finParrafo,
            "text": "Falta de adecuación al destinatario",
            "description": analisis[6],
            "type": "pragmático-discursivo",
            "name": "destinatario",
            "suggestion": "false"
        }
        result.append(resumen)
    if analisis[7]['noul']>0.5:
        resumen = {
            "id": str(uuid.uuid4()),
            "start": inicioParrafo,
            "end": finParrafo,
            "text": "Incluir apartados",
            "description": analisis[7],
            "type": "pragmático-discursivo",
            "name": "apartados",
            "suggestion": "false"
        }
        result.append(resumen)

    return {"global":result}

class CacheLRU:
    """Diccionario con un tamaño máximo que, al llenarse, descarta lo usado hace más tiempo.
    Seguro entre hilos. Si varios hilos piden a la vez la misma clave, solo la calcula el primero."""

    def __init__(self, maximo):
        self.maximo = maximo
        self._datos = OrderedDict()  # del menos al más reciente
        self._en_curso = {}  # clave -> Future del cálculo que ya está haciendo otro hilo
        self._lock = threading.Lock()

    def __contains__(self, clave):
        """True si pedir la clave no supone un cálculo nuevo: está guardada o se está calculando."""
        with self._lock:
            return clave in self._datos or clave in self._en_curso

    def obtener(self, clave, calcular):
        """Devuelve el valor guardado o, si no está, el de calcular(). Si el cálculo falla no se guarda nada
        y el error les llega también a los que esperaban; la siguiente petición lo vuelve a intentar.
        Quien calcula ya tiene su hilo y no depende de los que esperan, así que no pueden bloquearse."""
        with self._lock:
            if clave in self._datos:
                self._datos.move_to_end(clave)
                return self._datos[clave]
            futuro = self._en_curso.get(clave)
            calcula_otro = futuro is not None
            if not calcula_otro:
                futuro = self._en_curso[clave] = Future()
        if calcula_otro:
            return futuro.result()

        try:
            valor = calcular()
        except BaseException as e:
            with self._lock:
                del self._en_curso[clave]
            futuro.set_exception(e)
            raise
        with self._lock:
            self._datos[clave] = valor
            if len(self._datos) > self.maximo:
                self._datos.popitem(last=False)
            del self._en_curso[clave]
        futuro.set_result(valor)
        return valor


_cache_globales = CacheLRU(256)    # (texto, fin) -> análisis global
_cache_parrafos = CacheLRU(2048)   # texto del párrafo -> análisis con posiciones relativas al párrafo
_cache_palabras = CacheLRU(50000)  # palabra en minúsculas -> None si es correcta, o sus candidatos


def parrafo_en_cache(texto):
    return texto in _cache_parrafos


def analizar_parrafo_cacheado(jev, texto, inicioParrafo):
    """Como analizar_parrafo, pero reutiliza el análisis si ese párrafo ya se analizó: al reanalizar un
    texto tras una corrección, solo cambia algún párrafo y el resto no necesita volver a pasar por la GPU.
    El resultado no depende de dónde esté el párrafo en el texto, así que se guarda calculado en la
    posición 0, ya en UTF-16, y se desplaza a inicioParrafo (que el navegador envía en UTF-16) al servirlo."""
    def calcular():
        resultado = analizar_parrafo(jev, texto, 0)
        posiciones_a_utf16(resultado["comentarios"], texto)
        return resultado

    copia = copy.deepcopy(_cache_parrafos.obtener(texto, calcular))
    for comentario in copia["comentarios"]:
        comentario["id"] = str(uuid.uuid4())
        for campo in ("start", "end", "inicioFrase"):
            if isinstance(comentario.get(campo), int):
                comentario[campo] += inicioParrafo
    return copia


def _con_ids_nuevos(resultado):
    """Copia del resultado con un id nuevo en cada comentario, para que dos análisis no compartan ids."""
    copia = copy.deepcopy(resultado)
    for bloque in copia:
        for comentarios in bloque.values():
            for comentario in comentarios:
                comentario["id"] = str(uuid.uuid4())
    return copia


def _clave_globales(texto, fin):
    return (texto, tuple(fin) if isinstance(fin, list) else fin)


def globales_en_cache(texto, fin):
    return _clave_globales(texto, fin) in _cache_globales


def globales(texto, fin):
    """Análisis global del texto. Se cachea porque el navegador lo pide cada vez que se analiza un párrafo,
    aunque el texto no haya cambiado, y es la parte más cara (el texto completo pasa por el modelo)."""
    return _con_ids_nuevos(
        _cache_globales.obtener(_clave_globales(texto, fin), lambda: _calcular_globales(texto, fin)))


def _calcular_globales(texto, fin):
    result = []
    estadisticas = stadistics_text(texto)
    result.append(estadisticas)
    legibilidad = legibility_text(texto)
    result.append(legibilidad)
    pragmaticos = llm_text(jev,texto, fin)
    result.append(pragmaticos)
    for bloque in result:
        for comentarios in bloque.values():
            posiciones_a_utf16(comentarios, texto)
    return result


@app.exception_handler(ErrorOllama)
async def responder_error_ollama(request: Request, exc: ErrorOllama):
    print(f"Error de Ollama en {request.url.path}: {str(exc)[:300]}")
    return JSONResponse(
        {"error": "El modelo de lenguaje no está disponible o tarda demasiado. Prueba de nuevo en unos minutos."},
        status_code=503)


@app.post("/generar_sugerencia")
async def generar_sugerencia(request: Request):
    data = await leer_json(request)
    oracion = campo_texto(data, "oracion")
    if not oracion.strip():
        raise PeticionInvalida("El campo «oracion» está vacío.")
    # La palabra no siempre llega: hay criterios que se refieren a la oración completa
    palabra = campo_texto(data, "palabra") if data.get("palabra") is not None else None
    criterio = campo_texto(data, "criterio")

    result = await en_hilo_modelos(obtenerSugerencia, oracion, palabra, criterio)
    if sin_cambios(result):
        return JSONResponse({
            "sugerencia": None,
            "mensaje": "El modelo no ha encontrado una alternativa mejor para esta oración."
        })
    return JSONResponse({"sugerencia": result})

@app.post("/generar_tabla")
async def generar_tabla(request: Request):
    texto = campo_texto(await leer_json(request), "texto")

    resultado = await en_hilo_modelos(generar_tabla_html, texto)

    return JSONResponse(content=resultado)

if __name__ == '__main__':
    uvicorn.run(app, host="0.0.0.0", port=8000)
