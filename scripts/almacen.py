"""Lectura/escritura de productos.json y de los CSV de datos."""
from __future__ import annotations

import csv
import json
from dataclasses import dataclass
from pathlib import Path

RAIZ = Path(__file__).resolve().parent.parent
ARCHIVO_PRODUCTOS = RAIZ / "productos.json"
DIR_DATOS = RAIZ / "datos"
DIR_MUESTRAS = RAIZ / "muestras"

CSV_PRECIOS = DIR_DATOS / "precios.csv"
CSV_DISPONIBILIDAD = DIR_DATOS / "disponibilidad.csv"
CSV_SUCURSALES = DIR_DATOS / "sucursales.csv"
ESTADO = DIR_DATOS / "estado.json"

COLUMNAS = {
    CSV_PRECIOS: [
        "id_producto", "fecha", "tipo_precio", "etiqueta",
        "precio", "moneda", "vigente_hasta", "capturado_en",
    ],
    CSV_DISPONIBILIDAD: [
        "id_producto", "fecha", "envio_domicilio", "en_bodega", "en_transito",
        "ingresa_el", "sucursales_con_stock", "total_unidades", "capturado_en",
    ],
    CSV_SUCURSALES: ["id_producto", "fecha", "sucursal", "cantidad"],
}

# Tope autoimpuesto: no lo exige GitHub, lo exige la cortesia hacia Intelaf.
MAX_PRODUCTOS_POR_DEFECTO = 150


@dataclass
class Producto:
    id: str
    nombre: str | None = None
    marca: str | None = None
    categoria: str | None = None
    mpn: str | None = None
    activo: bool = True
    agregado: str | None = None

    @classmethod
    def desde_dict(cls, d: dict) -> "Producto":
        return cls(
            id=d["id"],
            nombre=d.get("nombre"),
            marca=d.get("marca"),
            categoria=d.get("categoria"),
            mpn=d.get("mpn"),
            activo=bool(d.get("activo", True)),
            agregado=d.get("agregado"),
        )

    def a_dict(self) -> dict:
        return {
            "id": self.id,
            "nombre": self.nombre,
            "marca": self.marca,
            "categoria": self.categoria,
            "mpn": self.mpn,
            "activo": self.activo,
            "agregado": self.agregado,
        }


# --------------------------------------------------------------------------

def cargar_catalogo() -> tuple[list[Producto], int]:
    if not ARCHIVO_PRODUCTOS.exists():
        return [], MAX_PRODUCTOS_POR_DEFECTO
    datos = json.loads(ARCHIVO_PRODUCTOS.read_text(encoding="utf-8"))
    maximo = int(datos.get("max_productos", MAX_PRODUCTOS_POR_DEFECTO))
    productos = [Producto.desde_dict(p) for p in datos.get("productos", [])]
    return productos, maximo


def guardar_catalogo(productos: list[Producto], maximo: int) -> None:
    ARCHIVO_PRODUCTOS.parent.mkdir(parents=True, exist_ok=True)
    ordenados = sorted(productos, key=lambda p: p.id)
    ARCHIVO_PRODUCTOS.write_text(
        json.dumps(
            {"max_productos": maximo,
             "productos": [p.a_dict() for p in ordenados]},
            indent=2, ensure_ascii=False,
        ) + "\n",
        encoding="utf-8",
    )


def _asegurar(archivo: Path) -> None:
    archivo.parent.mkdir(parents=True, exist_ok=True)
    if not archivo.exists():
        with archivo.open("w", newline="", encoding="utf-8") as fh:
            csv.writer(fh).writerow(COLUMNAS[archivo])


def claves_existentes(archivo: Path, columnas: list[str]) -> set[tuple]:
    """Para idempotencia: si el job corre dos veces el mismo dia, no duplica."""
    if not archivo.exists():
        return set()
    with archivo.open(newline="", encoding="utf-8") as fh:
        return {
            tuple(fila[c] for c in columnas)
            for fila in csv.DictReader(fh)
            if all(c in fila for c in columnas)
        }


def agregar_filas(archivo: Path, filas: list[dict]) -> int:
    if not filas:
        return 0
    _asegurar(archivo)
    with archivo.open("a", newline="", encoding="utf-8") as fh:
        escritor = csv.DictWriter(fh, fieldnames=COLUMNAS[archivo])
        for fila in filas:
            escritor.writerow(fila)
    return len(filas)


def borrar_filas_de(archivo: Path, ids: set[str], fecha: str) -> int:
    """Quita las filas de esos productos en esa fecha (para --rehacer).

    Sirve cuando se corrige el parser y hay que volver a capturar un dia que
    quedo incompleto: sin esto, la idempotencia saltaria las filas viejas.
    """
    if not archivo.exists():
        return 0
    with archivo.open(newline="", encoding="utf-8") as fh:
        filas = list(csv.DictReader(fh))
    quedan = [f for f in filas
              if not (f.get("id_producto") in ids and f.get("fecha") == fecha)]
    quitadas = len(filas) - len(quedan)
    if quitadas:
        with archivo.open("w", newline="", encoding="utf-8") as fh:
            escritor = csv.DictWriter(fh, fieldnames=COLUMNAS[archivo])
            escritor.writeheader()
            for f in quedan:
                escritor.writerow({c: f.get(c, "") for c in COLUMNAS[archivo]})
    return quitadas


def cargar_estado() -> dict:
    if not ESTADO.exists():
        return {}
    try:
        return json.loads(ESTADO.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return {}


def guardar_estado(estado: dict) -> None:
    ESTADO.parent.mkdir(parents=True, exist_ok=True)
    ESTADO.write_text(
        json.dumps(estado, indent=2, ensure_ascii=False, sort_keys=True) + "\n",
        encoding="utf-8",
    )