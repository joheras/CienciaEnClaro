#!/usr/bin/env python
# coding: utf-8

# In[1]:

import json
from json_repair import repair_json
import dspy
import re
import time
from html import escape
from html.parser import HTMLParser
from itertools import groupby

from dspy.utils.exceptions import AdapterParseError

from modules.models import ErrorOllama, MODELO_OLLAMA, url_ollama

#lm = dspy.LM('ollama_chat/gemma4:12b', api_base='http://localhost:11434', think=False) #Grande
#lm = dspy.LM('ollama_chat/gemma4:12b', api_base='http://ollama:11434',think=False) #Grande

#lm = dspy.LM("ollama_chat/gemma4:e4b", api_base='http://localhost:11434', think=False)
# El proxy corta a los 120 s: la tabla tiene que fallar antes, y sin reintentos que sumen más tiempo
PLAZO_TABLA_SEG = 100
lm = dspy.LM(f"ollama_chat/{MODELO_OLLAMA}", api_base=url_ollama("http://ollama:11434"), think=False,
             timeout=PLAZO_TABLA_SEG, num_retries=0)

dspy.configure(lm=lm)


def get_aspectos(fin):
    if isinstance(fin, list):
        fin = ", ".join(fin)

    return {
        "coherencia_interna": """
Detecta falta de coherencia interna si hay contradicciones o incompatibilidades lógicas, reiteraciones innecesarias o saltos informativos sin relación clara con el contenido previo que dificultan la comprensión global.
""",

        "progresion_tematica": """
Detecta falta de progresión temática si las ideas no avanzan de forma ordenada: hay cambios bruscos de tema, información sin conexión con lo anterior o ausencia de relaciones lógicas. Cada idea debería ampliar, complementar o desarrollar la información previa.
""",

        "claridad_ideas": """
Detecta falta de claridad entre ideas si sus relaciones no son evidentes para el lector. Puede deberse a ausencia o uso inadecuado de conectores o marcadores, o a relaciones no explícitas de causa-efecto, secuencia temporal, contraste, ejemplificación o adición.
""",

        "coherencia_externa": """
Detecta falta de coherencia externa si la organización global no se ajusta a la estructura esperada de un texto divulgativo: introducción, desarrollo y conclusión no se distinguen claramente, falta alguna de estas partes o su organización dificulta comprender el propósito general.
""",

        "posible_disgresion": """
Detecta posible digresión si se incorpora información, comentarios o desarrollos que se alejan del tema principal sin contribuir claramente a su explicación o desarrollo. Incluye ideas secundarias, ejemplos o detalles que interrumpen el hilo y desvían la atención. Márcala cuando una parte significativa del contenido no guarde relación directa con el tema central o propósito comunicativo.
""",

        "finalidad_comunicativa": f"""
Detecta falta de adecuación a la finalidad comunicativa cuando el contenido, la organización o el tono no contribuyen al propósito principal de {fin}, o cuando el texto se desvía de él, incorpora recursos que no lo favorecen o desarrolla el tema de forma incompatible con dicho propósito.
""",

        "destinatario": """
Detecta falta de adecuación al destinatario si el nivel de lenguaje, los conocimientos previos, la cantidad de información o la forma de explicar los contenidos no se ajustan a un adulto que ha finalizado la ESO.
""",

        "apartados": """
Marca true si el texto contiene varias partes o bloques temáticos claramente diferenciados y sería recomendable dividirlos mediante títulos o encabezados para facilitar la comprensión de la estructura, localizar información o seguir la explicación. En caso contrario, marca false.
"""
    }

def get_aspectos_parrafo():
    return {
        "perdida_referente": """
Detecta pérdida de referente cuando no se puede identificar claramente a qué persona, objeto, concepto o entidad se refiere una expresión posterior del párrafo. Puede ocurrir si un pronombre, demostrativo o expresión nominal no tiene un antecedente claro, si hay varios antecedentes posibles o si la referencia no puede relacionarse fácilmente con la información previa.
""",

        "uso_abundante_negativas": """
Detecta uso abundante de formulaciones negativas solo si se cumplen ambas condiciones:
1. Al menos dos oraciones del párrafo contienen una acumulación de elementos o expresiones de modalidad negativa. 
2. La repetición de estas formulaciones tiene una presencia relevante en el párrafo.

No lo detectes por varias negaciones aisladas ni por una negación normal en una sola oración.
""",

        "idea_principal": """
Detecta presentación tardía de la idea principal cuando el mensaje central del párrafo aparece después de una parte significativa de información secundaria, contextual o explicativa, de modo que el lector debe avanzar bastante para identificarlo.

Marca false si la idea principal aparece al comienzo y las oraciones posteriores la desarrollan, explican, justifican o amplían.
"""
    }

