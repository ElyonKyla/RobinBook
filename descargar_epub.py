"""Descarga un EPUB desde una ficha de Epublibre, Lectulandia o Project Gutenberg."""

import argparse
import asyncio
import os
import re
import shutil
import sys
import tempfile
import zipfile
from html.parser import HTMLParser
from pathlib import Path
from unicodedata import combining, normalize
from urllib.error import URLError
from urllib.parse import parse_qs, quote_plus, urljoin, urlsplit
from urllib.request import HTTPRedirectHandler, build_opener
from xml.etree import ElementTree


LECTULANDIA = {"ww3.lectulandia.com"}
ANTUPLOAD = {"www.antupload.com", "antupload.com"}


def ficha(url):
    try:
        p = urlsplit(url)
    except ValueError:
        p = None
    if p and p.scheme == "https":
        if p.netloc == "epublibre.xyz":
            m = re.fullmatch(r"/ebook/([0-9]+)/[\w-]+/?", p.path)
            if m:
                return "epublibre", m.group(1)
        if p.netloc in LECTULANDIA:
            m = re.fullmatch(r"/book/([a-z0-9][a-z0-9-]*)/?", p.path)
            if m:
                return "lectulandia", m.group(1)
        if p.netloc in {"www.gutenberg.org", "gutenberg.org"}:
            m = re.fullmatch(r"/ebooks/([0-9]+)/?", p.path)
            if m:
                return "gutenberg", m.group(1)
    raise argparse.ArgumentTypeError(
        "Introduce una ficha https://epublibre.xyz/ebook/ID/titulo "
        "o https://ww3.lectulandia.com/book/titulo/ "
        "o https://www.gutenberg.org/ebooks/ID"
    )


def es_destino(url, libro):
    p = urlsplit(url)
    q = parse_qs(p.query)
    return (p.scheme in {"http", "https"} and p.netloc == "demagnetize.link"
            and q.get("extid") == [libro] and q.get("format") == ["epub"]
            and any(v.startswith("magnet:?") for v in q.get("magnet", [])))


def validar(ruta):
    try:
        with zipfile.ZipFile(ruta) as z:
            tipo = z.getinfo("mimetype")
            if (tipo.file_size != len(b"application/epub+zip")
                    or z.read(tipo) != b"application/epub+zip"):
                raise ValueError("El tipo de archivo interno no es application/epub+zip.")
            with z.open("META-INF/container.xml") as archivo:
                contenedor = ElementTree.parse(archivo).getroot()
            ns = "{urn:oasis:names:tc:opendocument:xmlns:container}"
            paquetes = contenedor.findall(f"{ns}rootfiles/{ns}rootfile")
            if contenedor.tag != f"{ns}container" or not paquetes:
                raise ValueError("El contenedor del EPUB no declara el paquete del libro.")
            for paquete in paquetes:
                with z.open(paquete.attrib["full-path"]) as archivo:
                    opf = ElementTree.parse(archivo).getroot()
                if opf.tag != "{http://www.idpf.org/2007/opf}package":
                    raise ValueError("El paquete del libro no es un documento OPF.")
            corrupto = z.testzip()
            if corrupto is not None:
                raise ValueError("El EPUB contiene una entrada ZIP dañada.")
    except (KeyError, zipfile.BadZipFile, ElementTree.ParseError) as e:
        raise ValueError("El archivo recibido no tiene la estructura interna de un EPUB.") from e


