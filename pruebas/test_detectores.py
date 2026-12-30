"""Pruebas de los detectores lingüísticos por reglas. No necesitan ni el modelo ni el servidor.

Uso, desde la raíz del proyecto:
    python -m unittest pruebas/test_detectores.py
"""
import os
import re
import subprocess
import sys
import unittest
from pathlib import Path

RAIZ = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(RAIZ))
os.chdir(RAIZ)  # Los módulos leen static/ con rutas relativas

from modules import auxiliares_lexsem, auxiliares_pragdisc, lexsem
from modules.auxiliares_morfosintaxis import longitud_parrafo
from modules.observaciones_llm import separar_oraciones
from modules.pragdisc import conectores_punt


def separar_original(texto):
    """La versión anterior de separar_oraciones, como referencia para la prosa normal."""
    resultado = []
    for m in re.finditer(r'[^.!?\n]+[.!?]+|[^\n]+(?=\n|$)', texto):
        if m.group().strip():
            inicio = m.start() + len(m.group()) - len(m.group().lstrip())
            resultado.append({"oracion": m.group().strip(), "inicio": inicio})
    return resultado


class SepararOraciones(unittest.TestCase):
    def comprobar(self, *oraciones, union=" "):
        texto = union.join(oraciones)
        resultado = separar_oraciones(texto)
        self.assertEqual([o["oracion"] for o in resultado], list(oraciones))
        for o in resultado:
            self.assertEqual(set(o), {"oracion", "inicio"})
            self.assertEqual(texto[o["inicio"]:o["inicio"] + len(o["oracion"])], o["oracion"])

    def test_no_parte(self):
        for oracion in (
            "El número pi vale 3.14 y no termina.",
            "Viven 1.200.000 personas en la zona.",
            "La Dra. García y el Sr. López investigan.",
            "Hay mamíferos marinos, p. ej. la ballena, en la zona.",
            "Lo aprobó EE. UU. en otoño.",
            "Había perros, gatos, etc. y nadie los cuidaba.",
            "Había perros, gatos, etc., en la calle.",
            "Los datos están en https://www.ejemplo.org/a.html?b=1.2 desde ayer.",
            "Escribe a ana.perez@ejemplo.es para saber más.",
            "Lo descubrió J. Pérez en su laboratorio.",
            "Lo descubrió J. M. Pérez en su laboratorio.",
            "Lo escribió J.-P. Sartre en París.",
            "La bacteria E. coli vive en el intestino.",
            "Roma creció en el s. II a. C. y después cayó.",
            "Véase la pág. 23 y la fig. 4 del n.º 5.",
            "Según Pérez et al. (2020), el hielo se funde.",
            "El texto [...] continúa aquí.",
        ):
            with self.subTest(oracion):
                self.comprobar(oracion)

    def test_sigue_partiendo(self):
        for oraciones in (
            ("Llovió ayer.", "Hoy hace sol."),
            ("Había perros, gatos, etc.", "Nadie los cuidaba."),
            ("Nació en EE. UU.", "Después vivió en Roma."),
            ("Ocurrió en el siglo II a. C.", "Roma creció."),
            ("Las naranjas tienen vitamina C.", "Los limones también."),
            ("Reinó Carlos V.", "Murió en Yuste."),
            ("El agua estaba a 20 °C.", "Se enfrió pronto."),
            ("El valor es 3.14.", "Es un número irracional."),
            ("Ocurrió en 2021.", "Fue un año seco."),
            ("Visita https://ejemplo.org/a.b.", "Allí está todo."),
            ("¿Qué es un virus?", "¡Buena pregunta!", "Veámoslo."),
            ("Esperó...", "Nadie vino."),
            ("Dijo: «No lo sé.»", "Luego se fue."),
        ):
            with self.subTest(oraciones):
                self.comprobar(*oraciones)

    def test_puntos_suspensivos_iniciales(self):
        self.comprobar("...y entonces llovió.", "Luego salió el sol.")

    def test_saltos_de_linea(self):
        self.comprobar("Un título", "Vive con la Dra.", "García llegó.", union="\n")
        self.assertEqual(separar_oraciones(""), [])
        self.assertEqual(separar_oraciones(" \n\n "), [])

    def test_ejemplo_igual_que_antes(self):
        texto = (RAIZ / "static/ejemplo.txt").read_text(encoding="utf-8")
        self.assertEqual(separar_oraciones(texto), separar_original(texto))


