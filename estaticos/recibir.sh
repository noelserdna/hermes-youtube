#!/bin/bash
# Receptor de la copia en web de hermes-youtube (lado del servidor de estáticos). Lo único que puede ejecutar la clave
# de la máquina de Hermes: en authorized_keys va atado con command= y con la carpeta de destino como único argumento,
# fijado allí (la máquina no elige nada):
#
#   command="/ruta/recibir-hyt.sh /ruta/del/sitio/zona-privada/seo-youtube /ruta/temporal",restrict,from="IP de la máquina" ssh-ed25519 …
#
# La ruta temporal (opcional) es donde se prepara el sitio antes de cambiarlo de golpe: fuera de lo que se sirve y en el
# mismo disco que el destino. Sin ella, se usa la carpeta del destino.
# Entrada: un tar.gz por la entrada estándar. Solo deja pasar ficheros estáticos (html, css, js, json, svg, png, txt,
# woff2), sin nada oculto, sin enlaces y sin scripts de servidor (.node.js, .php, .py). Si algo no cuadra, no toca lo
# publicado. La carpeta de destino debe estar en una zona con inicio de sesión: este script no protege nada.
set -euo pipefail
[ -z "${SSH_ORIGINAL_COMMAND:-}" ] || { echo "orden no permitida" >&2; exit 1; }
DEST="${1:?falta la carpeta de destino (se fija en authorized_keys)}"
case "$DEST" in /*) ;; *) echo "el destino debe ser una ruta absoluta" >&2; exit 1 ;; esac
MAX=$((20 * 1024 * 1024))
umask 022
T="$(mktemp -d "${2:-$(dirname "$DEST")}/.hyt-web.XXXXXX")"
trap 'rm -rf "$T"' EXIT
head -c $((MAX + 1)) > "$T/in.tgz"
[ "$(wc -c < "$T/in.tgz")" -le "$MAX" ] || { echo "rechazado: más de 20 MB" >&2; exit 1; }
tar -tvzf "$T/in.tgz" > "$T/lista"
if grep -qv '^[-d]' "$T/lista"; then echo "rechazado: enlaces o ficheros especiales" >&2; exit 1; fi
tar -tzf "$T/in.tgz" | sed 's#^\./##' | grep -v '^$' > "$T/nombres"
RE='^[a-z0-9][a-z0-9_-]*(/[a-z0-9][a-z0-9_-]*)*(/|\.(html|css|js|json|svg|png|txt|woff2))$'
if grep -qvE "$RE" "$T/nombres"; then
  echo "rechazado: nombre o tipo de fichero no permitido:" >&2; grep -vE "$RE" "$T/nombres" | head -5 >&2; exit 1
fi
if grep -qE '\.node\.js$' "$T/nombres"; then echo "rechazado: script de servidor" >&2; exit 1; fi
mkdir "$T/n"
tar -xzf "$T/in.tgz" -C "$T/n" --no-same-owner --no-same-permissions
[ -z "$(find "$T/n" ! -type f ! -type d -print -quit)" ] || { echo "rechazado: enlaces tras extraer" >&2; exit 1; }
[ -f "$T/n/index.html" ] || { echo "rechazado: falta index.html" >&2; exit 1; }
chmod -R a+rX "$T/n"
mkdir -p "$(dirname "$DEST")"
[ ! -e "$DEST" ] || mv "$DEST" "$T/viejo"
mv "$T/n" "$DEST"
echo "publicado: $(find "$DEST" -type f | wc -l) ficheros"
