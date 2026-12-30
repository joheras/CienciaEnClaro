# pip install spacy==3.7.5
# python -m spacy download es_core_news_sm
import nltk
import spacy
import re

from modules.nlp_compartido import nlp


def longitud_parrafo(texto):
    """ Dado un párrafo devuelve el número de frases que tiene """
    if len(texto) == 0:
        return 0
    else:
        # Si el párrafo no está vacío lo partimos en frases
        frases = nltk.sent_tokenize(texto, language="spanish")
        return len(frases)  # Devolvemos el número de frases que tiene


def longitud_frase(texto):
    "Dada una oración devuelve el número de palabras que tiene"
    palabras = [w for w in nltk.word_tokenize(texto, language="spanish") if w.isalpha()]
    return len(palabras)


def orden_sintactico(texto):
    "Dada una oración devuelve TRUE si sigue la estructura sujeto-vebo-complementos y FALSE en caso contrario"
    doc = nlp(texto)
    sujeto = [t for t in doc if t.dep_ in ("nsubj", "nsubj_pass")]
    verbo = [t for t in doc if t.dep_ == "ROOT" and t.pos_ == "VERB"]
    objeto = [t for t in doc if t.dep_ in ("obj", "iobj")]

    if sujeto and verbo and objeto:
        if not (sujeto[0].i < verbo[0].i < objeto[0].i):
            return False
    return True


# La siguiente función nos dice si una oración es válida o no.
def oracion_valida(texto):
    """
    Comprueba si un texto puede considerarse una oración válida.
    Analiza la oración y verifica que exista un nodo raíz
    y al menos un elemento sintáctico que indique estructura predicativa.
    """
    doc = nlp(texto)
    if not list(doc.sents):
        return False

    sent = list(doc.sents)[0]
    root = next((t for t in sent if t.dep_ == "ROOT"), None)

    if root is None:
        return False

    # Debe haber estructura predicativa
    tiene_predicacion = any(
        t.dep_ in (
            "nsubj", "nsubj:pass",
            "obj", "obl", "xcomp",
            "ccomp", "advmod"
        )
        for t in sent
    )
    return tiene_predicacion

def tiene_dos_o_mas_proposiciones_coordinadas(texto):
    doc = nlp(texto)

    verbos_coordinados = [
        token for token in doc
        if token.dep_ == "conj" and token.pos_ in ("VERB", "AUX")
    ]
    return len(verbos_coordinados) >= 2


