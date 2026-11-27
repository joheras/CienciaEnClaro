import threading
from functools import lru_cache

import spacy

# Un único modelo spaCy para toda la aplicación (antes se cargaba una copia en cada módulo)
_modelo = spacy.load("es_core_news_sm")
_lock = threading.Lock()


@lru_cache(maxsize=4096)
def nlp(texto):
    """Analiza el texto con spaCy.
    El mismo texto se procesa muchas veces por petición (cada comprobación vuelve a analizar la oración),
    así que se cachea. Los Doc devueltos son compartidos: no deben modificarse.
    spaCy no garantiza ser seguro entre hilos, así que el análisis se hace de uno en uno."""
    with _lock:
        return _modelo(texto)