def get_aspectos_oracion():
    return {
        "inciso": """
        Detecta un inciso cuando una construcción interrumpe la estructura principal de la oración para añadir información adicional, aclaratoria o secundaria. Puede aparecer entre comas, paréntesis, rayas u otros signos equivalentes.

        No consideres incisos las comas que separan elementos de una enumeración ni las que forman parte de la estructura sintáctica normal.
        """,

        "modificador": """
        Detecta un modificador o complemento entre el sujeto y su verbo principal cuando una información adicional interrumpe su relación directa.

        Solo debe detectarse si está realmente entre el sujeto y el verbo principal. No consideres modificaciones que formen parte del propio sujeto ni complementos posteriores al verbo.
        """,

        "coordinada": """
        Detecta si la oración contiene tres o más proposiciones coordinadas.

        Una proposición coordinada está al mismo nivel sintáctico que otra y se une a ella mediante un nexo coordinante explícito, como "y", "e", "ni", "o", "u", "pero", "sino", etc.

        Solo cuenta la coordinación cuando el nexo une proposiciones u oraciones, no palabras o grupos de palabras.
        """,

        "yuxtaposicion": """
        Detecta si la oración contiene tres o más proposiciones yuxtapuestas.

        Una proposición yuxtapuesta está al mismo nivel sintáctico que otra y se relaciona con ella sin nexo coordinante explícito, únicamente mediante un signo de puntuación, como coma, punto y coma o dos puntos.

        Solo cuenta la yuxtaposición cuando el signo separa dos proposiciones u oraciones del mismo nivel sintáctico.
        """,

        "relativa": """
        Detecta si existe una oración de relativo compleja por su estructura o por la distancia entre la relativa y su antecedente.

        Es compleja si cumple al menos una de estas condiciones:
        1. Relativos encapsulados: una oración de relativo aparece dentro de otra oración de relativo.
        2. Relativo alejado de su antecedente: existe una cantidad considerable de material entre ambos, especialmente otras proposiciones, incisos u otros elementos que dificulten identificar el referente.
        """,

        "concordancia": """
        Detecta errores gramaticales reales de concordancia dentro de la oración.

        No marques construcciones gramaticalmente correctas aunque sean menos habituales o complejas.
        """,

        "gerundio": """
        Detecta un uso erróneo del gerundio cuando expresa una acción posterior a la principal. Normativamente, el gerundio debe expresar normalmente una acción simultánea o anterior, no posterior.

        Presta especial atención a estructuras donde primero ocurre la acción del verbo principal y después la expresada por el gerundio.
        """,

        "redundancia": """
        Detecta redundancia cuando se repite innecesariamente una misma información, idea o significado mediante palabras o expresiones que no aportan contenido nuevo.

        Solo debe detectarse cuando la repetición sea innecesaria.
        """,

        "enfasis": """
        Detecta una formulación enfática cuando contiene expresiones intensificadoras, reiterativas o enfáticas innecesarias que pueden hacer el mensaje más complejo o menos directo.

        Solo debe detectarse cuando el énfasis sea innecesario para transmitir el significado.
        """,

        "rodeos": """
        Detecta un rodeo expresivo cuando una idea puede expresarse de forma más directa, sencilla y concisa mediante un verbo simple, pero se usa una construcción más larga o perifrástica que añade complejidad innecesaria.

        Debe poder sustituirse la expresión nominal o construcción equivalente por un verbo simple sin cambiar significativamente el significado.
        """,

        "negativas": """
        Detecta si la oración contiene dos o más elementos de negación combinados en la misma estructura.

        Cuenta como elementos negativos:
        1. Partículas, pronombres o determinantes negativos explícitos ("no", "jamás", "ningún", etc.).
        2. Palabras o expresiones con significado negativo ("infrecuente", "desleal", "imposible", etc.).
        """,

        "info_secundaria": """
        Detecta información secundaria cuando la oración contiene contenido adicional no necesario para comprender la idea principal, introducido como información complementaria, aclaratoria o accesoria.

        Debe detectarse cuando una idea principal claramente identificable se combina con uno o varios datos secundarios que pueden dificultar innecesariamente la comprensión.
        """
    }

