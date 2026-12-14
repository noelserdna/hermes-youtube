#!/usr/bin/env bash
# Copia en web de las propuestas (hyt_estaticos.py y estaticos/recibir.sh), sin red: el índice por fecha con su estado,
# una página por puerta igual que el correo pero sin botones ni códigos, la instantánea al enviar, publicar solo si
# cambió y el receptor que solo deja pasar ficheros estáticos.
set -uo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
T=$(mktemp -d); trap 'rm -rf "$T" 2>/dev/null' EXIT
export HYT_SIN_PASOS=1 HERMES_YT_HOME="$T/home" HOME="$T/casa" FALSO_LLAMADAS="$T/llamadas" FALSO_TABLEROS="$T/tableros"
export HERMES_BIN="$ROOT/tests/dobles/hermes" HYT_EJECUTORES="$ROOT/tests/dobles" HYT_SIN_SCOPE=1
export HYT_CORREO_URL="file://$T/buzon" HYT_CORREO_SECRETO=x HYT_CORREO_BUZON=buzon@x.dev HYT_CORREO_CONF="$T/no-existe.env"
export HYT_ESTATICOS_CONF="$T/no-existe-web.env" HERMES_YT_DESHACER_S=0
mkdir -p "$T/buzon" "$HOME"
fail=0; ok() { echo "ok   $1"; }; bad() { echo "FAIL $1"; fail=1; }
P="$ROOT/plugin/hermes-youtube"; export P T
python3 "$P/hyt_canales.py" alta demo "Cocina Clara" "Pepa Ejemplo" >/dev/null
python3 "$P/hyt_canales.py" config demo personas '{"marta":{"nombre":"Marta","correo":"marta@ejemplo.com","roles":["marketing"]}}' >/dev/null
jq -n --arg u "$(id -un)" '{admin: {nombre: "Admin", medios: {local: $u}, canales: ["*"]}}' > "$HERMES_YT_HOME/aprobadores.json"
caso() { python3 - <<PY && ok "$1" || bad "$1"
import io, json, os, sys, tarfile, time
from pathlib import Path
sys.path.insert(0, os.environ["P"])
import hyt_base as B, hyt_puertas as PU, hyt_correo as HC, hyt_estaticos as W
T = Path(os.environ["T"])
$2
PY
}
caso "sin configurar, el bucle no genera ni publica nada" '
assert W.ciclo()["estado"] == "sin-destino"
assert not (B.home() / "estaticos" / "sitio").exists()'
caso "al enviar una puerta se guarda su instantánea sin botones; el índice la lista con su estado" '
g = PU.abrir("demo", None, "decision", "Arroz con costra: ¿lo grabamos?", "Propuesta de prueba con <etiquetas>", "nada")["id"]
assert HC.enviar_puertas() == 1
snap = (B.home() / "estaticos" / "paginas" / f"{g}.html").read_text()
codigos = PU.leer(g)["correo"]["codigos"]
assert codigos and not any(c in snap for c in codigos.values()), "la web no lleva códigos"
assert "mailto:" not in snap and W.PIE_WEB in snap and "&lt;etiquetas&gt;" in snap
s = W.generar()
idx = (s / "index.html").read_text()
assert "Arroz con costra" in idx and "Esperando decisión" in idx and f"p/{g}.html" in idx
pag = (s / "p" / f"{g}.html").read_text()
assert "Esperando decisión" in pag and "../index.html" in pag and "Reconstruida" not in pag and "mailto:" not in pag'
caso "filtro de guiones aprobados: solo la revisión final aprobada y firmada, con su chip y su cuenta en el botón" '
g = PU.abrir("demo", None, "revision-final", "Arroz meloso: revisión final", "El guion para grabar", "nada")["id"]
otra = PU.abrir("demo", None, "revision-final", "Arroz negro: revisión final", "Otro guion", "nada")["id"]
HC.enviar_puertas()
for x, verbo in ((g, "acepto"), (otra, "cambios")):
    p = PU.leer(x); p.update(estado="firmada", decision={"verbo": verbo, "texto": "", "actor": {"persona": "pepa"}}); B.escribir(PU.indice(x), p)
assert W.guion_aprobado(PU.leer(g)) and not W.guion_aprobado(PU.leer(otra))
idx = (W.generar() / "index.html").read_text()
import re
filas = dict(re.findall(r"href=.p/([^.]+)\.html. [^>]*data-guion=.(\w*).", idx))
assert filas[g] == "aprobado" and filas[otra] == "" and sum(1 for k in filas.values() if k) == 1, filas
assert "Guiones aprobados (1)" in idx and "Guion aprobado: listo para grabar" in idx and "a.dataset.guion!==f" in idx
for x in (g, otra):
    p = PU.leer(x); p["estado"] = "caducada"; B.escribir(PU.indice(x), p)   # los demás casos no las ven
