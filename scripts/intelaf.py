"""Cliente y parser del endpoint de precios/stock de Intelaf.

El endpoint `precios_stock_detallado/<slug>` devuelve un fragmento de HTML
pensado para inyectarse por AJAX. Trae precios, disponibilidad general y
existencias por sucursal.

Regla de diseno: el parser valida por CONTENIDO, no por codigo de estado.
El servidor puede responder 200 con un fragmento vacio para un slug que no
existe, asi que una captura solo se considera valida si encontro al menos un
precio y un nombre.
"""
from __future__ import annotations

import gzip
import random
import re
import time
import unicodedata
from dataclasses import dataclass, field
from datetime import datetime, timezone, timedelta
from pathlib import Path
from urllib.parse import urlparse

import requests
from bs4 import BeautifulSoup

URL_ENDPOINT = "https://www.intelaf.com/precios_stock_detallado/{slug}"
DOMINIOS_PERMITIDOS = {"intelaf.com", "www.intelaf.com"}
RE_SLUG = re.compile(r"^[a-z0-9][a-z0-9._\-]{2,80}$")
TIMEOUT = 25
PAUSA_SEGUNDOS = (1.2, 2.2)   # cortesia entre peticiones consecutivas
ZONA_GT = timezone(timedelta(hours=-6))