def coordinada(texto, t):
    """Dada una oración, devuelve TRUE si es una oración coordinada, y FALSE en caso contrario.
    Además, devuelve la frase partida en los trozos correspondientes para que sea simple.
    """
    if t < 5:
        posiblesCortes = []
        cortes = []
        resultado = ''
        booleanos = []  # Cuando valga False es porque esa frase no está completa

        doc = nlp(texto)
        for token in doc:
            if token.dep_ == "cc":
                if str(doc[token.i]) != 'o':
                    posiblesCortes.append(token.i)
        if len(posiblesCortes)<2 and not(tiene_dos_o_mas_proposiciones_coordinadas(texto)):
            return False, texto
        else:
            final = posiblesCortes[-1]
            for i in range(len(posiblesCortes)):
                if (i == 0 and posiblesCortes[i] != final):
                    cortes.append(doc[:posiblesCortes[i]])
                elif (i == 0 and posiblesCortes[i] == final):
                    cortes.append(doc[:posiblesCortes[i]])
                    cortes.append(doc[posiblesCortes[i] + 1:])
                elif posiblesCortes[i] == final:
                    cortes.append(doc[posiblesCortes[i - 1] + 1:posiblesCortes[i]])
                    cortes.append(doc[posiblesCortes[i] + 1:])
                else:
                    cortes.append(doc[posiblesCortes[i - 1] + 1:posiblesCortes[i]])

            # Comprobamos si cada trozo está completo o no y almacenamos la información en "booleanos"
            for trozo in cortes:
                booleanos.append(oracion_valida(str(trozo)))

            # Si algún trozo falla vamos a comprobar si se puede unir con el anterior o con el siguiente
            contador = 0  # Para recorrernos el vector booleanos
            ni = 0  # El contador de nuevos_cortes
            j = 0  # El contador de posiblesCortes
            i = 0
            nuevos_cortes = []
            while ((False in booleanos) and (
                    contador < len(booleanos) and j < len(posiblesCortes))):  # Hay algún falso y todavía quedan cortes
                for x in range(len(booleanos)):
                    if i != x:  # Si gusiona una frase con la siguiente, avanza en Cortes pero no en booleano, así que con este if lo hacemos avanzar uno para igualarlos.
                        continue
                    # Si es True añade la información como estaba
                    if booleanos[i]:
                        nuevos_cortes.append(cortes[i])
                        ni = len(nuevos_cortes)
                        contador = contador + 1
                        i = i + 1
                    else:
                        # Intenta fusionar con el anterior
                        if ni > 0:
                            combinado = str(nuevos_cortes[ni - 1]) + ' ' + str(doc[posiblesCortes[j]]) + ' ' + str(
                                cortes[i])
                            # Si es frase
                            if oracion_valida(combinado):
                                nuevos_cortes[ni - 1] = combinado
                                j = j + 1
                                i = i + 1
                                continue
                        # Si no es frase intenta fusionar con el siguiente
                        if (i < len(cortes) - 1 and j < len(posiblesCortes)):
                            combinado = str(cortes[i]) + ' ' + str(doc[posiblesCortes[j]]) + ' ' + str(cortes[i + 1])
                            if oracion_valida(combinado):
                                nuevos_cortes.append(combinado)
                                ni = len(nuevos_cortes)
                                i = i + 2
                                j = j + 1
                                continue

                cortes = nuevos_cortes
                booleanos = []
                for trozo in cortes:
                    booleanos.append(oracion_valida(str(trozo)))

            if not (False in booleanos):
                for c in cortes:
                    if resultado == '':
                        resultado = str(c) + '.'
                    else:
                        resultado = resultado + ' ' + str(c)[0].upper() + str(c)[1:] + '.'
                resultado = resultado.replace('..', '.').replace(',.', '.').replace('\n.', '\n').replace('\n\n',
                                                                                                         '\n').replace(
                    ';.', '.')
            else:
                i = 0
                while i < len(cortes):
                    if (i < len(cortes) - 1 and j < len(posiblesCortes)):
                        combinado = str(cortes[i]) + ' ' + str(doc[posiblesCortes[j]]) + ' ' + str(cortes[i + 1])
                        resultado += combinado
                        if i + 1 < len(posiblesCortes):
                            resultado += str(doc[posiblesCortes[j]]) + ' '
                        i += 2
                    else:
                        resultado += str(cortes[i])
                        i += 1
            resultado = coordinada(resultado, t + 1)[1]


    else:
        return False, texto
    return resultado != texto, resultado


