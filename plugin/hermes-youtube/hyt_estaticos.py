"""Copia en web, privada, de todo lo que se propone por correo: un índice por fecha y una página por puerta, igual
que el correo pero sin botones (en la web no se decide nada; se decide en el correo o en el panel).

La máquina genera el sitio en <home>/estaticos/sitio/ y lo manda por ssh, en un tar.gz por la entrada estándar, a un
receptor del servidor de estáticos (estaticos/recibir.sh) que lo deja en una zona con inicio de sesión del equipo. La
clave solo puede ejecutar ese receptor: no se le pasa ninguna orden. Se configura en estaticos.env (fuera del repo):

  HYT_ESTATICOS_DESTINO=usuario@servidor     sin esto, se genera pero no se publica
  HYT_ESTATICOS_URL=https://…/                opcional: la dirección del índice (se enseña en la CLI)
  HYT_ESTATICOS_CLAVE=…/estaticos.key         por defecto, junto a estaticos.env
  HYT_ESTATICOS_CONOCIDOS=…/estaticos.known_hosts

Cada página se guarda (instantánea) cuando se envía su correo, para que lo publicado sea lo que se propuso aunque el
encargo cambie después. Las puertas sin instantánea (de antes de esto) se reconstruyen una vez, y la página lo dice.

  hyt_estaticos.py generar      genera el sitio
  hyt_estaticos.py publicar     genera y publica si cambió
"""
from __future__ import annotations

import hashlib
import html
import io
import os
import re
import subprocess
import sys
import tarfile
import tempfile
import time
from pathlib import Path

AQUI = Path(__file__).resolve().parent


def _cargar(nombre: str):
    import importlib.util
    if nombre not in sys.modules:
        spec = importlib.util.spec_from_file_location(nombre, AQUI / f"{nombre}.py")
        mod = importlib.util.module_from_spec(spec)
        sys.modules[nombre] = mod
        spec.loader.exec_module(mod)
    return sys.modules[nombre]


B = _cargar("hyt_base")
E_ = html.escape
CADA_S = 300                       # como mucho, una publicación cada 5 minutos
ESTADOS = ("abierta", "decidida", "firmada")   # las reemplazadas no salen: su sustituta lleva lo mismo, corregido
PUBLICABLE = re.compile(r"^[a-z0-9][a-z0-9_-]*(/[a-z0-9][a-z0-9_-]*)*\.(html|css|js|json|svg|png|txt|woff2)$")
PIE_WEB = "Copia del correo, sin botones: en esta página no se decide nada. Para decidir, usa el correo o el panel."
VERBOS = {"acepto": ("Aprobada", "bien"), "algunas": ("Elegida", "bien"), "cambios": ("Pidió cambios", "ojo"),
          "rechazo": ("Rechazada", "mal")}
COLOR = {"bien": ("#e3f4e8", "#9fd3ae", "#0f5a2a"), "ojo": ("#fdf0d5", "#e6c27a", "#5c3906"),
         "mal": ("#fde4e4", "#e7a0a0", "#7a1010"), "nada": ("#eef1f4", "#c9d1da", "#33414f")}


def conf() -> dict:
    base = Path(os.environ.get("HYT_ESTATICOS_CONF") or Path.home() / ".config" / "hermes-youtube" / "estaticos.env")
    d = {"HYT_ESTATICOS_CLAVE": str(base.parent / "estaticos.key"),
         "HYT_ESTATICOS_CONOCIDOS": str(base.parent / "estaticos.known_hosts")}
    if base.exists():
        for l in base.read_text().splitlines():
            if "=" in l and not l.lstrip().startswith("#"):
                k, v = l.split("=", 1)
                d[k.strip()] = v.strip().strip('"')
    d.update({k: v for k, v in os.environ.items() if k.startswith("HYT_ESTATICOS_")})
    return d


def _dir() -> Path:
    d = B.home() / "estaticos"
    (d / "paginas").mkdir(parents=True, exist_ok=True)
    return d