CABECERAS = {
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html, */*; q=0.01",
    "Accept-Language": "es-GT,es;q=0.9,en;q=0.8",
    "X-Requested-With": "XMLHttpRequest",
}


class ErrorIntelaf(Exception):
    """Base de los errores de este modulo."""


class UrlInvalida(ErrorIntelaf):
    """La URL no corresponde a un producto de Intelaf."""


class SinDatos(ErrorIntelaf):
    """La respuesta llego pero no contiene precios reconocibles."""


# --------------------------------------------------------------------------
# utilidades
# --------------------------------------------------------------------------

def sin_acentos(texto: str) -> str:
    return "".join(
        c for c in unicodedata.normalize("NFD", texto)
        if unicodedata.category(c) != "Mn"
    )


def clave(etiqueta: str) -> str:
    """'Precio normal' -> 'normal' ; 'Promo ARGOM' -> 'promo_argom'."""
    t = sin_acentos(etiqueta).lower().strip()
    t = re.sub(r"[^a-z0-9]+", "_", t).strip("_")
    t = re.sub(r"^precio_", "", t)
    return t or "sin_etiqueta"


def a_numero(texto: str) -> float | None:
    """'Q7,522' -> 7522.0 ; 'Q26' -> 26.0 ; 'Q1,299.50' -> 1299.5"""
    limpio = re.sub(r"[^\d.]", "", texto.replace(",", ""))
    if not limpio or limpio == ".":
        return None
    try:
        return float(limpio)
    except ValueError:
        return None


def slug_de_url(entrada: str) -> str:
    """Extrae el slug de cualquier URL de intelaf.com, o del slug suelto.

    Acepta tanto la pagina publica del producto como el endpoint del fragmento:
        https://www.intelaf.com/producto/msft-s6u58256n
        https://www.intelaf.com/precios_stock_detallado/msft-s6u58256n
        msft-s6u58256n
    """
    entrada = (entrada or "").strip()
    if not entrada:
        raise UrlInvalida("No recibi ninguna URL.")

    # slug suelto, sin esquema ni dominio
    if "/" not in entrada and "." not in entrada.split("?")[0]:
        candidato = entrada.lower()
        if RE_SLUG.match(candidato):
            return candidato
        raise UrlInvalida(f"'{entrada}' no parece un codigo de producto valido.")

    if not entrada.startswith(("http://", "https://")):
        entrada = "https://" + entrada

    partes = urlparse(entrada)
    dominio = partes.netloc.lower().split(":")[0]
    if dominio not in DOMINIOS_PERMITIDOS:
        raise UrlInvalida(
            f"El dominio '{dominio or 'vacio'}' no es de Intelaf. "
            "Esperaba un enlace de intelaf.com."
        )

    segmentos = [s for s in partes.path.split("/") if s]
    if not segmentos:
        raise UrlInvalida("La URL no incluye ningun producto.")

    candidato = segmentos[-1].lower()
    if not RE_SLUG.match(candidato):
        raise UrlInvalida(
            f"No pude extraer un codigo de producto de la URL "
            f"(encontre '{segmentos[-1]}')."
        )
    return candidato


def nueva_sesion() -> requests.Session:
    s = requests.Session()
    s.headers.update(CABECERAS)
    return s


# --------------------------------------------------------------------------
# modelo
# --------------------------------------------------------------------------

@dataclass
class Captura:
    slug: str
    nombre: str | None = None
    marca: str | None = None
    categoria: str | None = None
    mpn: str | None = None
    garantia: str | None = None
    precios: dict[str, tuple[str, float]] = field(default_factory=dict)
    vigente_hasta: str | None = None
    envio_domicilio: str | None = None
    en_bodega: bool | None = None
    en_transito: bool | None = None
    sucursales: list[tuple[str, int]] = field(default_factory=list)
    capturado_en: str = ""
    html: str = ""

    @property
    def total_unidades(self) -> int:
        return sum(c for _, c in self.sucursales)

    @property
    def valida(self) -> bool:
        return bool(self.precios) and bool(self.nombre)


# --------------------------------------------------------------------------
# descarga y parseo
# --------------------------------------------------------------------------

def descargar(slug: str, sesion: requests.Session | None = None) -> str:
    s = sesion or nueva_sesion()
    url = URL_ENDPOINT.format(slug=slug)
    r = s.get(url, timeout=TIMEOUT, headers={
        "Referer": f"https://www.intelaf.com/producto/{slug}"
    })
    if r.status_code != 200:
        cf = r.headers.get("CF-RAY")
        detalle = " (bloqueo de Cloudflare)" if cf else ""
        raise ErrorIntelaf(f"HTTP {r.status_code}{detalle} para {slug}")
    r.encoding = r.encoding or "utf-8"
    return r.text


# Etiquetas que delimitan los campos de metadatos en el texto plano.
# Se usan como lookahead para que un campo no se "coma" el siguiente.
_CORTES = (
    r"MPN\b|Categor[ií]a|Marca|Garant[ií]a|Precio|Oferta|Env[ií]o|"
    r"En\s+bodega|En\s+tr[aá]nsito|[Uú]ltima\s+actualizaci[oó]n|\d+\s*Mes"
)


def _campo(texto: str, etiqueta: str, palabras: int = 4) -> str | None:
    """Captura el valor de 'Etiqueta: valor' cortando en la etiqueta siguiente."""
    patron = (
        rf"{etiqueta}:?\s*"
        rf"((?:(?!{_CORTES})[A-Za-z0-9\u00C0-\u017F&.\-/\"']+\s*){{1,{palabras}}})"
    )
    m = re.search(patron, texto, re.IGNORECASE)
    return re.sub(r"\s+", " ", m.group(1)).strip(" .,-") if m else None


def _buscar(texto: str, patron: str) -> str | None:
    m = re.search(patron, texto, re.IGNORECASE)
    return m.group(1).strip() if m else None


def _si_no(valor: str | None) -> bool | None:
    if valor is None:
        return None
    return sin_acentos(valor).lower().startswith("si")


def _precios(sopa: BeautifulSoup) -> dict[str, tuple[str, float]]:
    """Bloques hoja cuya clase contiene 'precio'.

    Se filtran las hojas porque los contenedores tambien matchean el selector,
    y su .find() recursivo devuelve el primer descendiente -> duplicados.
    """
    hojas = [
        d for d in sopa.select("[class*=precio]")
        if not d.select("[class*=precio]")
    ]
    encontrados: dict[str, tuple[str, float]] = {}
    for bloque in hojas:
        etiqueta_nodo = bloque.find(["h3", "h4", "h5", "span", "strong"])
        valor_nodo = bloque.find("p")
        if not (etiqueta_nodo and valor_nodo):
            continue
        etiqueta = etiqueta_nodo.get_text(" ", strip=True)
        monto = a_numero(valor_nodo.get_text(" ", strip=True))
        if not etiqueta or monto is None:
            continue
        encontrados.setdefault(clave(etiqueta), (etiqueta, monto))
    return encontrados


def _sucursales(sopa: BeautifulSoup) -> list[tuple[str, int]]:
    """Existencias por sucursal. HEURISTICO -- ver README.

    No tengo el markup exacto de esta seccion, asi que se intentan dos
    estrategias genericas y se devuelve [] si ninguna aplica, sin romper la
    captura de precios. El HTML crudo queda guardado en muestras/ para poder
    escribir el selector exacto despues y reprocesar.
    """
    # Estrategia 1: filas de tabla donde la ultima celda es un entero
    resultado: list[tuple[str, int]] = []
    for fila in sopa.select("tr"):
        celdas = [c.get_text(" ", strip=True) for c in fila.find_all(["td", "th"])]
        if len(celdas) >= 2 and re.fullmatch(r"\d{1,3}", celdas[-1]):
            nombre = celdas[0]
            if nombre and re.search(r"[a-zA-Z]", nombre):
                resultado.append((nombre, int(celdas[-1])))
    if resultado:
        return resultado

    # Estrategia 2: nodo hoja cuyo texto es solo un entero; el nombre es el
    # texto con letras mas cercano hacia atras dentro del mismo contenedor.
    for nodo in sopa.find_all(string=re.compile(r"^\s*\d{1,3}\s*$")):
        cantidad = int(nodo.strip())
        padre = nodo.parent
        contenedor = padre.parent if padre else None
        if contenedor is None:
            continue
        textos = [
            t.strip() for t in contenedor.stripped_strings
            if re.search(r"[a-zA-Z]{3}", t)
        ]
        if textos:
            resultado.append((textos[0], cantidad))
    return resultado


def parsear(html: str, slug: str) -> Captura:
    sopa = BeautifulSoup(html, "html.parser")
    texto = sopa.get_text(" ", strip=True)

    cap = Captura(slug=slug, html=html)
    cap.capturado_en = datetime.now(ZONA_GT).isoformat(timespec="seconds")

    h1 = sopa.find("h1")
    cap.nombre = h1.get_text(" ", strip=True) if h1 else None

    cap.precios = _precios(sopa)
    cap.marca = _campo(texto, "Marca", palabras=3)
    cap.categoria = _campo(texto, r"Categor[ií]a", palabras=5)
    cap.mpn = _buscar(texto, r"\bMPN:?\s*([A-Za-z0-9\-_.]{3,40})")
    cap.garantia = _buscar(texto, r"(\d+\s*(?:Mes|Meses|A[nñ]o|A[nñ]os)\s*de\s*garant[ií]a)")

    fecha = _buscar(texto, r"Oferta v[aá]lida hasta:?\s*(\d{1,2}/\d{1,2}/\d{4})")
    if fecha:
        try:
            cap.vigente_hasta = datetime.strptime(fecha, "%d/%m/%Y").date().isoformat()
        except ValueError:
            cap.vigente_hasta = None

    cap.envio_domicilio = _buscar(texto, r"Env[ií]o a domicilio:?\s*([A-Za-zÁÉÍÓÚáéíóú]+)")
    cap.en_bodega = _si_no(_buscar(texto, r"En bodega:?\s*(S[ií]|No)"))
    cap.en_transito = _si_no(_buscar(texto, r"En tr[aá]nsito:?\s*(S[ií]|No)"))
    cap.sucursales = _sucursales(sopa)

    return cap


def capturar(slug: str, sesion: requests.Session | None = None) -> Captura:
    cap = parsear(descargar(slug, sesion), slug)
    if not cap.valida:
        raise SinDatos(
            f"La respuesta de '{slug}' no trae precios reconocibles. "
            "Puede que el codigo no exista o que cambio el HTML del sitio."
        )
    return cap


def pausa() -> None:
    time.sleep(random.uniform(*PAUSA_SEGUNDOS))


def guardar_muestra(html: str, slug: str, carpeta: Path) -> Path:
    """Guarda el HTML crudo comprimido, para poder reprocesar despues."""
    carpeta.mkdir(parents=True, exist_ok=True)
    destino = carpeta / f"{slug}.html.gz"
    with gzip.open(destino, "wt", encoding="utf-8") as fh:
        fh.write(html)
    return destino
