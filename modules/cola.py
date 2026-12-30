import threading
import time
from contextlib import contextmanager

from modules.observaciones_llm import separar_oraciones


def unidades_parrafo(texto):
    """Trabajo de analizar un párrafo: el modelo evalúa cada oración y, una vez, el párrafo completo."""
    return len(separar_oraciones(texto)) + 0.5


def unidades_documento(texto):
    """Trabajo del análisis global: unas pocas preguntas sobre el texto completo, que crece con su longitud."""
    return 1 + len(texto) / 2000


class EstimadorEspera:
    """Lleva la cuenta de los análisis en curso y aprende cuánto tarda una unidad de trabajo.

    Los análisis se reparten la GPU por turnos, así que uno tarda aproximadamente
    unidades x seg_por_unidad x análisis en curso. Cada análisis terminado ajusta seg_por_unidad
    con lo que ha tardado de verdad, dividido entre su trabajo y la concurrencia media que ha tenido."""

    def __init__(self, seg_por_unidad=0.8, alfa=0.2):
        self._lock = threading.Lock()
        self.en_curso = 0
        self.seg_por_unidad = seg_por_unidad
        self.alfa = alfa
        self._area = 0.0  # integral de en_curso en el tiempo, para la concurrencia media
        self._ultimo = time.perf_counter()

    def _avanzar(self):
        ahora = time.perf_counter()
        self._area += self.en_curso * (ahora - self._ultimo)
        self._ultimo = ahora
        return ahora

    @contextmanager
    def trabajo(self, unidades):
        # Con 0 unidades el resultado sale de la caché (o de un cálculo que ya cuenta otra petición): no ocupa la GPU
        gpu = 1 if unidades > 0 else 0
        with self._lock:
            inicio = self._avanzar()
            self.en_curso += gpu
            area_inicio = self._area
        ok = False
        try:
            yield
            ok = True
        finally:
            with self._lock:
                fin = self._avanzar()
                self.en_curso -= gpu
                duracion = fin - inicio
                if ok and unidades > 0 and duracion > 0:
                    concurrencia = max(1.0, (self._area - area_inicio) / duracion)
                    muestra = duracion / (unidades * concurrencia)
                    self.seg_por_unidad += self.alfa * (muestra - self.seg_por_unidad)

    def estado(self):
        with self._lock:
            return {"seg_por_unidad": round(self.seg_por_unidad, 3), "peticiones_en_curso": self.en_curso}