# ── instantáneas ────────────────────────────────────────────────────────────────────────────────────────────────────
def instantanea(p: dict, reconstruida: bool = False) -> Path:
    """Guarda el correo de la puerta, sin botones, tal como se propone ahora."""
    HC = _cargar("hyt_correo")
    try:
        cuerpo = HC._componer(p, None, None)["html"]   # en la web, todo: sin el recorte que necesita Gmail
    except Exception as e:   # noqa: BLE001  una puerta vieja cuyo encargo ya no está: al menos el título y el texto
        cuerpo = HC._envolver(p.get("titulo", ""), HC._parrafos(str(p.get("texto") or f"(no se pudo componer: {e})")),
                              tipo=p.get("tipo", "aviso"), canal=p.get("canal", ""))
    cuerpo = cuerpo.replace(E_(HC.PIE), E_(PIE_WEB))
    f = _dir() / "paginas" / f"{p['id']}.html"
    f.write_text(("<!--reconstruida-->" if reconstruida else "") + cuerpo)
    (_dir() / "nuevas").touch()   # hay algo nuevo: se publica en la siguiente pasada, sin esperar CADA_S
    return f


def _instantanea_de(p: dict) -> tuple:
    f = _dir() / "paginas" / f"{p['id']}.html"
    if not f.exists():
        instantanea(p, reconstruida=p.get("estado") != "abierta")   # abierta: lo de ahora es lo que se envió
    t = f.read_text()
    return t.removeprefix("<!--reconstruida-->"), t.startswith("<!--reconstruida-->")


# ── el sitio ────────────────────────────────────────────────────────────────────────────────────────────────────────
def _estado(p: dict) -> tuple:
    """(texto, tono) del estado de la puerta."""
    if p.get("estado") == "abierta":
        return "Esperando decisión", "ojo"
    dec = p.get("decision") or {}
    nombre, tono = VERBOS.get(dec.get("verbo"), ("Decidida", "nada"))
    if p.get("tipo") == "elegir-version" and dec.get("verbo") == "algunas" and dec.get("texto"):
        nombre = f"Elegida la versión {str(dec['texto']).strip()[:3]}"
    if p.get("estado") == "decidida":
        nombre += " (aún se puede deshacer)"
    return nombre, tono


def _chip(t: str, tono: str) -> str:
    fondo, borde, color = COLOR[tono]
    return (f"<span class='chip' style='background:{fondo};border-color:{borde};color:{color}'>{E_(t)}</span>")


def _fecha(ts: str) -> tuple:
    """('2026-11-27', '10:39') en hora local, desde una marca UTC."""
    try:
        t = time.mktime(time.strptime(ts[:19], "%Y-%m-%dT%H:%M:%S")) - time.timezone
        loc = time.localtime(t)
        return time.strftime("%Y-%m-%d", loc), time.strftime("%H:%M", loc)
    except (ValueError, TypeError):
        return (ts or "")[:10], (ts or "")[11:16]


MESES = "enero febrero marzo abril mayo junio julio agosto septiembre octubre noviembre diciembre".split()
DIAS = "lunes martes miércoles jueves viernes sábado domingo".split()


def _dia(iso: str) -> str:
    try:
        t = time.strptime(iso, "%Y-%m-%d")
        return f"{DIAS[t.tm_wday].capitalize()}, {t.tm_mday} de {MESES[t.tm_mon - 1]} de {t.tm_year}"
    except ValueError:
        return iso


