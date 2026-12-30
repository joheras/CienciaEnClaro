import os
import re
import threading
from urllib.parse import urlsplit

import httpx
import ollama
from ollama import ChatResponse
import json

MODELO_OLLAMA = os.getenv("OLLAMA_MODEL") or "gemma4:e4b"

# El navegador cancela la sugerencia a los 30 s: hay que fallar antes para que llegue el mensaje de error
TIMEOUT_SUGERENCIA_SEG = 25


def url_ollama(por_defecto):
    """Dirección de Ollama según OLLAMA_HOST, que admite "host", "host:puerto" o una URL completa, o
    por_defecto si la variable no está definida."""
    host = (os.getenv("OLLAMA_HOST") or "").strip().rstrip("/")
    if not host:
        return por_defecto
    if "://" in host:
        return host
    host = "http://" + host
    return host if urlsplit(host).port else host + ":11434"


class ErrorOllama(Exception):
    """Ollama no responde, tarda demasiado o devuelve un error."""


cliente_ollama = ollama.Client(host=url_ollama(None), timeout=httpx.Timeout(TIMEOUT_SUGERENCIA_SEG, connect=5))


_cargando_modelo = threading.Lock()


def cargar_modelo_en_segundo_plano():
    """Pide a Ollama que cargue el modelo, sin límite corto. Si el modelo no estaba en memoria, cargarlo puede
    tardar más que TIMEOUT_SUGERENCIA_SEG, y al cortar la petición Ollama cancela también la carga: sin esto,
    todos los intentos fallarían. Así, el siguiente lo encuentra cargado."""
    if not _cargando_modelo.acquire(blocking=False):
        return  # ya se está cargando

    def cargar():
        try:
            ollama.Client(host=url_ollama(None), timeout=300).chat(model=MODELO_OLLAMA, messages=[])
        except Exception as e:
            print(f"No se ha podido cargar el modelo de Ollama: {type(e).__name__}: {str(e)[:200]}")
        finally:
            _cargando_modelo.release()

    threading.Thread(target=cargar, daemon=True).start()


def preguntar_ollama(instruccion):
    try:
        response: ChatResponse = cliente_ollama.chat(
            model = MODELO_OLLAMA,
            messages = [
                {
                    "role": "user",
                    "content": instruccion
                }
            ],
            think = False
        )
    except httpx.ReadTimeout as e:
        cargar_modelo_en_segundo_plano()
        raise ErrorOllama("ReadTimeout") from e
    except (ollama.ResponseError, ConnectionError, httpx.HTTPError, ValueError) as e:  # ValueError: respuesta ilegible
        raise ErrorOllama(f"{type(e).__name__}: {e}") from e
    return (response.message.content or "").strip()


def sin_cambios(sugerencia):
    """True si el modelo no propone nada: respuesta vacía o SIN_CAMBIOS, aunque venga con comillas o punto."""
    return not sugerencia or re.fullmatch(r"\W*SIN[_ ]CAMBIOS\W*", sugerencia, re.IGNORECASE) is not None


def obtenerSugerenciaParrafo(comment):
    texto = comment.get("texto", "")
    instruccion = (f"""
    Reescribe en castellano el siguiente párrafo manteniendo toda la información. Cambia lo mínimo posible.
    REGLAS:
    - Frases de menos de 20 palabras.
    - Orden sujeto-verbo-complementos.
    - Evita la voz pasiva.
    - Evita incisos.
    - Usa verbos conjugados.
    - Evita varias negaciones en la misma frase.
    PÁRRAFO ORIGINAL:
    {texto}
    DEVUELVE SOLO EL NUEVO PÁRRAFO, SIN COMILLAS, SIN EXPLICACIONES, SIN SALTOS DE LÍNEA INICIALES NI FINALES.
    """)

    return preguntar_ollama(instruccion)