def yuxtapuesta(texto, t):
    """Dada una oración, devuelve TRUE si es una oración yuxtapuesta, y FALSE en caso contrario.
    Además, devuelve la frase partida en los trozos correspondientes para que sea simple.
    """
    if t < 5:
        doc = nlp(texto)
        posiblesCortes = []
        resultado = ''
        booleanos = []  # Cuando valga False es porque esa frase no estaba completa
        puntuaciones = []
        result = []

        posiblesCortes = re.split(r'[,:;]', texto)
        posiblesCortes = [parte.strip() for parte in posiblesCortes if parte.strip()]

        if posiblesCortes == [] or len(posiblesCortes) < 5 or (len(posiblesCortes) == 5 and '' in posiblesCortes):
            return False, texto
        else:
            # Comprobamos si cada trozo está completo o no y almacenamos la información en booleanos
            for trozo in posiblesCortes:
                booleanos.append(oracion_valida(str(trozo)))

            for i in range(len(posiblesCortes) - 1):
                puntuaciones.append(texto.split(posiblesCortes[i])[1][0])

            # Si algún trozo falla vamos a comprobar si se puede unir con el anterio o el siguiente
            ni = 0  # El contador de nuevos_cortes
            j = 0  # el contador de posiblesCortes
            x = 0  # el contador de booleanos
            nuevos_cortes = []
            if not (False in booleanos):
                nuevos_cortes = posiblesCortes
            while ((False in booleanos) and (
                    x < len(booleanos) and j < len(posiblesCortes))):  # Hay algún falso y todavía quedan cortes
                while x < len(booleanos):
                    # Si es True añade la información como estaba
                    if booleanos[x]:
                        nuevos_cortes.append(posiblesCortes[j])
                        ni = len(nuevos_cortes)
                        j = j + 1
                        x = x + 1
                    else:
                        # Intenta fusionar con el anterior
                        if ni > 0:
                            combinado = str(nuevos_cortes[ni - 1]) + puntuaciones[j - 1] + ' ' + posiblesCortes[j]
                            # Si es frase
                            if oracion_valida(combinado):
                                nuevos_cortes[ni - 1] = combinado
                                j = j + 1
                                ni = len(nuevos_cortes)
                                x = x + 1
                                continue
                        else:
                            # Si no es frase intenta fusionar con el siguiente
                            if (j < len(posiblesCortes) - 1):
                                combinado = posiblesCortes[j] + puntuaciones[j] + ' ' + posiblesCortes[j + 1]
                                if oracion_valida(combinado):
                                    nuevos_cortes.append(combinado)
                                    j = j + 2
                                    ni = len(nuevos_cortes)
                                    x = x + 2  # Porque hemos fusionado con el siguiente
                                    continue
                                else:
                                    nuevos_cortes.append(posiblesCortes[j])
                                    j = j + 1
                                    x = x + 1
                                    ni = len(nuevos_cortes)
                            else:
                                nuevos_cortes.append(posiblesCortes[j])
                                x = x + 1
                                j = j + 1
                                ni = len(nuevos_cortes)
                        if (j < len(posiblesCortes) - 1):
                            combinado = posiblesCortes[j] + puntuaciones[j] + ' ' + posiblesCortes[j + 1]
                            if oracion_valida(combinado):
                                nuevos_cortes.append(combinado)
                                j = j + 2
                                ni = len(nuevos_cortes)
                                x = x + 2  # Porque hemos fusionado con el siguiente
                                continue
                            else:
                                nuevos_cortes.append(posiblesCortes[j])
                                j = j + 1
                                x = x + 1
                                ni = len(nuevos_cortes)
                        else:
                            nuevos_cortes.append(posiblesCortes[j])
                            x = x + 1
                            j = j + 1
                            ni = len(nuevos_cortes)

        cortes = nuevos_cortes
        booleanos = []
        for trozo in cortes:
            booleanos.append(oracion_valida(str(trozo)))

        if not (False in booleanos):
            for c in cortes:
                if resultado == '':
                    resultado = str(c) + '.'
                else:
                    resultado = resultado + ' ' + str(c)[0].upper() + str(c)[1:] + '.'
            resultado = resultado.replace('..', '.').replace(',.', '.').replace('?.', '?').replace(';.', '.')
        else:
            i = 0
            while i < len(cortes):
                if i < len(cortes) - 1:
                    combinado = str(cortes[i]) + puntuaciones[i] + ' ' + cortes[i + 1]
                    resultado += combinado
                    if i + 1 < len(puntuaciones):
                        resultado += puntuaciones[i + 1] + ' '
                    i += 2
                else:
                    resultado += str(cortes[i])
                    i += 1
            if resultado != texto:
                resultado = yuxtapuesta(resultado, t + 1)[1]
            else:
                return False, texto
    else:
        return False, texto
    return resultado != texto, resultado