def get_aspectos_palabra():
    return {
        "sigla": """
        Detecta una sigla cuando la palabra o secuencia está formada por las iniciales de varias palabras y funciona como denominación abreviada (p. ej., OMS, ONU, UE, ADN).

        Solo debe detectarse si es realmente una sigla y su significado no está explicado ni puede conocerse por el contexto. Si aparece acompañada de su denominación completa o de una explicación suficiente, no la marques.

        No marques como siglas las palabras comunes escritas completamente en mayúsculas.
        """,

        "lexico_poco_frecuente": """
        Detecta léxico poco frecuente cuando la palabra es poco habitual en el uso general del español y puede resultar desconocida para una parte importante de los lectores.

        Valora su frecuencia de uso general, no solo que sea larga, culta o especializada. No marques automáticamente los tecnicismos, que tienen una categoría específica.
        """,

        "palabra_baul": """
        Detecta una palabra baúl cuando su significado es excesivamente general o impreciso y sustituye a una expresión más concreta que transmitiría la información con mayor precisión.

        Debe resultar demasiado inespecífica en el contexto concreto.
        """,

        "extranjerismo": """
        Detecta un extranjerismo cuando la palabra procede de otra lengua y se utiliza en español manteniendo una forma o uso propio de la lengua de origen.

        Solo debe detectarse cuando sea realmente un extranjerismo en el contexto analizado.
        """,

        "ambigua": """
        Detecta ambigüedad léxica cuando la palabra admite interpretaciones relevantes distintas en el contexto y su significado no puede determinarse con suficiente claridad.

        No marques una palabra solo porque tenga varios significados en el diccionario: la ambigüedad debe afectar al texto concreto.
        """,

        "elemento_valorativo": """
        Detecta un elemento valorativo cuando la palabra expresa una valoración, juicio, opinión o apreciación subjetiva sobre una persona, objeto, situación o hecho.
        """,

        "tecnicismo": """
        Detecta un tecnicismo cuando la palabra pertenece específicamente al vocabulario especializado de un ámbito científico, técnico, profesional o académico y puede resultar poco familiar para lectores no especializados.

        Solo debe detectarse cuando tenga un uso especializado en el contexto.
        """,

        "coloquialismo": """
        Detecta un coloquialismo cuando la palabra o expresión pertenece principalmente al registro coloquial o informal y puede resultar inadecuada en un texto divulgativo dirigido a un público general.

        No marques palabras de uso general solo porque también puedan aparecer en conversaciones informales.
        """,

        "vulgarismo": """
        Detecta un vulgarismo cuando la palabra presenta una forma o uso incorrecto o no normativo en el español estándar.

        Solo debe detectarse ante un uso realmente no normativo. No marques variantes regionales ni formas coloquiales que sean correctas.
        """
    }


# aspectos_seleccionados = [
#     "coherencia_interna",
#     "progresion_tematica",
#     "claridad_ideas",
#     "coherencia_externa",
#     "posible_disgresion",
#     "finalidad_comunicativa"
# ]


class EvaluarTexto(dspy.Signature):
    texto = dspy.InputField()

    aspectos = dspy.InputField(
        desc="Lista de aspectos a evaluar con nombre y descripción"
    )

    resultado_json = dspy.OutputField(
        desc="""
        JSON con formato:
        [
          {
            "aspecto": "...",
            "se_detecta": true,
            "razonamiento": "..."
          }
        ]
        """
    )


evaluador = dspy.Predict(EvaluarTexto)


class EvaluarParrafo(dspy.Signature):
    parrafo = dspy.InputField(
        desc="Párrafo completo que debe analizarse."
    )
    oraciones = dspy.InputField(
        desc="Oraciones numeradas del párrafo."
    )
    aspectos_oracion = dspy.InputField(
        desc="Aspectos que deben detectarse en cada oración."
    )
    aspectos_parrafo = dspy.InputField(
        desc = "Aspectos que deben detectarse en el párrafo completo."
    )

    resultado_json = dspy.OutputField(
        desc = """ 
        Devuelve exclusivamente un objeto JSON.
        
        El objeto JSON debe tener exactamente esta estructura: 
        {
        "oracion": [
        { 
            "oracion": 1,
            "aspectos": [
                {
                    "aspecto": "nombre_del_aspecto",
                    "se_detecta": true,
                }
            ]
            }
            ],
            "parrafo": [
                {
                "aspecto": "nombre_del_aspecto",
                "se_detecta": true,
                }
            ]
        }
        
        Debe aparecer exactamente un objeto por cada oración.
        Deben evaluarse todos los aspectos para cada oración.
        "negativas" se evalúa individualmente en cada oración.
        "uso_abundante_negativas" solo puede marcarse como true cuando al menos dos oraciones del párrafo hayan sido consideradas problemáticas por presentar una acumulación de elementos de modalidad negativa.
        Debe aparecer siempre la clave "parrafo", incluso cuando no se detecte ningún problema a nivel de párrafo.
        "se_detecta" debe ser siempre true o false.
         """
    )

evaluador_parrafo = dspy.Predict(EvaluarParrafo)