ESTILO = """
:root{--bg:#eef1f4;--papel:#fff;--tinta:#18222d;--tenue:#5a6776;--linea:#d3dae2;--acento:#1e3a8a}
@media (prefers-color-scheme:dark){:root{--bg:#10161d;--papel:#18212b;--tinta:#e5ebf1;--tenue:#9ba8b5;--linea:#2b3947;--acento:#8fb0ff}}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--tinta);font:16px/1.5 -apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,Helvetica,Arial,sans-serif;padding:20px 16px 48px}
.caja{max-width:1100px;margin:0 auto}
h1{font-size:clamp(1.5rem,4vw,2.1rem);line-height:1.15;margin:0 0 4px}
.sub{color:var(--tenue);margin:0 0 20px}
h2{font-size:1.05rem;margin:28px 0 10px;padding-bottom:6px;border-bottom:2px solid var(--linea)}
a.fila{display:flex;gap:12px;align-items:flex-start;background:var(--papel);border:1px solid var(--linea);border-radius:12px;padding:12px 14px;margin:0 0 8px;color:inherit;text-decoration:none}
a.fila:hover,a.fila:focus-visible{border-color:var(--acento);outline:none}
.hora{font-variant-numeric:tabular-nums;color:var(--tenue);min-width:3.2em;padding-top:2px}
.icono{font-size:1.3rem;line-height:1.2}
.que{min-width:0;flex:1}
.titulo{font-weight:700;overflow-wrap:anywhere}
.meta{color:var(--tenue);font-size:.9rem}
.chip{display:inline-block;border:1px solid;border-radius:999px;padding:1px 9px;font-size:.82rem;font-weight:700;margin:4px 6px 0 0}
.filtros{display:flex;flex-wrap:wrap;gap:6px;margin:0 0 8px}
.filtros button{font:inherit;font-size:.9rem;border:1px solid var(--linea);background:var(--papel);color:var(--tinta);border-radius:999px;padding:5px 12px;cursor:pointer}
.filtros button[aria-pressed=true]{background:var(--acento);border-color:var(--acento);color:var(--papel)}
.volver{display:inline-block;margin:0 0 14px;color:var(--acento);font-weight:700;text-decoration:none}
.estado{margin:0 0 12px;border:2px solid;border-radius:12px;padding:10px 14px;font-weight:700}
.nota{margin:0 0 12px;color:var(--tenue);font-size:.9rem}
.vacio{color:var(--tenue)}
html{scroll-padding-top:16px;scroll-behavior:smooth}
.marco{max-width:1100px;margin:0 auto}
.marco.con-menu{max-width:1400px;display:grid;grid-template-columns:250px minmax(0,1fr);gap:28px;align-items:start}
main{min-width:0}
main h1{margin:0 0 12px}
.menu{position:sticky;top:16px;max-height:calc(100vh - 32px);overflow:auto;background:var(--papel);border:1px solid var(--linea);border-radius:12px;padding:10px 8px}
.menu a{display:block;color:var(--tinta);text-decoration:none;border-radius:8px;padding:5px 10px;font-size:.92rem;line-height:1.3}
.menu a.n1{font-weight:700;margin-top:4px}
.menu a.n2{padding-left:24px;color:var(--tenue);font-size:.86rem}
.menu a:hover{background:var(--bg)}
.menu a[aria-current=true]{background:var(--acento);color:var(--papel)}
@media (max-width:900px){
 .marco.con-menu{display:block}
 .menu{top:0;z-index:2;display:flex;gap:4px;overflow-x:auto;max-height:none;margin:0 -16px 14px;border-radius:0;border-width:0 0 1px;padding:8px 12px;white-space:nowrap}
 .menu a{margin:0;flex:none}
 .menu a.n2{display:none}
 html{scroll-padding-top:64px}
}
"""


def _pagina(titulo: str, cuerpo: str, guion: str = "") -> str:
    return ("<!doctype html><html lang='es'><head><meta charset='utf-8'>"
            "<meta name='viewport' content='width=device-width,initial-scale=1'><meta name='robots' content='noindex,nofollow'>"
            f"<title>{E_(titulo)}</title><style>{ESTILO}</style></head><body>{cuerpo}{guion}</body></html>")


SECCION = re.compile(r"<div style='font-size:18px;font-weight:800;color:[^']*;margin:26px 0 10px;padding-bottom:6px;"
                     r"border-bottom:2px solid[^']*'>(.*?)</div>"   # Doc.titulo
                     r"|<td style='font-size:17px;font-weight:800;color:[^']*'>(.*?)</td>", re.S)   # el nombre de un bloque del guion


def _con_menu(correo: str) -> tuple:
    """(correo con un id en cada sección y en cada bloque del guion, menú [(nivel, id, texto)])."""
    menu = []

    def poner(m):
        n = len(menu) + 1
        if m.group(1) is not None:
            menu.append((1, f"s{n}", re.sub(r"<[^>]+>", "", m.group(1)).strip()))
        else:
            menu.append((2, f"s{n}", re.sub(r"<[^>]+>", "", m.group(2)).replace("★", "").strip()))
        return m.group(0).replace("<div ", f"<div id='s{n}' ", 1).replace("<td ", f"<td id='s{n}' ", 1)
    return SECCION.sub(poner, correo), menu