def concordancia(texto):
    """Dada una frase devuelve True si no tiene ningún fallo de concordancia, y False en caso contrario.
    Además, si está bien devuelve la oración original y si está mal devuelve una lista con los errores"""
    errores = []
    doc = nlp(texto)
    for token in doc:
            # Determinante y sustantivo
            if token.pos_ == "DET":
                if token.head.pos_ == "ADJ":
                    head = "adjetivo"
                elif token.head.pos_ == "NOUN":
                    head = "sustantivo"
                elif token.head.pos_ == "VERB":
                    head = "verbo"
                elif token.head.pos_ == "PRON":
                    head = "pronombre"
                else:
                    head = str(token.head.pos_)
                if token.morph.get("Gender") and token.head.morph.get("Gender"):
                    if token.morph.get("Gender") != token.head.morph.get("Gender"):
                        errores.append(f"Determinante ({token.text}) y {head} ({token.head.text}) no concordan en género")
                if token.morph.get("Number") and token.head.morph.get("Number"):
                    if token.morph.get("Number") != token.head.morph.get("Number"):
                        errores.append(f"Determinante ({token.text}) y {head} ({token.head.text}) no concordan en número")

            # Adjetivo y sustantivo
            elif token.pos_ == "ADJ" and (token.dep_ == "amod" or token.dep_ == "flat" or token.dep_ == "ROOT"):
                # Para evitar que, por problemas de spacy, detecte un sustantivo como nombre propio
                # Comprobar si se trata de nombre propio
                if token.head.pos_ == "PROPN" and token.text.islower():
                    errores.append(f"Posible error de concordancia con el {head} ({token.head.text})")

                if token.head.pos_ == "ADJ":
                    head = "adjetivo"
                elif token.head.pos_ == "NOUN":
                    head = "sustantivo"
                elif token.head.pos_ == "VERB":
                    head = "verbo"
                elif token.head.pos_ == "PRON":
                    head = "pronombre"
                else:
                    head = str(token.head.pos_)
                if token.morph.get("Gender") and token.head.morph.get("Gender"):
                    if token.morph.get("Gender") != token.head.morph.get("Gender"):
                        errores.append(f"Adjetivo ({token.text}) y {head} ({token.head.text}) no concordan en género")
                if token.morph.get("Number") and token.head.morph.get("Number"):
                    if token.morph.get("Number") != token.head.morph.get("Number"):
                        errores.append(f"Adjetivo ({token.text}) y {head} ({token.head.text}) no concordan en número")

            elif token.pos_ == "NOUN":
                if token.head.pos_ == "ADJ":
                    head = "adjetivo"
                elif token.head.pos_ == "NOUN":
                    head = "sustantivo"
                elif token.head.pos_ == "VERB":
                    head = "verbo"
                elif token.head.pos_ == "PRON":
                    head = "pronombre"
                else:
                    head = str(token.head.pos_)
                if token.morph.get("Gender") and token.head.morph.get("Gender"):
                    if token.morph.get("Gender") != token.head.morph.get("Gender"):
                        errores.append(f"Sustantivo ({token.text}) y {head} ({token.head.text}) no concordan en género")
                if token.morph.get("Number") and token.head.morph.get("Number"):
                    if token.morph.get("Number") != token.head.morph.get("Number"):
                        errores.append(f"Sustantivo ({token.text}) y {head} ({token.head.text}) no concordan en número")


            # Sujeto y verbo
            elif token.dep_ == "nsubj":
                if token.head.pos_ == "ADJ":
                    head = "adjetivo"
                elif token.head.pos_ == "NOUN":
                    head = "sustantivo"
                elif token.head.pos_ == "VERB":
                    head = "verbo"
                elif token.head.pos_ == "PRON":
                    head = "pronombre"
                else:
                    head = str(token.head.pos_)
                if token.morph.get("Person") and token.head.morph.get("Person"):
                    if token.morph.get("Person") != token.head.morph.get("Person"):
                        errores.append(f"Sujeto ({token.text}) y {head} ({token.head.text}) no concordan en persona")
                if token.morph.get("Number") and token.head.morph.get("Number"):
                    if token.morph.get("Number") != token.head.morph.get("Number"):
                        errores.append(f"Sujeto ({token.text}) y {head} ({token.head.text}) no concordan en número")

    if errores == []:
        return True, texto
    else:
        return False, errores