class EvaluarPalabras(dspy.Signature):
    parrafo = dspy.InputField(
        desc="Párrafo completo que debe analizarse."
    )

    palabras = dspy.InputField(
        desc="Lista de palabras del párrafo, con su número y posición."
    )

    aspectos_palabra = dspy.InputField(
        desc="Aspectos que deben evaluarse para cada palabra."
    )

    resultado_json = dspy.OutputField(
        desc="""
        JSON con formato:

        {
            "palabras": [
                {
                    "palabra": "OMS",
                    "indice": 4,
                    "aspectos": [
                        {
                            "aspecto": "sigla",
                            "se_detecta": true
                        }
                    ]
                }
            ]
        }

        Debe aparecer únicamente una entrada para las palabras que presenten
        al menos uno de los aspectos analizados.

        Para cada palabra detectada deben incluirse todos los aspectos que
        correspondan.

        "se_detecta" debe ser siempre true o false.

        La posición "indice" debe corresponder a la posición de la palabra
        dentro de la lista proporcionada.
        """
    )


evaluador_palabras = dspy.Predict(EvaluarPalabras)



#def evaluate_text(texto, fin, aspectos_seleccionados=None):
#    aspectos_dict = get_aspectos(fin)
#    if aspectos_seleccionados is None:
#        aspectos_seleccionados = list(aspectos_dict.keys())

#    aspectos = [
#        {
#            "nombre": nombre,
#            "descripcion": aspectos_dict[nombre]
#        }
#        for nombre in aspectos_seleccionados
#        if nombre in aspectos_dict
#    ]

#    resultado = evaluador(
#        texto=texto,
#        aspectos=aspectos
#    )
#    json_text = resultado.resultado_json.strip()

#    if "```json" in json_text:
#        json_text = json_text.split("```json", 1)[1].split("```", 1)[0].strip()
#    elif "```" in json_text:
#        json_text = json_text.replace("```", "").strip()

#    datos = json.loads(repair_json(json_text))
#    if isinstance(datos, dict):

#        datos_normalizados = []

#        for nombre, valor in datos.items():

            # Convertir "True"/"False" en booleanos
#            if isinstance(valor, str):
#                se_detecta = valor.strip().lower() == "true"
#            else:
#                se_detecta = bool(valor)

#            datos_normalizados.append({
#                "aspecto": nombre,
#                "se_detecta": se_detecta,
#                "razonamiento": ""
#            })

#        datos = datos_normalizados

#    return datos

# Abreviaturas que siempre van seguidas de algo: su punto nunca cierra la oración
_ABREVIATURAS = set("""dr dra dres dras sr sra sres sras srta dña prof profa ing lic arq excmo excma ilmo ilma mons gral cnel
    sto sta avda av ctra pza dpto depto pág págs pp vol vols núm núms art arts cap caps fig figs ed eds coord coords
    trad cf cfr vs tel tfno ej""".split())
# Abreviaturas que también pueden ir al final: su punto cierra la oración si después empieza otra
_ABREVIATURAS_FINALES = set("""etc ud uds vd vds aprox cía ltda inc jr máx mín ca ss sig sigs vv sp spp subsp var vid""".split())
# Palabras que suelen llevar detrás una letra suelta que no es una inicial («la vitamina C. Después...»)
_ANTES_DE_LETRA = set("""vitamina vitaminas hepatitis gripe influenza virus plan tipo tipos grupo grupos clase clases punto puntos letra
    letras caso opción apartado anexo serie fase linfocito linfocitos célula células proteína proteínas factor eje variable
    cepa categoría zona sección parte bloque nivel cromosoma cromosomas rayos gen genes siglo modelo equipo muestra planta
    vector conjunto""".split())
# Palabras que suelen empezar oración y que no son un apellido («el plan B. Luego...»)
_INICIOS_ORACION = set("""el la los las lo un una unos unas este esta estos estas esto ese esa esos esas eso aquel aquella
    su sus se es son fue en de del con por para sin sobre entre desde hasta según como cuando donde si no ni y o pero
    aunque porque pues así también tampoco además luego después entonces antes ahora hoy ayer sin embargo cada todo todos
    todas algunos algunas muchos muchas otro otra otros otras él ella ellos ellas nos hay ya al a tras durante mientras
    cuanto quien qué cómo finalmente""".split())
_PATRON_DIRECCION = re.compile(
    r'(?:https?://|www\.)[^\s<>«»]+'
    r'|[\w.+-]{1,64}@[\w-]{1,63}(?:\.[\w-]{1,63})+'
    r'|(?<![\w-])[\w-]{1,63}(?:\.[\w-]{1,63}){0,5}\.(?:com|org|net|edu|gov|gob|es|eu|info|io|mx|ar|cl|co|pe|uy)\b(?:/[^\s<>«»]*)?'
)
_PATRON_FINAL = re.compile(r'[.!?]+')
_PATRON_ALFANUMERICO = re.compile(r'[^\W_]')
_PATRON_CIERRE = re.compile(r'[)\]»”’]*(?:["\'](?=[\s)\]»”’.,;:]|$))?[)\]»”’]*')


