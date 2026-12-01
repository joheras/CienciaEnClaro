import re
import textstat

# textstat cuenta las sílabas con reglas del inglés (y aunque se le pida español, usa el guionado de
# pyphen, que no separa las vocales sueltas: "aéreo" le da 2). Las contamos con reglas del español.
VOCALES_FUERTES = set("aeoáéóíú")  # í y ú con tilde forman hiato, como las fuertes
VOCALES_DEBILES = set("iuü")
VOCALES = VOCALES_FUERTES | VOCALES_DEBILES


def silabas_palabra(palabra):
    """Número de sílabas de una palabra en español: un núcleo por cada grupo de vocales seguidas,
    más uno por cada hiato (dos vocales fuertes juntas, o una débil con tilde junto a otra vocal)."""
    p = palabra.lower()
    p = re.sub(r"(?<=[qg])u(?=[eiéí])", "", p)  # u muda: que, qui, gue, gui
    p = re.sub(r"y(?![aeiouáéíóúü])", "i", p)   # y final de sílaba suena como vocal: hoy, muy, y
    silabas, anterior = 0, None
    for letra in p:
        if letra in VOCALES:
            if anterior is None or (anterior in VOCALES_FUERTES and letra in VOCALES_FUERTES):
                silabas += 1
            anterior = letra
        else:
            anterior = None
    return max(silabas, 1)  # siglas sin vocales y números cuentan como una


def contar_silabas(texto):
    """Número de sílabas de un texto en español."""
    return sum(silabas_palabra(palabra) for palabra in re.findall(r"\w+", texto))


def fernandez_huerta(texto):
    """Dado un texto, devuelve el índice de Fernández-Huerta"""
    palabras = textstat.lexicon_count(texto)
    frases = textstat.sentence_count(texto)
    if palabras == 0 or frases == 0:
        return 0.0
    return 206.84 - 60 * contar_silabas(texto) / palabras - 1.02 * palabras / frases

def szigriszt_pazos(texto):
    palabras = textstat.lexicon_count(texto)
    frases = textstat.sentence_count(texto)
    if palabras == 0 or frases == 0:
        return 0.0
    return 206.835 - 62.3 * contar_silabas(texto) / palabras - palabras / frases

#Pongo en una lista las palabras comunes:
# Lista de palabras comunes sacadas de: https://github.com/mazyvan/most-common-spanish-words/
archivos = ["most-common-spanish-words.txt", "most-common-spanish-words-v2.txt", "most-common-spanish-words-v3.txt",
                "most-common-spanish-words-v4.txt", "most-common-spanish-words-v5.txt"]
def palabras_comunes():
    contenido = set()
    todas = set()
    for archivo in archivos:
        with open("mazyvan/"+archivo, "r", encoding="utf-8") as f:
            contenido.update(f.read().splitlines())
            for cont in contenido:
                todas.update(cont.split('|'))
    for t in todas:
        t.split('|')
    return set(todas)