def pasiva_perifrastica(texto):
    """Dada una frase devuelve el inicio y fin de la construcción pasiva perifrastica.
    Una pasiva es perifrástrica si está compuesta por el verbo "ser" conjugado y un participio.
    Por ejemplo: La carta FUE ESCRITA por María."""
    doc = nlp(texto)
    for token in doc:
        if token.morph.get("VerbForm") == ["Part"]:
            # Ver si tiene como auxiliar "ser"
            for child in token.children:
                if child.lemma_ == "ser" and child.pos_ == "AUX":
                    inicio = child.idx
                    fin = token.idx + len(token.text)
                    return inicio, fin
    return None


def pasiva_refleja(texto):
    """Dada una frase devuelve el inicio y fin de la construcción pasiva refleja.
    Una pasiva es refleja si está compuesta por "se" y un verbo transitivo.
    Por ejemplo: SE VENDIERON las entradas."""
    doc = nlp(texto)
    for token in doc:
        if token.dep_ == "expl:pass":
            # Se comprueba si hay sujeto paciente con el verbo
            if any(child.dep_ == "nsubj" for child in token.head.children):
                inicio = token.idx
                fin = token.head.idx + len(token.head.text)
                return inicio, fin
    return None


def infinitivo(texto):
    """Dada una frase devuelve los verbos en infinitivos encontrados en dicha frase."""
    doc = nlp(texto)
    resultados = []

    for token in doc:
        if token.pos_ == "VERB" and "Inf" in token.morph.get("VerbForm"):
            if token.head.pos_ not in ("VERB", "AUX"):
                resultados.append(token)
    return resultados


def gerundio(texto):
    """Dada una frase devuelve los verbos en gerundio encontrados en dicha frase."""
    doc = nlp(texto)
    resultados = []

    for token in doc:
        if token.pos_ == "VERB" and "Ger" in token.morph.get("VerbForm"):
            # Miramos si tiene auxiliar
            tiene_aux = any(child.pos_ == "AUX" for child in token.children) or (token.head.pos_ == "AUX")
            if not tiene_aux:
                resultados.append(token)
    return resultados


def participio(texto):
    """Dada una frase devuelve los verbos en participio encontrados en dicha frase."""
    doc = nlp(texto)
    resultados = []

    for token in doc:
        if token.pos_ == "VERB" and "Part" in token.morph.get("VerbForm"):
            # Miramos si tiene auxiliar
            tiene_aux = any(child.pos_ == "AUX" for child in token.children) or (token.head.pos_ == "AUX")
            if not tiene_aux:
                resultados.append(token)
    return resultados


# Necesario para los incisos:
MIN_TOKENS = 2  # mínimo tokens para considerar un inciso válido
PUNCT_TO_STRIP = ",;:—-()[] "  # limpiar alrededor de incisos

MARCADORES_DISCURSIVOS = [
    "es decir, ", "sin embargo, ", "no obstante, ", "por ejemplo, ",
    "sin duda, ", "en efecto, ", "además, ", "esto es, ", "de hecho, "
]

def clean_text(text):
    return text.strip().strip(PUNCT_TO_STRIP)

def normaliza_espacios(texto):
    return re.sub(r"\s{2,}", " ", texto).strip()