def _empieza_oracion(resto):
    """Indica si lo que sigue a un punto (resto) parece el principio de otra oración."""
    resto = resto.lstrip().lstrip('«“‘"\'')
    return not resto or resto[0].isupper() or resto[0] in "¿¡—–-"


def _punto_final(linea, pos, fin):
    """Indica si el punto de linea[pos] cierra la oración. El texto siguiente empieza en fin, tras los signos de cierre."""
    siguiente = linea[pos + 1:pos + 2]
    anterior = linea[pos - 1:pos]

    # Decimales y millares (3.14, 1.000), «n.º», «etc., », nombres de archivo («datos.txt»)
    if siguiente.isdigit() and (anterior.isdigit() or not anterior.strip()):
        return False
    if siguiente and (siguiente in ",;:ºª" or siguiente.islower()):
        return False

    previo = linea[max(0, pos - 60):pos]
    resto = linea[fin:fin + 60]
    palabra = re.search(r'[^\W\d_]+$', previo)
    if not palabra:
        return True
    previo = previo[:palabra.start()]
    palabra = palabra.group()
    minuscula = palabra.lower()

    if len(palabra) > 1:
        # Plurales de siglas: «EE. UU.», «JJ. OO.»
        if re.fullmatch(r'([A-Z])\1', palabra):
            if re.match(r'\s*([A-Z])\1\.', resto):
                return False
            if re.search(r'\b([A-Z])\1\.\s*$', previo):
                return _empieza_oracion(resto)
        if palabra.isupper():
            return True
        if minuscula in _ABREVIATURAS:
            return not resto.strip()
        if minuscula == "etc":
            return not resto.lstrip()[:1].islower()
        if minuscula in _ABREVIATURAS_FINALES or (minuscula == "al" and re.search(r'\bet\s+$', previo)):
            return _empieza_oracion(resto)
        return True

    # A partir de aquí, letras sueltas. Con un número o un símbolo delante son unidades («20 °C.»)
    if not re.search(r'(?:^|[\s(\[«“"\']|\.-?)$', previo) or re.search(r'\d\s*$', previo):
        return palabra.isupper() or _empieza_oracion(resto)

    if palabra.islower():
        # «p. ej.», «a. C.», «p. 23», «s. XX»
        if re.match(r'\s*C\.', resto) and minuscula in "ad":
            return False
        if minuscula == "s" and re.match(r'\s*[IVX]+\b', resto):
            return False
        return _empieza_oracion(resto)

    # Iniciales: «J. Pérez», «J.M. Pérez», «J.-P. Sartre», «E. coli», «Pérez, J. (2020)»
    if siguiente.isalpha() or siguiente == "-":
        return False
    if re.match(r'\s*(?:&|\(\d{4})', resto) or resto.lstrip()[:1].islower():
        return False
    if not resto.lstrip()[:1].isalpha():
        return True
    if re.search(r'\b[ad]\.\s*$', previo) and palabra == "C":
        return True
    if re.search(r'(?:\b[^\W\d_]\.){2,}$', previo):  # Siglas con puntos: «O.N.U.»
        return True
    palabra_previa = re.search(r'([^\W\d_]+)\s+$', previo)
    if palabra_previa:
        palabra_previa = palabra_previa.group(1)
        if palabra_previa.lower() in _ANTES_DE_LETRA:
            return True
        if palabra in "IVX" and palabra_previa[0].isupper():  # «Carlos V.»
            return True
    return re.match(r'\s*([^\W\d_]+)', resto).group(1).lower() in _INICIOS_ORACION


