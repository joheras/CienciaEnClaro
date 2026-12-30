"""Arranca app.py con OpenJev simulado (determinista por hash) y sugerencias simuladas. Uso: python servidor_simulado.py PUERTO"""
import sys, os, types, hashlib, time
raiz = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.dont_write_bytecode = True
os.chdir(raiz); sys.path.insert(0, raiz)
def _p(*a): return int(hashlib.md5(repr(a).encode()).hexdigest()[:8], 16) / 0xffffffff
class OpenJev:
    @classmethod
    def from_pretrained(cls, *a, **k): return cls()
    def decide(self, s, q): return self.decide_batch([(s, q)])[0]
    def decide_batch(self, items):
        time.sleep(float(os.environ.get("SIM_RETARDO", "0.2")))
        r = []
        for s, qs in items:
            out = []
            for q in qs:
                if q["type"] == "noul": out.append({"noul": _p(s, q["instructions"])})
                else:
                    v = {o: _p(s, q["instructions"], o) + 1e-6 for o in q["options"]}; t = sum(v.values())
                    out.append({"probabilities": {o: x / t for o, x in v.items()}})
            r.append(out)
        return r
m = types.ModuleType("openjev_decide"); m.OpenJev = OpenJev; sys.modules["openjev_decide"] = m
import app
if not os.environ.get("SIM_OLLAMA"):  # con SIM_OLLAMA=1 las sugerencias las genera Ollama de verdad
    app.obtenerSugerencia = lambda o, p, c: (o or "").replace(p, "SUGERENCIA") if p else "Sugerencia simulada. " + (o or "")
if __name__ == "__main__":
    import uvicorn; uvicorn.run(app.app, host="127.0.0.1", port=int(sys.argv[1]))