# === 4. Detectar incisos explícitos (paréntesis, guiones, comas) ===
def detectar_incisos_explicitos(oracion):
   """
    Devuelve una lista de diccionarios:
    {
        'texto': contenido del inciso,
        'span': forma exacta a eliminar,
        'tipo': comas | guiones | paréntesis
        'oracion': la oración original
    }
    """
   #patron = r"(?:,([^,]+),)|(?:—([^—]+)—)|(?:\(([^)]+)\))"
   patron1 = r"(?<=,)\s*([^,]+?)\s*(?=,)"
   patron2 = r",\s*(.+?)\s*,\s*(?=[^,]+$)"

   #encontrados = re.findall(patron, oracion)
   #incisos = [i for grupo in encontrados for i in grupo if i]
   incisos1 = re.findall(patron1, oracion)
   incisos2 = re.findall(patron2, oracion)
   resultados = []
   for inciso in incisos1:
        texto = clean_text(inciso)
        if len(texto.split()) < MIN_TOKENS:
            continue
        # tipo según puntuación
        if f"({inciso})" in oracion:
            tipo = "paréntesis"
            forma = f"({inciso})"
        elif f"—{inciso}—" in oracion:
            tipo = "guiones"
            forma = f"-{inciso}-"
        else:
            tipo = "comas"
            forma = f", {inciso},"

        resultados.append({
            "texto":texto,
            "span": forma,
            "tipo": tipo,
            "oracion": oracion})

   for inciso in incisos2:
      texto = clean_text(inciso)
      if len(texto.split()) < MIN_TOKENS:
          continue
      # tipo según puntuación
      if f"({inciso})" in oracion:
          tipo = "paréntesis"
          forma = f"({inciso}) "
      elif f"—{inciso}—" in oracion:
          tipo = "guiones"
          forma = f"-{inciso}-"
      else:
          tipo = "comas"
          forma = f", {inciso},"

      resultados.append({
          "texto":texto,
          "span": forma,
          "tipo": tipo,
          "oracion": oracion})

   return resultados


# === 5. Detectar incisos sintácticos “reales” ===
def detectar_incisos_sintacticos(sent):
    resultados = []

    # 1️⃣ Aposiciones (appos)
    for token in sent:
        if token.dep_ == "appos":
            span = sent[token.left_edge.i : token.right_edge.i + 1]
            texto = clean_text(span.text)
            if len(texto.split()) >= MIN_TOKENS:
              resultados.append({
                  "texto": texto,
                  "span": span.text,
                  "tipo": "aposición",
                  "oracion": sent.text.strip()})

    # 2️⃣ Marcadores discursivos cortos (advmod)
    texto = sent.text.lower()
    for marcador in MARCADORES_DISCURSIVOS:
        if marcador in texto:
              resultados.append({
                  "texto": marcador,
                  "span": marcador,
                  "tipo": "marcador",
                  "oracion": sent.text.strip()})
    return resultados


doc = nlp("Nos ponemos en contacto con vosotros desde el Comité Organizador de las III JJI, formado por Joaquín Ortiz de Murua, Laura Moreno, Mayra Vanessa Alvear y Alejandro Marcos, para anunciar las III Jornadas de Jóvenes Investigadores del DMC (JJI-DMC 25/26). María la amiga de mi hermana es muy maja.")
for sent in doc.sents:
    oracion = sent.text.strip()