def obtenerSugerencia(oracion, palabra, criterio):
    instrucciones_criterios = {
        "lexFrec": """
    Sustituye la palabra por otra más frecuente y habitual en español,
    manteniendo el mismo significado y adecuándola al contexto.
    """,

        "baul": """
    Sustituye la palabra por un término más específico y preciso,
    manteniendo el significado que tiene en el contexto.
    """,

        "extranjerismo": """
    Sustituye el extranjerismo por una palabra o expresión equivalente
    en español, siempre que exista una alternativa natural.
    """,

        "ambiguo": """
    Sustituye la palabra por una expresión que resulte más clara y
    elimine la posible ambigüedad en este contexto.
    """,

        "tecnicismo": """
    Sustituye la palabra por un término o expresión más comprensible
    para un lector general, manteniendo el significado.
    """,

        "coloquialismo": """
    Sustituye la palabra por una expresión neutra y adecuada para
    un texto dirigido a un público general.
    """,

        "vulgarismo": """
    Sustituye la palabra por su forma normativa o por una expresión
    correcta equivalente.
    """,

        "largas": """
    Sustituye la palabra por una alternativa más sencilla y habitual,
    preferiblemente más corta, siempre que mantenga el mismo significado
    en el contexto.
    """
    }
    instruccion_criterio = instrucciones_criterios.get(
        criterio,
        "Sustituye la palabra por una alternativa más clara y adecuada para un lector general."
    )

    if palabra:

        instruccion = f"""
        Recibirás una oración y una palabra marcada como "{criterio}".
    
        Tu tarea consiste únicamente en sustituir esa palabra por una
        alternativa adecuada según el problema detectado.
    
        Problema detectado:
        {instruccion_criterio}
    
        Reglas:
        - No cambies ninguna otra palabra de la oración.
        - Mantén el significado original.
        - Mantén el mismo tiempo y modo verbal, si la palabra marcada es un verbo.
        - Conserva el mismo orden de la oración.
        - Mantén el género y el número cuando corresponda.
        - La alternativa debe ser natural en el contexto de la oración.
        - No añadas información nueva.
        - No elimines información relevante.
        - Si no existe una alternativa adecuada, responde exactamente "SIN_CAMBIOS".
        
        La palabra o expresión generada DEBE cumplir TODAS las siguientes
        condiciones:
        - Debe ser léxico frecuente y habitual en español.
        - No debe ser una palabra baúl o de significado excesivamente general.
        - No debe ser un extranjerismo.
        - No debe ser un tecnicismo.
        - No debe ser un cultismo.
        - No debe ser un coloquialismo.
        - No debe ser un vulgarismo.
        - No debe ser un localismo o regionalismo.
        - No debe tener más de 10 letras.
        - No debe tener más de 5 sílabas.
    
        Oración:
        {oracion}
    
        Palabra marcada:
        {palabra}
    
        Criterio:
        {criterio}
    
        Devuelve únicamente la oración completa con la palabra sustituida.
        No añadas explicaciones, comillas ni comentarios.
        """
    else:
        instruccion = f"""
        Recibirás una oración en la que se ha detectado el criterio
        "{criterio}".

        Tu tarea consiste en revisar TODAS las palabras de la oración y
        sustituir ÚNICAMENTE aquellas que presenten el problema indicado
        por ese criterio.

        Problema detectado:
        {instruccion_criterio}

        REGLA PRINCIPAL:
        - Cambia TODAS y SOLO las palabras que cumplan el criterio "{criterio}".
        - No cambies ninguna palabra que no cumpla ese criterio.
        - Puede haber una o varias palabras que deban modificarse.
        - No debes modificar palabras por otros motivos diferentes al criterio
          indicado.

        Reglas:
        - Mantén el significado original.
        - No añadas información nueva.
        - No elimines información relevante.
        - Conserva el orden de la oración.
        - Mantén el tiempo y modo verbal cuando corresponda.
        - Mantén el género y el número cuando corresponda.
        - Las sustituciones deben ser naturales en el contexto.
        - Si una palabra cumple el criterio pero no existe una alternativa
          adecuada, mantenla sin cambios.
        - Si ninguna palabra necesita ser modificada, responde exactamente
          "SIN_CAMBIOS".

        Toda palabra o expresión que utilices como sustitución DEBE cumplir
        también estas condiciones:
        - Debe ser léxico frecuente y habitual en español.
        - No debe ser una palabra baúl o de significado excesivamente general.
        - No debe ser un extranjerismo.
        - No debe ser un tecnicismo.
        - No debe ser un cultismo.
        - No debe ser un coloquialismo.
        - No debe ser un vulgarismo.
        - No debe ser un localismo o regionalismo.
        - No debe tener más de 10 letras.
        - No debe tener más de 5 sílabas.

        Oración:
        {oracion}

        Criterio que debes corregir:
        {criterio}

        Devuelve únicamente la oración completa con las sustituciones realizadas.
        No añadas explicaciones, comillas ni comentarios.
        """

    return preguntar_ollama(instruccion)