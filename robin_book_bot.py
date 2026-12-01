"""Puente de Telegram para el descargador principal de Robin Book."""
import argparse
import importlib.util
import json
import os
import re
import sys
import time
import uuid
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen


class ErrorTelegram(RuntimeError):
    def __init__(self, codigo=None):
        self.codigo = codigo
        super().__init__(f"Telegram devolvió HTTP {codigo}." if codigo else "Sin respuesta válida de Telegram.")


class Telegram:
    def __init__(self, token):
        if not re.fullmatch(r"[0-9]+:[A-Za-z0-9_-]+", token):
            raise ValueError("Configura el token del bot en ROBIN_BOOK_BOT_TOKEN.")
        self.base = f"https://api.telegram.org/bot{token}/"

    def llamar(self, metodo, campos, archivo=None):
        if archivo is None:
            datos = urlencode(campos).encode()
            tipo = "application/x-www-form-urlencoded"
        else:
            if archivo.stat().st_size > 50_000_000:
                raise ValueError("El EPUB supera el límite de 50 MB.")
            limite = uuid.uuid4().hex
            datos = (
                f'--{limite}\r\nContent-Disposition: form-data; name="chat_id"\r\n\r\n'
                f'{campos["chat_id"]}\r\n'
                f'--{limite}\r\nContent-Disposition: form-data; name="document"; filename="{archivo.name}"\r\n'
                "Content-Type: application/epub+zip\r\n\r\n"
            ).encode() + archivo.read_bytes() + f"\r\n--{limite}--\r\n".encode()
            tipo = f"multipart/form-data; boundary={limite}"
        peticion = Request(self.base + metodo, data=datos, headers={"Content-Type": tipo})
        try:
            with urlopen(peticion, timeout=60) as respuesta:
                resultado = json.load(respuesta)
        except HTTPError as error:
            raise ErrorTelegram(error.code) from None
        except (URLError, OSError, ValueError):
            raise ErrorTelegram() from None
        if not resultado.get("ok"):
            raise ErrorTelegram(resultado.get("error_code"))
        return resultado["result"]


def cargar_descargador(ruta):
    spec = importlib.util.spec_from_file_location("robin_descargador", ruta)
    if spec is None or spec.loader is None:
        raise ValueError("Indica la ruta de descargar_epub.py con --descargador.")
    modulo = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(modulo)
    return modulo


def atender(api, descargador, mensaje, usuario, destino, resultados):
    chat = mensaje.get("chat", {})
    remitente = mensaje.get("from", {}).get("id")
    texto = mensaje.get("text", "").strip()
    if chat.get("type") != "private" or remitente != chat.get("id") or not texto:
        return
    chat_id = chat["id"]
    comando, _, argumento = texto.partition(" ")
    comando = comando.split("@", 1)[0].lower()

    def responder(texto):
        api.llamar("sendMessage", {"chat_id": chat_id, "text": texto})

    if usuario is None:
        if comando == "/start":
            responder(f"Tu ID de Telegram es {chat_id}.")
        return
    if chat_id != usuario:
        return
    if comando in {"/start", "/ayuda"}:
        responder("Escribe el título de un libro o el nombre del autor. "
                  "Cuando aparezca la lista, responde con el número de la edición autorizada.")
        return

    opciones = {str(n) for n in range(1, len(resultados) + 1)}
    if texto == "0" and resultados:
        resultados.clear()
        responder("Selección cancelada. Escribe otro título o autor.")
        return
    if texto in opciones or comando == "/elegir":
        numero = texto if texto in opciones else argumento.strip()
        if numero not in opciones:
            responder("Elige un número de la última lista o escribe un título o autor.")
            return
        argumento = resultados[int(numero) - 1][3]
    elif comando != "/epub":
        if texto.startswith("/") and comando != "/buscar":
            return
        consulta = argumento.strip() if comando == "/buscar" else texto
        if not consulta:
            responder("Escribe un título o el nombre del autor.")
            return
        resultados.clear()
        responder("Buscando el libro…")
        try:
            encontrados, incompleta = descargador.buscar(consulta)
        except Exception as error:
            print(f"Búsqueda fallida ({type(error).__name__}): {error}", file=sys.stderr, flush=True)
            responder("No se pudo completar la búsqueda. El diagnóstico está en PowerShell.")
            return
        if not encontrados:
            responder("No se pudo completar la búsqueda." if incompleta else "No encontré libros.")
            return
        resultados.extend(encontrados[:10])
        lista = "\n".join(f"{n}. {titulo[:180]} — {autor[:100]}"
                          for n, (_, titulo, autor, _) in enumerate(resultados, 1))
        responder(f"{lista}\n\nResponde con el número del resultado o con 0 para cancelar.")
        return

    try:
        fuente, libro = descargador.ficha(argumento.strip())
    except (argparse.ArgumentTypeError, ValueError):
        responder("Escribe un título o autor, o usa /epub con una URL de ficha válida.")
        return

    responder("Abriendo la ficha del libro.")
    try:
        try:
            epub = descargador.descargar(fuente, libro, destino)
        except FileExistsError as error:
            epub = Path(error.args[0])
            if epub.parent.resolve() != destino or epub.suffix != ".epub":
                raise
            descargador.validar(epub)
    except Exception as error:
        print(f"Descarga fallida ({type(error).__name__}): {error}", file=sys.stderr, flush=True)
        responder("La fuente no entregó un EPUB válido. El diagnóstico está en PowerShell.")
        return
    try:
        api.llamar("sendDocument", {"chat_id": chat_id}, archivo=epub)
    except (ErrorTelegram, ValueError):
        responder("El EPUB está guardado, pero Telegram no pudo enviarlo.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--destino", type=Path, default=Path.cwd() / "descargas")
    parser.add_argument("--descargador", type=Path, default=Path.cwd() / "descargar_epub.py",
                        help="Ruta del descargador principal.")
    parser.add_argument("--identificar", action="store_true", help="Responde a /start con el ID del usuario.")
    args = parser.parse_args()
    usuario = os.environ.get("ROBIN_BOOK_USUARIO", "")
    if not args.identificar and (not usuario.isdecimal() or int(usuario) <= 0):
        parser.error("Configura ROBIN_BOOK_USUARIO. Si necesitas tu ID, usa --identificar.")
    try:
        api = Telegram(os.environ.get("ROBIN_BOOK_BOT_TOKEN", ""))
        descargador = None if args.identificar else cargar_descargador(args.descargador.resolve())
        identidad = api.llamar("getMe", {})
    except (OSError, ErrorTelegram, ValueError) as error:
        parser.exit(1, f"No se pudo iniciar Robin Book. {error}\n")
    print(f"@{identidad['username']} conectado.", flush=True)
    offset = 0
    resultados = []
    try:
        while True:
            try:
                cambios = api.llamar("getUpdates", {"offset": offset, "timeout": 25, "allowed_updates": '["message"]'})
            except ErrorTelegram as error:
                if error.codigo in {401, 403, 404, 409}:
                    parser.exit(1, f"Se detuvo la recepción. {error}\n")
                print(f"{error} Reintentando en 5 segundos.", file=sys.stderr, flush=True)
                time.sleep(5)
                continue
            for cambio in cambios:
                offset = cambio["update_id"] + 1
                try:
                    atender(api, descargador, cambio.get("message", {}), None if args.identificar else int(usuario),
                            args.destino.resolve(), resultados)
                except ErrorTelegram as error:
                    print(error, file=sys.stderr, flush=True)
    except KeyboardInterrupt:
        print("Robin Book detenido.", flush=True)


if __name__ == "__main__":
    main()