def inciso(frase):
    """
        Dado una frase y la posición en la que empieza con respecto al texto, devuelve la posición final de la frase y una lista vacía si no tiene inciso.
        En caso contrario, devuelve la posición final y un comentario con:
        - comment_id: un identificador único
        - start: donde empieza la frase
        - end: donde acaba la frase
        - text: el problema de la frase
        - description: no abusar de los incisos
        - suggestion: la frase sin el inciso
        - type: el tipo de error (morfosintáctico)
        - original: la frase
        """
    result = []
    doc = nlp(frase)
    incisos_total = []
    for sent in doc.sents:
        oracion = sent.text.strip()
        incisos_total.extend(detectar_incisos_explicitos(oracion) or [])
        incisos_total.extend(detectar_incisos_sintacticos(sent) or [])

    # eliminar duplicados
    unicos = []
    reserva = [] #Lo hago así para añadir primero los marcadores discursivos
    visto = set()
    for item in incisos_total:
        tupla = (item["texto"], item["oracion"])
        if item['tipo'] == 'marcador':
          if tupla not in visto:
              visto.add(tupla)
              unicos.append(item)
        else:
            reserva.append(item)
    for r in reserva:
      tupla2 = (r["texto"], r["oracion"])
      if tupla2 not in visto:
          visto.add(tupla2)
          unicos.append(r)

    incisos_total = unicos

    # quitamos el posible inciso para ver si la frase tiene sentido
    partidos = []
    nuevos = []
    for inciso in incisos_total:
        partido = inciso["oracion"].split(inciso["texto"])
        nuevo = ""
        for i in range(len(partido)):
            aux = clean_text(partido[i])
            if inciso["tipo"]=='marcador':
                nuevo = nuevo + aux + ', '
            else:
               nuevo = nuevo + aux + ' '
        nuevo = nuevo.strip().replace('.,', '.')
        if oracion_valida(nuevo):
            result.append({#"id": comment_id, "start": pos_inicial, "end": end, "text": "Frase con inciso",
                           #"description": "No abusar de los incisos",
                           "suggestion": nuevo,
                           #"type": "inciso",
                           "original": frase,
                           # ,"error": "longFrase",
                           "inciso": inciso
                           })
    return result

def filtrarInciso(frase):
  doc = nlp(frase)
  esInciso = False
  raices = []
  for token in doc:
    if token.dep_ == "ROOT":
        raices.append(token.text)
  posibles = []
  subarboles = []
  resultado = inciso(frase)
  if resultado == []:
    return frase
  else:
    for r in resultado:
      for raiz in raices:
        doc2 = nlp(r['suggestion'])
        if not any(t.dep_=="ROOT" and t.pos_=="VERB" for t in doc2): # Si tiene verbo raíz no es inciso
          continue
        if raiz not in r['suggestion']: # Si el verbo principal de la oración está en el inciso, realmente no es un inciso
          continue
        for t in doc2:
          if t.dep_=="ROOT" and t.text==raiz:
            for p in doc2:
              if p.dep_ in {"amod", "acl", "appos", "nmod", "advcl", "obl", "parataxis", "advmod"}:
                subarbol = doc2[p.left_edge.i : p.right_edge.i +1].text.strip(" ,") # Al eliminar el subarbol completo, debe coincidir con la sugerencia
                subarboles.append(subarbol)
    for r in resultado:
      for arbol in subarboles:
        if arbol == r['inciso']['span'].strip(" ,") or arbol == r['inciso']['texto'].strip(" ,"):
            posibles.append((r['suggestion']).replace('  ',' ').replace(' .', '.'))
    sintacticos = detectar_incisos_sintacticos(doc)
    for sint in sintacticos:
      if len(frase.split(sint['span']))>1:
        posibles.append((frase.split(sint['span'])[0]+' '+frase.split(sint['span'])[1]).replace('  ',' ').replace(' .', '.'))
  for p in posibles:
      if p != frase and p != []:
          esInciso = True
  return esInciso

def relativo(frase):
    relativos =  {"que", "quien", "quienes", "cual", "cuales", "cuyo", "cuya", "cuyos", "cuyas", "donde", "como", "cuando"}
    doc = nlp(frase)
    estado = False
    for token in doc:
        if token.text.lower() in relativos:
            preantecedente = token.head
            antecedente = preantecedente.head
            distancia = abs(token.i-antecedente.i)
            if distancia>4:
                estado=True
            return estado, distancia
    return estado, 0