def _pagina_puerta(p: dict, correo: str, reconstruida: bool) -> str:
    texto, tono = _estado(p)
    fondo, borde, color = COLOR[tono]
    dec = p.get("decision") or {}
    detalle = f": «{str(dec['texto']).strip()[:300]}»" if dec.get("texto") and p.get("tipo") != "elegir-version" else ""
    dia, hora = _fecha(p.get("creada", ""))
    v = video(p)
    correo = correo.replace("max-width:640px", "max-width:none")   # en la web, todo el ancho de la columna
    correo, menu = _con_menu(correo)
    enlaces = "".join(f"<a href='#{i}' class='n{nivel}'>{texto_}</a>" for nivel, i, texto_ in menu)   # el texto ya viene escapado
    nav = (f"<nav class='menu' aria-label='Secciones'><a href='#arriba' class='n1'>Resumen</a>{enlaces}</nav>" if menu else "")
    cabeza = (f"<a class='volver' href='../index.html'>← Todas las propuestas</a>"
              + (f"<h1>{E_(v)}</h1>" if v else "")
              + f"<div class='estado' style='background:{fondo};border-color:{borde};color:{color}'>{E_(texto + detalle)}</div>"
              f"<p class='nota'>Propuesta del {E_(_dia(dia).lower())} a las {E_(hora)}."
              + (" Reconstruida al publicarla: el correo original no se guardó y puede reflejar cambios posteriores." if reconstruida else "")
              + "</p>")
    cuerpo = (f"<div class='marco{' con-menu' if nav else ''}' id='arriba'>{nav}<main>{cabeza}{correo}</main></div>")
    guion = ("<script>(()=>{const as=[...document.querySelectorAll('.menu a')];if(!as.length)return;"
             "const obj=as.map(a=>document.getElementById(a.hash.slice(1))).filter(Boolean);"
             "const marcar=()=>{let k=0;obj.forEach((o,i)=>{if(o.getBoundingClientRect().top<120)k=i});"
             "as.forEach(a=>a.removeAttribute('aria-current'));const a=as.find(x=>x.hash==='#'+obj[k].id);"
             "if(a){a.setAttribute('aria-current','true');a.scrollIntoView({block:'nearest',inline:'nearest'})}};"
             "addEventListener('scroll',marcar,{passive:true});marcar()})();</script>")
    return _pagina(v or p.get("titulo", "Propuesta"), cuerpo, guion)


def video(p: dict) -> str:
    """El título del vídeo del que trata la puerta (el elegido o, antes, el tema); vacío si no trata de uno."""
    if not p.get("encargo"):
        return ""
    try:
        E = _cargar("hyt_encargos")
        enc = E.leer(p["canal"], p["encargo"])
        t = _cargar("hyt_videos")._titulo(p["canal"], enc)
        return "" if t == enc.get("id") else str(t)
    except Exception:   # noqa: BLE001
        return ""


def _version(p: dict) -> str:
    v = _cargar("hyt_correo").version_de(p)
    if not v:
        return ""
    return _chip(v, "nada") if "Versión A" in v or "material" in v else (
        f"<span class='chip' style='background:#f5e3f7;border-color:#d9a6df;color:#6b1173'>{E_(v)}</span>")


def _ronda(p: dict) -> str:
    return f"ronda {p['ronda']}" if p.get("ronda") else ""


def guion_aprobado(p: dict) -> bool:
    """La puerta con la que se dio el guion por bueno: la revisión final, aprobada y firmada (una por vídeo)."""
    return (p.get("tipo") == "revision-final" and p.get("estado") == "firmada"
            and (p.get("decision") or {}).get("verbo") == "acepto")