def separar_oraciones(texto):
    """
        Separa el texto en oraciones conservando el índice de inicio de cada una dentro del texto original.

        Devuelve:
        [
        { "oracion": "...",
         "inicio": 0 }, ...
         ]
         """

    oraciones = []

    def guardar(inicio, fin):
        trozo = texto[inicio:fin]
        oracion = trozo.strip()
        if oracion:
            # Como strip() puede eliminar espacios iniciales, calculamos la posición real de la oración.
            oraciones.append({
                "oracion": oracion,
                "inicio": inicio + len(trozo) - len(trozo.lstrip())
            })

    inicio_linea = 0
    for linea in texto.split("\n"):  # Los saltos de línea siempre separan
        # Los puntos de una dirección web o de correo no separan, salvo el que la cierra
        en_direccion = {
            i for m in _PATRON_DIRECCION.finditer(linea)
            for i in range(m.start(), m.start() + len(m.group().rstrip('.,;:!?)]»”"\'')))
        }
        inicio = 0
        for signo in _PATRON_FINAL.finditer(linea):
            pos = signo.start()
            if pos in en_direccion:
                continue
            # Unos puntos suspensivos iniciales («...y entonces») pertenecen a la oración que empieza
            if not _PATRON_ALFANUMERICO.search(linea, inicio, pos):
                continue
            # Omisiones: «[...]» y «(...)»
            if linea[pos - 1] in "([" and linea[signo.end():signo.end() + 1] in (")", "]"):
                continue
            # Las comillas y los paréntesis de cierre se quedan con la oración que cierran
            fin = _PATRON_CIERRE.match(linea, signo.end()).end()
            if signo.group() == "." and not _punto_final(linea, pos, fin):
                continue
            guardar(inicio_linea + inicio, inicio_linea + fin)
            inicio = fin
        guardar(inicio_linea + inicio, inicio_linea + len(linea))
        inicio_linea += len(linea) + 1
    return oraciones

def ev_sentences(texto, aspectos_seleccionados=None, aspectos_parrafo_seleccionados=None):
    oraciones = separar_oraciones(texto)
    aspectos_oracion_dict = get_aspectos_oracion()
    aspectos_parrafo_dict = get_aspectos_parrafo()

    if aspectos_seleccionados is None:
        aspectos_seleccionados = aspectos_oracion_dict.keys()
    if aspectos_parrafo_seleccionados is None:
        aspectos_parrafo_seleccionados = aspectos_parrafo_dict.keys()

    aspectos_oracion = [
        {
            "nombre": nombre,
            "descripcion": aspectos_oracion_dict[nombre]
        }
        for nombre in aspectos_seleccionados
        if nombre in aspectos_oracion_dict
    ]
    aspectos_parrafo = [
        {
            "nombre": nombre,
            "descripcion": aspectos_parrafo_dict[nombre]
        }
        for nombre in aspectos_parrafo_seleccionados
        if nombre in aspectos_parrafo_dict
    ]

    oraciones_info = [
        {
            "numero": i+1,
            "oracion": item["oracion"],
        }
        for i, item in enumerate(oraciones)
    ]

    if not oraciones:
        return {
            "oracion": [],
            "parrafo": []
        }

    resultado = evaluador_parrafo(
        parrafo = texto,
        oraciones = oraciones_info,
        aspectos_oracion = aspectos_oracion,
        aspectos_parrafo = aspectos_parrafo
    )

    json_text = resultado.resultado_json.strip()

    if "```json" in json_text:
        json_text = (
            json_text
            .split("```json", 1)[1]
            .split("```", 1)[0]
            .strip()
        )
    elif "```" in json_text:
        json_text = json_text.split("```", "").strip()

    datos = json.loads(repair_json(json_text))

    if not isinstance(datos, dict):
        return {
            "oracion": [],
            "parrafo": []
        }

    resultados_oraciones = datos.get("oracion", [])
    resultados_parrafo = datos.get("parrafo", [])

    oraciones_detectadas = {
        "oracion": [],
        "parrafo": []
    }

    for resultado_oracion in resultados_oraciones:

        if not isinstance(resultado_oracion, dict):
            continue

        numero = resultado_oracion.get("oracion")

        # Comprobar que el número es válido
        if not isinstance(numero, int):
            continue

        if numero<1 or numero > len(oraciones):
            continue

        item = oraciones[numero-1]

        aspectos = resultado_oracion.get("aspectos", [])

        if not isinstance(aspectos, list):
            print("ERROR: 'aspectos' no es una lista")
            continue

        for aspecto in aspectos:

            if not isinstance(aspecto, dict):
                print("ERROR: el aspecto no es un diccionario")
                continue

            if aspecto.get("se_detecta", False):
                oraciones_detectadas["oracion"].append({
                    "inicio": item["inicio"],
                    "oracion": item["oracion"],
                    "aspecto": aspecto.get("aspecto", ""),
                    "razonamiento": aspecto.get("razonamiento", "")
                })

    for aspecto in resultados_parrafo:
        if not isinstance(aspecto, dict):
            continue

        if aspecto.get("se_detecta", False):
            oraciones_detectadas["parrafo"].append({
                "aspecto": aspecto.get("aspecto", ""),
                "razonamiento": aspecto.get("razonamiento", "")
            })

    return oraciones_detectadas