def concordancia(frase):
  errores = []
  doc = nlp(frase)
  for token in doc:
    #Determinante y sustantivo
    if token.pos_=="DET":
      if token.head.pos_=="ADJ":
        head = "adjetivo"
      elif token.head.pos_=="NOUN":
        head = "sustantivo"
      elif token.head.pos_=="VERB":
        head = "verbo"
      else:
        head = str(token.head.pos_)
      if token.morph.get("Gender") and token.head.morph.get("Gender"):
        if token.morph.get("Gender") != token.head.morph.get("Gender"):
          errores.append(f"Determinante ({token.text}) y {head} ({token.head.text}) no concordan en género")
      if token.morph.get("Number") and token.head.morph.get("Number"):
        if token.morph.get("Number") != token.head.morph.get("Number"):
          errores.append(f"Determinante ({token.text}) y {head} ({token.head.text}) no concordan en número")

    #Adjetivo y sustantivo
    elif token.pos_ == "ADJ" and (token.dep_=="amod" or token.dep_=="flat" or token.dep_=="ROOT"):
      # Para evitar que, por problemas de spacy, detecte un sustantivo como nombre propio
      # Comprobar si se trata de nombre propio
      if token.head.pos_=="PROPN" and token.text.islower():
          errores.append(f"Posible error de concordancia con el {head} ({token.head.text})")

      if token.head.pos_=="ADJ":
        head = "adjetivo"
      elif token.head.pos_=="NOUN":
        head = "sustantivo"
      elif token.head.pos_=="VERB":
        head = "verbo"
      else:
        head = str(token.head.pos_)
      if token.morph.get("Gender") and token.head.morph.get("Gender"):
        if token.morph.get("Gender") != token.head.morph.get("Gender"):
          errores.append(f"Adjetivo ({token.text}) y {head} ({token.head.text}) no concordan en género")
      if token.morph.get("Number") and token.head.morph.get("Number"):
        if token.morph.get("Number") != token.head.morph.get("Number"):
          errores.append(f"Adjetivo ({token.text}) y {head} ({token.head.text}) no concordan en número")

    elif token.pos_ == "NOUN":
      if token.head.pos_=="ADJ":
        head = "adjetivo"
      elif token.head.pos_=="NOUN":
        head = "sustantivo"
      elif token.head.pos_=="VERB":
        head = "verbo"
      else:
        head = str(token.head.pos_)
      if token.morph.get("Gender") and token.head.morph.get("Gender"):
        if token.morph.get("Gender") != token.head.morph.get("Gender"):
          errores.append(f"Sustantivo ({token.text}) y {head} ({token.head.text}) no concordan en género")
      if token.morph.get("Number") and token.head.morph.get("Number"):
        if token.morph.get("Number") != token.head.morph.get("Number"):
          errores.append(f"Sustantivo ({token.text}) y {head} ({token.head.text}) no concordan en número")


    # Sujeto y verbo
    elif token.dep_ == "nsubj":
      if token.head.pos_=="ADJ":
        head = "adjetivo"
      elif token.head.pos_=="NOUN":
        head = "sustantivo"
      elif token.head.pos_=="VERB":
        head = "verbo"
      else:
        head = str(token.head.pos_)
      if token.morph.get("Person") and token.head.morph.get("Person"):
        if token.morph.get("Person") != token.head.morph.get("Person"):
          errores.append(f"Sujeto ({token.text}) y {head} ({token.head.text}) no concordan en persona")
      if token.morph.get("Number") and token.head.morph.get("Number"):
        if token.morph.get("Number") != token.head.morph.get("Number"):
          errores.append(f"Sujeto ({token.text}) y {head} ({token.head.text}) no concordan en número")
  if errores!=[]:
      return True
  else:
      return False


PRONOUN_SUBJECTS = {
    "yo", "tú", "él", "ella", "usted",
    "nosotros", "nosotras", "vosotros", "vosotras",
    "ellos", "ellas", "ustedes"
}

def eliptico(sent):
    "Devuelve True si tiene pronombre explícito, False si no"
    doc = sent
    # 1. Buscar dependencias de sujeto
    for token in doc:
        if token.dep_ in ("nsubj", "nsubj:pass", "csubj"):
            return True

    # 2. Buscar pronombres explícitos
    for token in doc:
        if token.pos_ == "PRON" and token.lower_ in PRONOUN_SUBJECTS:
            return True

    return False