def _indice(filas: list) -> str:
    HC = _cargar("hyt_correo")
    PU = _cargar("hyt_puertas")
    por_dia: dict = {}
    for p in filas:
        por_dia.setdefault(_fecha(p.get("creada", ""))[0], []).append(p)
    tipos = sorted({p["tipo"] for p in filas})
    partes = [f"<div class='caja'><h1>Propuestas de YouTube</h1>"
              f"<p class='sub'>Todo lo que el sistema ha propuesto por correo, del más reciente al más antiguo. "
              f"Cada página es el correo sin botones. Actualizado: {E_(' '.join(_fecha(B.ahora())))}.</p>",
              "<div class='filtros' role='group' aria-label='Filtrar'><button type='button' data-f='' aria-pressed='true'>Todo</button>"
              "<button type='button' data-f='abierta' aria-pressed='false'>Esperando decisión</button>"
              f"<button type='button' data-f='aprobado' aria-pressed='false'>✅ Guiones aprobados ({sum(1 for p in filas if guion_aprobado(p))})</button>"
              + "".join(f"<button type='button' data-f='{E_(t)}' aria-pressed='false'>{E_(HC.TIPOS.get(t, (t,))[0])}</button>" for t in tipos)
              + "</div>"]
    if not filas:
        partes.append("<p class='vacio'>Aún no hay propuestas.</p>")
    for dia in sorted(por_dia, reverse=True):
        partes.append(f"<section><h2>{E_(_dia(dia))}</h2>")
        for p in sorted(por_dia[dia], key=lambda x: x.get("creada", ""), reverse=True):
            texto, tono = _estado(p)
            canal = HC._nombre_canal(p.get("canal", ""))
            partes.append(
                f"<a class='fila' href='p/{p['id']}.html' data-tipo='{E_(p['tipo'])}' data-estado='{E_(p.get('estado', ''))}'"
                f" data-guion='{'aprobado' if guion_aprobado(p) else ''}'>"
                f"<span class='hora'>{E_(_fecha(p.get('creada', ''))[1])}</span>"
                f"<span class='icono' aria-hidden='true'>{E_(PU.EMOJI.get(p['tipo'], '🚪'))}</span>"
                f"<span class='que'><span class='titulo'>{E_(video(p) or p.get('titulo', ''))}</span><br>"
                f"<span class='meta'>{E_(' · '.join(x for x in (HC.TIPOS.get(p['tipo'], ('Puerta',))[0], canal, _ronda(p)) if x))}</span><br>"
                f"{_chip(texto, tono)}{_version(p)}{_chip('✅ Guion aprobado: listo para grabar', 'bien') if guion_aprobado(p) else ''}</span></a>")
        partes.append("</section>")
    partes.append("</div>")
    guion = ("<script>document.querySelectorAll('.filtros button').forEach(b=>b.onclick=()=>{const f=b.dataset.f;"
             "document.querySelectorAll('.filtros button').forEach(x=>x.setAttribute('aria-pressed',String(x===b)));"
             "document.querySelectorAll('a.fila').forEach(a=>{a.hidden=!!f&&a.dataset.tipo!==f&&a.dataset.estado!==f&&a.dataset.guion!==f});"
             "document.querySelectorAll('section').forEach(s=>{s.hidden=![...s.querySelectorAll('a.fila')].some(a=>!a.hidden)})});</script>")
    return _pagina("Propuestas de YouTube", "".join(partes), guion)


def en_web(slug: str) -> bool:
    """Un canal sale en la web salvo que su configuración diga web: false (un canal de pruebas)."""
    try:
        return _cargar("hyt_canales").leer(slug).get("web", True) is not False
    except Exception:   # noqa: BLE001
        return True


def generar() -> Path:
    """Rehace el sitio entero en <home>/estaticos/sitio/ (las páginas salen de las instantáneas). Devuelve la carpeta."""
    PU = _cargar("hyt_puertas")
    sitio = _dir() / "sitio"
    nuevo = _dir() / "sitio.nuevo"
    if nuevo.exists():
        _borrar(nuevo)
    (nuevo / "p").mkdir(parents=True)
    filas = [p for p in PU.puertas(ESTADOS) if re.fullmatch(r"[a-z0-9][a-z0-9_-]*", p.get("id", "")) and en_web(p.get("canal", ""))]
    for p in filas:
        correo, reconstruida = _instantanea_de(p)
        (nuevo / "p" / f"{p['id']}.html").write_text(_pagina_puerta(p, correo, reconstruida))
    (nuevo / "index.html").write_text(_indice(filas))
    if sitio.exists():
        _borrar(sitio)
    nuevo.rename(sitio)
    return sitio


def _borrar(d: Path) -> None:
    import shutil
    shutil.rmtree(d, ignore_errors=True)


def ficheros(sitio: Path) -> list:
    return sorted(str(f.relative_to(sitio)) for f in sitio.rglob("*") if f.is_file() and PUBLICABLE.match(str(f.relative_to(sitio))))


def huella(sitio: Path, lista: list) -> str:
    """Sin la línea de «Actualizado», que cambia en cada pasada."""
    h = hashlib.sha256()
    for f in lista:
        t = (sitio / f).read_bytes()
        if f == "index.html":
            t = re.sub(rb"Actualizado: [^<]*", b"", t)
        h.update(f.encode() + b"\0" + t + b"\0")
    return h.hexdigest()


def _empaquetar(sitio: Path, lista: list) -> bytes:
    b = io.BytesIO()
    with tarfile.open(fileobj=b, mode="w:gz") as tar:
        dirs = sorted({str(Path(f).parent) for f in lista if "/" in f})
        for d in dirs:
            i = tarfile.TarInfo(d)
            i.type, i.mode, i.mtime = tarfile.DIRTYPE, 0o755, int(time.time())
            tar.addfile(i)
        for f in lista:
            datos = (sitio / f).read_bytes()
            i = tarfile.TarInfo(f)
            i.size, i.mode, i.mtime = len(datos), 0o644, int(time.time())
            tar.addfile(i, io.BytesIO(datos))
    return b.getvalue()