class PuntuacionConectores(unittest.TestCase):
    def test_correctos(self):
        for texto in (
            "Los niños jugaron a pesar de la lluvia.",
            "Vino Ana y Luis además.",
            "Vino Ana, además.",
            "¿Vino Ana además?",
            "A pesar de la lluvia, los niños jugaron.",
            "Sin embargo, llovió.",
            "Hay muchas aves, por ejemplo: el mirlo.",
        ):
            with self.subTest(texto):
                self.assertFalse(conectores_punt(texto))

    def test_siguen_marcandose(self):
        for texto, pos, conector in (
            ("A pesar de la lluvia los niños jugaron.", 0, "a pesar de"),
            ("Sin embargo llovió.", 0, "sin embargo"),
            ("Vino Ana y además Luis.", 11, "además"),
            ("Llovió, sin embargo salimos.", 8, "sin embargo"),
        ):
            with self.subTest(texto):
                self.assertEqual(conectores_punt(texto), (True, pos, conector))

    def test_primero_y_mas_largo(self):
        self.assertEqual(conectores_punt("Además llovió y sin embargo salimos."), (True, 0, "además"))
        self.assertEqual(conectores_punt("Resumiendo lo planteado llovió."), (True, 0, "resumiendo lo planteado"))

    def test_determinista(self):
        # El orden de un set de cadenas cambia con la semilla de cada proceso
        codigo = ("from modules.pragdisc import conectores_punt as c;"
                  "print(c('Resumiendo lo planteado llovió y sin embargo salimos y además cenamos por ello.'))")
        salidas = {
            subprocess.run([sys.executable, "-c", codigo], capture_output=True, text=True, check=True,
                           env={**os.environ, "PYTHONHASHSEED": str(semilla)}).stdout
            for semilla in range(4)
        }
        self.assertEqual(salidas, {"(True, 0, 'resumiendo lo planteado')\n"})


class LongitudParrafo(unittest.TestCase):
    def test_tokenizador_espanol(self):
        self.assertEqual(longitud_parrafo("La sede está en la avda. Galileo de Madrid."), 1)

    def test_sigue_contando(self):
        self.assertEqual(longitud_parrafo(""), 0)
        self.assertEqual(longitud_parrafo("Llovió ayer. Hoy hace sol."), 2)


class Nominalizada(unittest.TestCase):
    def test_mayusculas(self):
        for palabra in ("Contaminación", "contaminación"):
            self.assertTrue(auxiliares_lexsem.nominalizada(palabra), palabra)

    def test_no_nominalizadas(self):
        for palabra in ("Mesa", "Pérez", "perro", "comer", "nada", ""):
            self.assertFalse(auxiliares_lexsem.nominalizada(palabra), palabra)

    def test_filtra_antes_de_spacy(self):
        original = auxiliares_lexsem.nlp
        auxiliares_lexsem.nlp = lambda texto: self.fail("no debe llamar a spaCy")
        try:
            self.assertFalse(auxiliares_lexsem.nominalizada("perro"))
        finally:
            auxiliares_lexsem.nlp = original


class ListasDeTerminos(unittest.TestCase):
    def test_erratas(self):
        self.assertNotIn("por úlitmo", auxiliares_pragdisc.conect)
        self.assertIn("por último", auxiliares_pragdisc.conect)
        for palabra in ("crátera", "ablación"):  # Faltaba la coma que las separa
            self.assertTrue(lexsem.tecnisimos(palabra), palabra)


if __name__ == "__main__":
    unittest.main()