def separar_palabras(texto):
    """
    Separa el texto en palabras conservando la posición
    de cada palabra dentro del texto original.
    """

    palabras = []

    patron = re.compile(r'\b\w+\b', re.UNICODE)

    for i, match in enumerate(patron.finditer(texto), start=1):
        palabras.append({
            "indice": i,
            "palabra": match.group(),
            "inicio": match.start(),
            "fin": match.end()
        })

    return palabras

def ev_words(texto, aspectos_seleccionados=None):

    palabras = separar_palabras(texto)
    oraciones = separar_oraciones(texto)

    aspectos_dict = get_aspectos_palabra()

    if aspectos_seleccionados is None:
        aspectos_seleccionados = aspectos_dict.keys()

    aspectos_palabra = [
        {
            "nombre": nombre,
            "descripcion": aspectos_dict[nombre]
        }
        for nombre in aspectos_seleccionados
    ]

    palabras_info = [
        {
            "indice": palabra["indice"],
            "palabra": palabra["palabra"]
        }
        for palabra in palabras
    ]

    resultado = evaluador_palabras(
        parrafo=texto,
        palabras=palabras_info,
        aspectos_palabra=aspectos_palabra
    )

    if "```json" in resultado.resultado_json:
        json_text = (
            resultado.resultado_json
            .split("```json", 1)[1]
            .split("```", 1)[0]
        )
    else:
        json_text = resultado.resultado_json

    datos = json.loads(repair_json(json_text))

    if isinstance(datos, list):
        resultados_palabras = datos
    elif isinstance(datos, dict):
        resultados_palabras = datos.get("palabras", [])
    else:
        resultados_palabras = []

    palabras_detectadas = []

    for resultado_palabra in resultados_palabras:

        if not isinstance(resultado_palabra, dict):
            continue

        indice = resultado_palabra.get("indice")

        if not isinstance(indice, int):
            continue

        if indice < 1 or indice > len(palabras):
            continue

        palabra = palabras[indice - 1]

        oracion = ""
        inicio_oracion = None

        for item in oraciones:
            inicio_item = item["inicio"]
            fin_oracion = inicio_item + len(item["oracion"])

            if inicio_item <= palabra["inicio"] <= fin_oracion:
                oracion = item["oracion"]
                inicio_oracion = inicio_item
                break

        for aspecto in resultado_palabra.get("aspectos", []):

            if not isinstance(aspecto, dict):
                continue

            if aspecto.get("se_detecta", False):
                palabras_detectadas.append({
                    "palabra": palabra["palabra"],
                    "inicio": palabra["inicio"],
                    "fin": palabra["fin"],
                    "aspecto": aspecto.get("aspecto", ""),
                    "razonamiento": aspecto.get("razonamiento", ""),
                    "oracion": oracion,
                    "inicioFrase": inicio_oracion
                })

    return palabras_detectadas


class GenerarTablaHTML(dspy.Signature):
    """
    Genera una tabla HTML únicamente si el texto contiene datos
    estructurados suficientes para representarlos en forma tabular.
    """

    texto = dspy.InputField(
        desc="Texto del que se desea extraer una tabla."
    )

    es_posible = dspy.OutputField(
        desc="""
        Responde únicamente True o False.
        True si el texto contiene suficiente información estructurada
        para construir una tabla.
        False en caso contrario.
        """
    )

    caption = dspy.OutputField(
        desc = """
        Si es_posible=True, genera un título breve y descriptivo para la tabla,
        que permita entender qué información muestra.
        No incluyas la plabra "Tabla", números, HTML ni comillas.
        Devuelve únicamente el texto del título.
        
        Si es_poisble=False, devuelve una cadena vacía.
        """
    )

    tabla_html = dspy.OutputField(
        desc="""
        Si es_posible=True, devuelve únicamente el código HTML de una tabla
        válida utilizando las etiquetas:
        <table>, <thead>, <tbody>, <tr>, <th>, <td>.

        No icnluyas la etiqueta <caption>.
        No incluyas markdown, ni ```html.

        Si es_posible=False, devuelve una cadena vacía.
        """
    )

    razon = dspy.OutputField(
        desc="""
        Explica brevemente por qué sí o por qué no ha sido posible
        generar la tabla.
        """
    )


generador_tabla = dspy.Predict(GenerarTablaHTML)


def pedir_tabla(texto):
    """Pide la tabla al modelo sin pasar de PLAZO_TABLA_SEG en total. dspy, ante cualquier fallo (también si
    se agota el tiempo), repite la petición en formato JSON hasta dos veces: aquí solo se repite si el modelo
    ha respondido con un formato que no se entiende, y con el tiempo que quede."""
    limite = time.monotonic() + PLAZO_TABLA_SEG
    try:
        with dspy.context(adapter=dspy.ChatAdapter(use_json_adapter_fallback=False)):
            return generador_tabla(texto=texto)
    except AdapterParseError:
        restante = limite - time.monotonic()
        if restante < 10:
            raise
        with dspy.context(adapter=dspy.JSONAdapter()):
            return generador_tabla(texto=texto, config={"timeout": restante / 2})