def enviar_ssh(c: dict, paquete: bytes) -> dict:
    """Manda el paquete al receptor. La clave solo puede ejecutar el receptor del servidor: no se le pasa ninguna orden."""
    clave = Path(c["HYT_ESTATICOS_CLAVE"]).expanduser()
    if not clave.exists():
        return {"ok": False, "motivo": "falta la clave del servidor de estáticos"}
    with tempfile.TemporaryDirectory() as tmp:
        k = Path(tmp) / "k"   # copia con permisos 600: ssh no usa una clave que otros puedan leer
        k.write_bytes(clave.read_bytes())
        k.chmod(0o600)
        r = subprocess.run(["ssh", "-T", "-F", "/dev/null", "-i", str(k), "-o", "IdentitiesOnly=yes", "-o", "BatchMode=yes",
                            "-o", "StrictHostKeyChecking=yes", "-o", f"UserKnownHostsFile={Path(c['HYT_ESTATICOS_CONOCIDOS']).expanduser()}",
                            "-o", "GlobalKnownHostsFile=/dev/null", "-o", "ConnectTimeout=20", c["HYT_ESTATICOS_DESTINO"]],
                           input=paquete, capture_output=True, timeout=120)
    if r.returncode != 0:
        ultima = (r.stderr.decode("utf-8", "replace").strip().splitlines() or [""])[-1]
        ultima = re.sub(r"\S+@\S+|\b\d{1,3}(\.\d{1,3}){3}\b", "el servidor", ultima)   # el motivo no lleva la dirección
        return {"ok": False, "motivo": f"ssh ({r.returncode}): {ultima[:200]}"}
    return {"ok": True, "respuesta": r.stdout.decode("utf-8", "replace").strip()[:200]}


def publicar(forzar: bool = False, enviar=None) -> dict:
    """Genera el sitio y lo publica si cambió. {estado: publicado|sin-cambios|sin-destino|espera|fallo, …}"""
    c = conf()
    f_estado = _dir() / "estado.json"
    previo = B.leer(f_estado, {}) or {}
    if not c.get("HYT_ESTATICOS_DESTINO") and not forzar:   # sin configurar, el bucle no hace nada
        return {"estado": "sin-destino"}
    nuevas = _dir() / "nuevas"
    if not forzar and not nuevas.exists() and time.time() - float(previo.get("intento") or 0) < CADA_S:
        return {**previo, "estado": "espera"}
    sitio = generar()
    lista = ficheros(sitio)
    h = huella(sitio, lista)
    if not c.get("HYT_ESTATICOS_DESTINO"):
        return {"estado": "sin-destino", "sitio": str(sitio), "ficheros": len(lista)}
    if previo.get("huella") == h and not forzar:
        nuevas.unlink(missing_ok=True)
        B.escribir(f_estado, {**previo, "intento": time.time()})
        return {**previo, "estado": "sin-cambios"}
    r = (enviar or enviar_ssh)(c, _empaquetar(sitio, lista))
    if not r.get("ok"):
        B.escribir(f_estado, {**previo, "intento": time.time(), "error": r.get("motivo")})
        return {"estado": "fallo", "motivo": r.get("motivo")}
    nuevas.unlink(missing_ok=True)
    nuevo = {"huella": h, "cuando": B.ahora(), "intento": time.time(), "ficheros": len(lista), "respuesta": r.get("respuesta", "")}
    B.escribir(f_estado, nuevo)
    return {**nuevo, "estado": "publicado", "url": c.get("HYT_ESTATICOS_URL", "")}


def ciclo() -> dict:
    """Lo llama el bucle cada minuto: publica como mucho cada CADA_S segundos y solo si algo cambió."""
    return publicar()


def main(argv=None) -> int:
    a = list(sys.argv[1:] if argv is None else argv)
    if a[:1] == ["generar"]:
        s = generar()
        print(f"generado: {len(ficheros(s))} ficheros en {s}")
    elif a[:1] == ["publicar"]:
        r = publicar(forzar=True)
        print(r.get("estado"), "·", r.get("motivo") or r.get("respuesta") or r.get("url") or r.get("sitio") or "")
        return 0 if r.get("estado") in ("publicado", "sin-cambios", "sin-destino") else 1
    else:
        print(__doc__)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