class RedireccionGutenberg(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        p = urlsplit(newurl)
        if p.scheme != "https" or p.netloc not in {"www.gutenberg.org", "gutenberg.org"}:
            raise URLError("Project Gutenberg ha redirigido fuera de su dominio HTTPS.")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def descargar_gutenberg(libro, parcial):
    url = f"https://www.gutenberg.org/cache/epub/{libro}/pg{libro}-images-3.epub"
    cliente = build_opener(RedireccionGutenberg())
    with cliente.open(url, timeout=30) as respuesta, parcial.open("wb") as archivo:
        shutil.copyfileobj(respuesta, archivo)


def pide_comando(texto):
    return bool(re.search(
        r"\bwin(?:dows)?\s*(?:\+|and|y)\s*r\b"
        r"|\b(?:paste|pega(?:r|d)?)\b.{0,100}\b(?:command|comando|powershell|terminal)\b"
        r"|\b(?:powershell|terminal)\b.{0,100}\b(?:paste|pega(?:r|d)?)\b",
        " ".join(texto.lower().split()),
    ))


def sitio_permitido(url):
    p = urlsplit(url)
    return p.scheme in {"https", "http"} and p.netloc in {"epublibre.xyz", "demagnetize.link"}


class ConexionEpublibreReiniciada(RuntimeError):
    pass


async def descargar_epublibre(libro, parcial, playwright, ejecutable=None):
    from playwright.async_api import Error as ErrorPlaywright

    async with playwright as pw:
        navegador = await pw.chromium.launch(
            headless=True,
            channel="chromium" if ejecutable is None else None,
            executable_path=ejecutable,
            args=["--disable-extensions"],
        )
        try:
            contexto = await navegador.new_context(accept_downloads=True, service_workers="block")
            recibido = asyncio.get_running_loop().create_future()
            bloqueo = None
            destino_visto = False

            async def filtrar(ruta):
                if sitio_permitido(ruta.request.url):
                    await ruta.continue_()
                else:
                    await ruta.abort()

            def al_descargar(d):
                if (not recibido.done() and es_destino(d.page.url, libro)
                        and sitio_permitido(d.url) and urlsplit(d.url).netloc == "demagnetize.link"):
                    recibido.set_result(d)

            def al_responder(respuesta):
                nonlocal bloqueo
                if (respuesta.request.is_navigation_request()
                        and respuesta.headers.get("cf-mitigated") == "challenge"):
                    bloqueo = "El servidor ha devuelto una verificación de Cloudflare."

            def observar(pagina):
                pagina.on("download", al_descargar)

            await contexto.route("**/*", filtrar)
            contexto.on("response", al_responder)
            contexto.on("page", observar)
            pagina = await contexto.new_page()
            try:
                try:
                    respuesta = await pagina.goto(f"https://epublibre.xyz/download/{libro}/epub",
                                                  wait_until="commit", timeout=45000)
                except ErrorPlaywright as error:
                    if not bloqueo and "net::ERR_CONNECTION_RESET" in str(error):
                        raise ConexionEpublibreReiniciada(
                            "Se interrumpió la conexión con Epublibre al abrir la descarga."
                        ) from error
                    raise
                if respuesta and respuesta.status >= 400 and not bloqueo:
                    raise RuntimeError(f"La ruta EPUB respondió con HTTP {respuesta.status}.")
                print("Esperando la descarga automática de Epublibre...", flush=True)
                async with asyncio.timeout(90):
                    while True:
                        if bloqueo:
                            raise RuntimeError(bloqueo)
                        for abierta in contexto.pages:
                            if abierta.url == "about:blank":
                                continue
                            if not sitio_permitido(abierta.url):
                                host = urlsplit(abierta.url).hostname or "sin dominio"
                                raise RuntimeError(f"Navegación detenida en un destino inesperado ({host}).")
                            try:
                                texto = await abierta.evaluate("document.body?.innerText ?? ''")
                            except ErrorPlaywright:
                                # Una redirección puede sustituir el documento durante la lectura.
                                continue
                            if pide_comando(texto):
                                raise RuntimeError(
                                    "Navegación detenida. La página pide pegar o ejecutar un comando en Windows."
                                )
                            destino_visto |= es_destino(abierta.url, libro)
                        if recibido.done():
                            break
                        if not contexto.pages:
                            raise RuntimeError("El navegador se cerró antes de recibir el EPUB.")
                        await asyncio.sleep(0.3)
            except TimeoutError as e:
                if destino_visto:
                    raise RuntimeError("El demagnetizador abrió, pero no inició una descarga EPUB.") from e
                raise RuntimeError("Se agotó el tiempo sin llegar al demagnetizador del libro.") from e
            descarga = recibido.result()
            await asyncio.wait_for(descarga.save_as(parcial), timeout=180)
        finally:
            await navegador.close()


async def descargar_epublibre_con_reintento(libro, parcial, async_playwright):
    try:
        await descargar_epublibre(libro, parcial, async_playwright())
    except ConexionEpublibreReiniciada:
        await descargar_epublibre(libro, parcial, async_playwright(), ejecutable_brave())


class EnlacesDescarga(HTMLParser):
    def __init__(self):
        super().__init__()
        self.enlace_actual = None
        self.epub = []
        self.archivo = []

    def handle_starttag(self, tag, atributos):
        attrs = dict(atributos)
        if tag == "a":
            self.enlace_actual = attrs.get("href")
            if attrs.get("id") == "downloadB" and self.enlace_actual:
                self.archivo.append(self.enlace_actual)
        if tag == "input" and attrs.get("id") == "download1" and self.enlace_actual:
            self.epub.append(self.enlace_actual)

    def handle_endtag(self, tag):
        if tag == "a":
            self.enlace_actual = None


def enlace_epub(html, base):
    parser = EnlacesDescarga()
    parser.feed(html)
    if len(parser.epub) != 1:
        raise ValueError("La ficha no contiene un único enlace EPUB con id download1.")
    url = urljoin(base, parser.epub[0])
    p = urlsplit(url)
    if (p.scheme != "https" or p.netloc not in LECTULANDIA
            or p.path != "/download.php" or parse_qs(p.query).get("t") != ["1"]):
        raise ValueError("El enlace EPUB de Lectulandia tiene un destino inesperado.")
    return url


def enlace_archivo(html, base):
    parser = EnlacesDescarga()
    parser.feed(html)
    if len(parser.archivo) != 1:
        raise ValueError("AntUpload no contiene un único enlace Download Now con id downloadB.")
    url = urljoin(base, parser.archivo[0])
    p = urlsplit(url)
    if p.scheme != "https" or p.netloc not in ANTUPLOAD or not p.path.startswith("/filed/"):
        raise ValueError("El enlace Download Now tiene un destino inesperado.")
    return url


def verificar_host(url, dominios):
    p = urlsplit(url)
    if p.scheme != "https" or p.netloc not in dominios:
        raise URLError(f"Redirección detenida a un destino inesperado: {p.hostname or 'sin dominio'}.")


def ejecutable_brave():
    en_path = shutil.which("brave")
    if en_path:
        return en_path
    relativo = Path("BraveSoftware/Brave-Browser/Application/brave.exe")
    for nombre in ("ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA"):
        base = os.environ.get(nombre)
        if base:
            candidato = Path(base) / relativo
            if candidato.is_file():
                return str(candidato)
    raise FileNotFoundError("No se encontró la instalación de Brave.")


def descargar_lectulandia(libro, parcial):
    from playwright.sync_api import Error as ErrorPlaywright
    from playwright.sync_api import sync_playwright

    def filtrar(ruta):
        p = urlsplit(ruta.request.url)
        if p.scheme == "https" and p.netloc in LECTULANDIA | ANTUPLOAD:
            ruta.continue_()
        else:
            ruta.abort()

    def comprobar_pagina(pagina, respuesta):
        if respuesta and respuesta.status >= 400:
            raise ValueError(f"{urlsplit(respuesta.url).hostname} respondió HTTP {respuesta.status}.")
        texto = pagina.locator("body").inner_text(timeout=10000)
        if pide_comando(texto):
            raise ValueError("Navegación detenida: la página pide ejecutar un comando en Windows.")

    url = f"https://ww3.lectulandia.com/book/{libro}/"
    ejecutable = ejecutable_brave()
    try:
        with sync_playwright() as pw:
            with pw.chromium.launch(headless=True, executable_path=ejecutable) as navegador:
                contexto = navegador.new_context(accept_downloads=True, service_workers="block")
                contexto.route("**/*", filtrar)
                pagina = contexto.new_page()

                print("Abriendo la ficha de Lectulandia en Brave...", flush=True)
                respuesta = pagina.goto(url, wait_until="domcontentloaded", timeout=30000)
                verificar_host(pagina.url, LECTULANDIA)
                comprobar_pagina(pagina, respuesta)
                pagina.locator("#download1").wait_for(state="attached", timeout=15000)
                paso_epub = enlace_epub(pagina.content(), pagina.url)

                print("Siguiendo el enlace EPUB hacia AntUpload...", flush=True)
                respuesta = pagina.goto(paso_epub, wait_until="domcontentloaded",
                                        timeout=30000, referer=pagina.url)
                verificar_host(pagina.url, LECTULANDIA | ANTUPLOAD)
                comprobar_pagina(pagina, respuesta)
                pagina.wait_for_url(re.compile(r"https://(?:www\.)?antupload\.com/file/[^/?#]+/?(?:[?#].*)?$"),
                                    wait_until="domcontentloaded", timeout=30000)
                comprobar_pagina(pagina, None)
                boton = pagina.locator("a#downloadB")
                boton.wait_for(state="visible", timeout=15000)
                enlace_archivo(pagina.content(), pagina.url)

                print("Solicitando el archivo de AntUpload en Brave...", flush=True)
                with pagina.expect_download(timeout=60000) as evento:
                    boton.click(timeout=10000)
                descarga = evento.value
                verificar_host(descarga.url, ANTUPLOAD)
                descarga.save_as(parcial)
    except ErrorPlaywright as error:
        raise ValueError(str(error)) from error


def descargar(fuente, libro, carpeta):
    if fuente == "epublibre":
        from playwright.async_api import async_playwright

    carpeta.mkdir(parents=True, exist_ok=True)
    prefijo = "libro" if fuente == "epublibre" else fuente
    nombre = f"{prefijo}-{libro}"
    salida = carpeta / f"{nombre}.epub"
    if salida.exists():
        raise FileExistsError(salida)
    with tempfile.TemporaryDirectory(dir=carpeta) as tmp:
        parcial = Path(tmp) / "recibido.epub"
        if fuente == "gutenberg":
            descargar_gutenberg(libro, parcial)
        elif fuente == "lectulandia":
            descargar_lectulandia(libro, parcial)
        else:
            asyncio.run(descargar_epublibre_con_reintento(libro, parcial, async_playwright))
        validar(parcial)
        # Publica el archivo ya validado sin sobrescribir una descarga concurrente.
        if os.name == "nt":
            parcial.rename(salida)
        else:
            os.link(parcial, salida)
    return salida.resolve()


def datos_busqueda(pagina, fuente, url):
    if fuente == "epublibre":
        tarjetas = pagina.locator(".ebooksList .bookCard")
        selector_enlace = "a[href*='/ebook/']"
        selector_titulo = "h3.title"
        selector_autor = ".autor"
    else:
        tarjetas = pagina.locator(".books-grid article.card")
        selector_enlace = "a.title"
        selector_titulo = "a.title"
        selector_autor = ".subdetail a[href*='/autor/']"

    resultados = []
    vistos = set()
    for tarjeta in tarjetas.all():
        enlace = tarjeta.locator(selector_enlace).first
        titulo = tarjeta.locator(selector_titulo).first
        if not enlace.count() or not titulo.count():
            continue
        href = enlace.get_attribute("href", timeout=3000)
        nombre = " ".join((titulo.text_content(timeout=3000) or "").split())
        if not href or not nombre:
            continue
        ficha_url = urljoin(url, href)
        try:
            origen, libro = ficha(ficha_url)
        except argparse.ArgumentTypeError:
            continue
        if origen != fuente or libro in vistos:
            continue
        autores = tarjeta.locator(selector_autor).all_text_contents()
        autor = ", ".join(" ".join(a.split()) for a in autores if a.strip())
        vistos.add(libro)
        resultados.append((nombre, autor, ficha_url))
    return resultados


def normalizar_busqueda(texto):
    descompuesto = normalize("NFD", texto.casefold()).replace("n\u0303", "ñ")
    sin_tildes = "".join(caracter for caracter in descompuesto if not combining(caracter))
    return " ".join(sin_tildes.split())


def buscar_en_fuente(navegador, fuente, url, dominios):
    contexto = navegador.new_context(service_workers="block")
    try:
        def filtrar(ruta):
            destino = urlsplit(ruta.request.url)
            if destino.scheme == "https" and destino.netloc in dominios:
                ruta.continue_()
            else:
                ruta.abort()

        contexto.route("**/*", filtrar)
        pagina = contexto.new_page()
        respuesta = pagina.goto(url, wait_until="domcontentloaded", timeout=30000)
        verificar_host(pagina.url, dominios)
        if respuesta and respuesta.status >= 400:
            raise ValueError(f"HTTP {respuesta.status}.")
        if not urlsplit(pagina.url).path.startswith("/search/"):
            raise ValueError("La web redirigió fuera de la página de búsqueda.")
        if pide_comando(pagina.locator("body").inner_text(timeout=10000)):
            raise ValueError("La página pide ejecutar un comando en Windows.")
        return datos_busqueda(pagina, fuente, pagina.url)
    finally:
        contexto.close()


def palabras_autor(nombre):
    return re.findall(r"[^\W\d_]+", normalizar_busqueda(nombre))


def palabra_coincide(consulta, nombre):
    if consulta == nombre:
        return True
    if min(len(consulta), len(nombre)) < 4 or abs(len(consulta) - len(nombre)) > 1:
        return False

    corta, larga = sorted((consulta, nombre), key=len)
    i = next((i for i, par in enumerate(zip(corta, larga)) if par[0] != par[1]), len(corta))
    if len(corta) != len(larga):
        return corta[i:] == larga[i + 1:]
    return (corta[i + 1:] == larga[i + 1:]
            or (i + 1 < len(corta)
                and corta[i:i + 2] == larga[i:i + 2][::-1]
                and corta[i + 2:] == larga[i + 2:]))


def autor_coincide(consulta, autores):
    for autor in autores.split(","):
        nombre = palabras_autor(autor)
        buscado = consulta
        if not nombre:
            continue
        if len(nombre) > len(buscado):
            nombre = nombre[:1] + [p for p in nombre[1:-1] if len(p) > 1] + nombre[-1:]
        elif len(buscado) > len(nombre):
            buscado = buscado[:1] + [p for p in buscado[1:-1] if len(p) > 1] + buscado[-1:]
        if len(nombre) == len(buscado) and all(
            palabra_coincide(a, b)
            or (0 < i < len(nombre) - 1 and min(len(a), len(b)) == 1 and a[0] == b[0])
            for i, (a, b) in enumerate(zip(buscado, nombre))
        ):
            return True
    return False


def buscar(consulta, por_autor=None):
    from playwright.sync_api import Error as ErrorPlaywright
    from playwright.sync_api import sync_playwright

    texto = normalizar_busqueda(consulta)
    if texto in {"", ".", ".."}:
        raise ValueError("Escribe un título o el nombre del autor.")
    palabras = palabras_autor(consulta)
    es_nombre = len(palabras) >= 2 and min(len(palabras[0]), len(palabras[-1])) >= 2
    if por_autor and not es_nombre:
        raise ValueError("Escribe el nombre y el apellido del autor.")

    fuentes = (
        ("epublibre", "https://epublibre.xyz/search/{}/page/1", {"epublibre.xyz"}),
        ("lectulandia", "https://ww3.lectulandia.com/search/{}", LECTULANDIA),
    )
    hubo_error = False
    consultados = {}

    def consultar(navegador, fuente, plantilla, dominios, termino):
        nonlocal hubo_error
        clave = (fuente, termino)
        if clave not in consultados:
            url = plantilla.format(quote_plus(termino))
            try:
                consultados[clave] = buscar_en_fuente(navegador, fuente, url, dominios)
            except (ErrorPlaywright, OSError, ValueError):
                hubo_error = True
                consultados[clave] = []
        return consultados[clave]

    with sync_playwright() as pw:
        with pw.chromium.launch(headless=True, executable_path=ejecutable_brave()) as navegador:
            if por_autor is not True:
                for fuente, plantilla, dominios in fuentes:
                    encontrados = consultar(navegador, fuente, plantilla, dominios, texto)
                    titulos = [
                        (fuente, titulo, autor, ficha_url)
                        for titulo, autor, ficha_url in encontrados
                        if texto in normalizar_busqueda(titulo)
                    ]
                    if any(normalizar_busqueda(titulo) == texto for _, titulo, _, _ in titulos):
                        return titulos, False
                    if por_autor is None and es_nombre and any(
                        autor_coincide(palabras, autor) for _, autor, _ in encontrados
                    ):
                        break
                    if titulos:
                        return titulos, False
                if por_autor is False or not es_nombre:
                    return [], hubo_error

            por_titulo = {}
            terminos = tuple(dict.fromkeys((" ".join(palabras), palabras[-1], palabras[0])))
            for fuente, plantilla, dominios in fuentes:
                for termino in terminos:
                    encontrados = consultar(navegador, fuente, plantilla, dominios, termino)
                    coincidencias = [
                        (fuente, titulo, autor, ficha_url)
                        for titulo, autor, ficha_url in encontrados
                        if autor_coincide(palabras, autor)
                    ]
                    if coincidencias:
                        for resultado in coincidencias:
                            por_titulo.setdefault(normalizar_busqueda(resultado[1]), resultado)
                        break
    return list(por_titulo.values()), hubo_error


def elegir_ficha(resultados):
    for i, (_, titulo, autor, _) in enumerate(resultados, 1):
        print(f"{i}. {titulo} — {autor or 'Autor sin indicar'}")
    while True:
        try:
            opcion = input("Número del libro (0 para cancelar): ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            return None
        if opcion in {"", "0"}:
            return None
        if opcion.isascii() and opcion.isdecimal() and len(opcion) <= len(str(len(resultados))):
            numero = int(opcion)
            if 1 <= numero <= len(resultados):
                return ficha(resultados[numero - 1][3])
        print("Elige un número de la lista.")



def ejecutar_descarga(seleccion, destino):
    try:
        fuente, libro = seleccion
        salida = descargar(fuente, libro, destino)
    except ModuleNotFoundError as e:
        print(f"Falta {e.name}. Instala Playwright. Epublibre usa Chromium y Lectulandia usa Brave.", file=sys.stderr)
    except FileExistsError:
        print("Ya existe el EPUB de ese libro en la carpeta de destino.", file=sys.stderr)
    except TimeoutError:
        print("Tiempo agotado esperando la página o la descarga. No se ha confirmado un EPUB.", file=sys.stderr)
    except Exception as e:
        print(f"Descarga fallida: {e}", file=sys.stderr)
    else:
        print(f"EPUB guardado en {salida}")
        return 0
    return 1


def ejecutar_busqueda(consulta, por_autor, destino):
    try:
        resultados, incompleta = buscar(consulta, por_autor=por_autor)
    except Exception as error:
        print(f"No se pudo completar la búsqueda: {error}", file=sys.stderr)
        return 1
    if not resultados:
        print("No se pudo completar la búsqueda. Inténtalo de nuevo."
              if incompleta else "No se encontraron libros.")
        return 1 if incompleta else 0
    seleccion = elegir_ficha(resultados)
    if seleccion is None:
        return 0
    return ejecutar_descarga(seleccion, destino)


def menu_interactivo(destino):
    while True:
        try:
            consulta = input("\nTítulo o autor (0 para salir): ").strip()
            if consulta == "0":
                return 0
            if consulta:
                ejecutar_busqueda(consulta, None, destino)
        except (EOFError, KeyboardInterrupt):
            print()
            return 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("ficha", type=ficha, nargs="?", help="URL de una ficha para descargar.")
    parser.add_argument("--buscar", metavar="CONSULTA", help="Busca por título o autor.")
    parser.add_argument("--autor", metavar="NOMBRE", help="Busca libros por nombre y apellido del autor.")
    parser.add_argument("--destino", type=Path, default=Path(__file__).resolve().parent / "descargas")
    args = parser.parse_args()
    if sum(opcion is not None for opcion in (args.ficha, args.buscar, args.autor)) > 1:
        parser.error("Indica una sola opción: URL de ficha, --buscar CONSULTA o --autor NOMBRE.")
    if args.ficha is not None:
        return ejecutar_descarga(args.ficha, args.destino)
    if args.autor is not None:
        return ejecutar_busqueda(args.autor, True, args.destino)
    if args.buscar is not None:
        return ejecutar_busqueda(args.buscar, None, args.destino)
    return menu_interactivo(args.destino)


if __name__ == "__main__":
    sys.exit(main())