class LectorTabla(HTMLParser):
    """Extrae filas, celdas y título de la tabla que escribe el modelo. Lo que no reconoce (otras etiquetas,
    atributos, texto fuera de las celdas) se descarta, así que a la página no llega nada que ejecute código."""

    SECCIONES = ("thead", "tbody", "tfoot")

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.filas = []        # [(sección, [celda, ...]), ...]
        self.titulo = []
        self._seccion = "tbody"
        self._fila = None
        self._texto = None     # lista donde se acumula el texto: la celda abierta, el título o ninguna
        self._ignorado = None  # script o style abierto

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style"):
            self._ignorado = tag
        elif tag in self.SECCIONES:
            self._cerrar_fila()
            self._seccion = tag
        elif tag == "tr":
            self._cerrar_fila()
            self._abrir_fila()
        elif tag in ("th", "td"):
            if self._fila is None:
                self._abrir_fila()
            celda = {"tag": tag, "attrs": self._combinadas(attrs), "texto": []}
            self._fila.append(celda)
            self._texto = celda["texto"]
        elif tag == "caption":
            self._cerrar_fila()
            self._texto = self.titulo
        elif tag in ("br", "p", "div", "li") and self._texto is not None:
            self._texto.append(" ")

    def handle_endtag(self, tag):
        if tag == self._ignorado:
            self._ignorado = None
        elif tag in ("th", "td", "caption"):
            self._texto = None
        elif tag in ("tr", "table") or tag in self.SECCIONES:
            self._cerrar_fila()
            if tag != "tr":
                self._seccion = "tbody"

    def handle_data(self, data):
        if self._texto is not None and self._ignorado is None:
            self._texto.append(data)

    def _abrir_fila(self):
        self._fila = []
        self.filas.append((self._seccion, self._fila))

    def _cerrar_fila(self):
        self._fila = self._texto = None

    @staticmethod
    def _combinadas(attrs):
        """Solo colspan y rowspan, y solo con un número razonable."""
        return "".join(
            f' {nombre}="{valor}"' for nombre, valor in dict(attrs).items()
            if nombre in ("colspan", "rowspan") and re.fullmatch(r"[1-9][0-9]{0,2}", valor or "")
        )


def _limpiar_texto(partes):
    return " ".join("".join(partes).split())


def sanear_tabla(html, caption):
    """Reconstruye la tabla del modelo solo con las etiquetas permitidas. Devuelve (html, título), o
    (None, None) si no hay ninguna celda con texto."""
    lector = LectorTabla()
    lector.feed(html or "")
    lector.close()

    filas = [
        (seccion, [(c["tag"], c["attrs"], _limpiar_texto(c["texto"])) for c in celdas])
        for seccion, celdas in lector.filas if celdas
    ]
    if not any(texto for _, celdas in filas for _, _, texto in celdas):
        return None, None

    caption = _limpiar_texto([caption or ""]) or _limpiar_texto(lector.titulo)
    partes = ["<table>"]
    if caption:
        partes.append(f"<caption>{escape(caption)}</caption>")
    for seccion, grupo in groupby(filas, key=lambda fila: fila[0]):
        partes.append(f"<{seccion}>")
        for _, celdas in grupo:
            partes.append("<tr>" + "".join(
                f"<{tag}{attrs}>{escape(texto)}</{tag}>" for tag, attrs, texto in celdas) + "</tr>")
        partes.append(f"</{seccion}>")
    partes.append("</table>")
    return "\n".join(partes), caption


def es_afirmativo(respuesta):
    """El modelo no siempre responde un True limpio: también «True.», «**True**» o «Sí»."""
    return re.match(r"\W*(true\b|(sí|si|yes|verdadero)\W*$)", str(respuesta), re.IGNORECASE) is not None


def generar_tabla_html(texto):
    try:
        resultado = pedir_tabla(texto)
    except Exception as e:  # litellm y dspy lanzan excepciones de muchos tipos según el fallo
        raise ErrorOllama(f"{type(e).__name__}: {e}") from e

    html = None
    if es_afirmativo(resultado.es_posible):
        html, caption = sanear_tabla(resultado.tabla_html, resultado.caption)

    if html:
        return {
            "success": True,
            "html": html,
            "caption": caption,
            "message": "Tabla generada correctamente."
        }

    return {
        "success": False,
        "html": None,
        "caption": None,
        "message": "No es posible generar una tabla HTML con la información disponible.",
        "reason": resultado.razon
    }