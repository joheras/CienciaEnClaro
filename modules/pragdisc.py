from modules.auxiliares_pragdisc import *
import nltk
import re

def falta_conectores(texto):
    frases = nltk.sent_tokenize(texto, language="spanish")

    necesita = numero_conectores(frases)
    tiene, _ = contar_conectores(texto)

    return tiene < necesita

def conectores_repe(texto):
    _, conectores = contar_conectores(texto)

    return any(cantidad > 1 for cantidad in conectores.values())

# Signos que cierran la oración justo después del conector («Vino Ana y Luis además.»)
PUNTUACION_FINAL = re.compile(r"[)\]»”\"']*[.!?…;]")

def conectores_punt(texto):
    """Dada una oración, devuelve False si los conectores están bien puntuados.
    En caso contrario, devuelve True, la posición y el conector del primer fallo.
    Si varios conectores fallan en la misma posición, se devuelve el más largo."""
    texto_min = texto.lower()

    conectores_dos_puntos = ["por ejemplo"]

    conectores_con_complemento = {
        "mientras que",
        "a pesar de",
        "a diferencia de",
        "en contraposición a",
        "al revés que"
    }

    fallos = []

    for conector in conect:
        conector_min = conector.lower()
        pos = texto_min.find(conector_min)

        while pos != -1:
            fin = pos + len(conector_min)

            antes_ok = (
                pos == 0 or not texto[pos - 1].isalnum()
            )

            despues_ok = (
                fin == len(texto) or not texto[fin].isalnum()
            )

            if antes_ok and despues_ok and not PUNTUACION_FINAL.match(texto, fin):

                inicio_oracion = (
                        pos ==0
                        or texto_min[:pos].endswith(". ")
                        or texto_min[:pos].endswith("; ")
                        or texto_min[:pos].endswith("(")
                )

                tras_coma = texto_min[:pos].endswith(", ")

                if inicio_oracion or tras_coma:

                    if texto[fin:].startswith(", " if inicio_oracion else ","):
                        correcto = True
                    elif (conector_min in conectores_dos_puntos and texto[fin:].startswith(":")):
                        correcto = True
                    elif conector_min in conectores_con_complemento:
                        # La coma va detrás del complemento
                        correcto = texto.find(",", fin) != -1
                    else:
                        correcto = False

                else:
                    # A mitad de oración, los conectores con complemento no necesitan coma
                    correcto = (
                        conector_min in conectores_con_complemento
                        or texto[fin:].startswith(", ")
                    )

                if not correcto:
                    fallos.append((pos, conector_min))
                    break  # Los siguientes del mismo conector están más adelante

            pos = texto_min.find(conector_min, pos + 1)

    if not fallos:
        return False

    pos, conector_min = min(fallos, key=lambda fallo: (fallo[0], -len(fallo[1])))
    return True, pos, conector_min