'
caso "decidida: el estado cambia en el índice y en la página, con lo que se pidió" '
g = PU.puertas(("abierta",))[0]["id"]
PU.decidir(g, "cambios", "más corto el arranque", "admin", "local", os.environ.get("USER", ""))
s = W.generar()
pag = (s / "p" / f"{g}.html").read_text()
assert "Pidió cambios" in pag and "más corto el arranque" in pag, pag[:600]
assert "Pidió cambios" in (s / "index.html").read_text()'
caso "una puerta decidida sin instantánea se reconstruye y la página lo dice; las reemplazadas no salen" '
g = PU.abrir("demo", None, "decision", "Guiso viejo", "texto", "nada")["id"]
PU.decidir(g, "rechazo", "no encaja", "admin", "local", os.environ.get("USER", ""))
g2 = PU.abrir("demo", None, "decision", "Puerta sustituida", "texto", "nada")["id"]
PU.reemplazar(g2, "corregido")
s = W.generar()
assert "Reconstruida" in (s / "p" / f"{g}.html").read_text()
assert not (s / "p" / f"{g2}.html").exists()
assert all(W.PUBLICABLE.match(f) for f in W.ficheros(s)) and "index.html" in W.ficheros(s)'
caso "un canal con web: false (de pruebas) no sale en la web" '
import hyt_canales as C
C.alta("pruebas", "Canal de pruebas", "Nadie")
C.config("pruebas", "web", False)
g = PU.abrir("pruebas", None, "decision", "Propuesta de prueba secreta", "texto", "nada")["id"]
s = W.generar()
assert "Propuesta de prueba secreta" not in (s / "index.html").read_text() and not (s / "p" / f"{g}.html").exists()
try: C.config("pruebas", "web", "no"); assert False
except Exception: pass'
caso "publicar: manda un tar.gz con solo ficheros publicables; si nada cambió no vuelve a mandar; un fallo no marca publicado" '
os.environ["HYT_ESTATICOS_DESTINO"] = "web@servidor"
llegado = []
def falso(c, paquete):
    with tarfile.open(fileobj=io.BytesIO(paquete), mode="r:gz") as t:
        llegado.append([m.name for m in t.getmembers() if m.isfile()])
    return {"ok": True, "respuesta": "publicado"}
r = W.publicar(forzar=True, enviar=falso)
assert r["estado"] == "publicado" and "index.html" in llegado[0] and all(W.PUBLICABLE.match(n) for n in llegado[0]), r
assert W.publicar(enviar=falso)["estado"] == "espera"
W.CADA_S = 0
assert W.publicar(enviar=falso)["estado"] == "sin-cambios" and len(llegado) == 1
PU.abrir("demo", None, "decision", "Nueva propuesta", "texto", "nada")
r = W.publicar(enviar=lambda c, p: {"ok": False, "motivo": "ssh (255): sin conexión"})
assert r["estado"] == "fallo" and W.publicar(enviar=falso)["estado"] == "publicado" and len(llegado) == 2'
# Receptor: lo que acepta y lo que rechaza, sin tocar lo publicado.
R="$ROOT/estaticos/recibir.sh"; D="$T/srv/zona/seo-youtube"; mkdir -p "$T/srv/zona" "$T/pk/ok/p" "$T/pk/malo"
echo '<p>hola</p>' > "$T/pk/ok/index.html"; echo x > "$T/pk/ok/p/g1.html"
if (cd "$T/pk/ok" && tar -czf - index.html p) | bash "$R" "$D" >/dev/null 2>&1 && [ -f "$D/p/g1.html" ]; then ok "receptor: publica un sitio estático"; else bad "receptor: publica un sitio estático"; fi
echo '<?php' > "$T/pk/malo/index.php"; echo x > "$T/pk/malo/index.html"
if (cd "$T/pk/malo" && tar -czf - index.html index.php) | bash "$R" "$D" >/dev/null 2>&1; then bad "receptor: rechaza un .php"; else [ -f "$D/p/g1.html" ] && ok "receptor: rechaza un .php y no toca lo publicado" || bad "receptor: lo publicado sigue"; fi
if echo x | SSH_ORIGINAL_COMMAND="rm -rf /" bash "$R" "$D" >/dev/null 2>&1; then bad "receptor: no acepta órdenes"; else ok "receptor: no acepta órdenes del cliente"; fi
exit $fail
