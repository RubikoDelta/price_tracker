#!/usr/bin/env python3
"""Alta y baja de productos a partir del cuerpo de un issue.

Uso:
    python scripts/gestionar_producto.py --accion agregar --cuerpo-archivo cuerpo.md
    python scripts/gestionar_producto.py --accion quitar  --cuerpo "audif-arg-525a"

Escribe salida/resultado.json y salida/comentario.md. Siempre sale con codigo 0
para que el workflow pueda comentar el resultado en el issue, exito o rechazo.

Validacion del alta, en orden:
  1. el dominio es de Intelaf
  2. se puede extraer un slug con forma valida
  3. no esta ya en el catalogo
  4. el endpoint responde CON PRECIOS  <- la capa que de verdad importa
  5. hay espacio bajo el tope de productos
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import almacen as alm
import intelaf

DIR_SALIDA = alm.RAIZ / "salida"
RE_URL = re.compile(r"https?://[^\s<>\")]+", re.IGNORECASE)


def extraer_entrada(cuerpo: str) -> str:
    """Saca la URL o el codigo del cuerpo de un issue form.

    Los issue forms generan '### Titulo del campo' seguido del valor. Se busca
    primero una URL; si no hay, se toma la primera linea que parezca un slug.
    """
    cuerpo = (cuerpo or "").replace("\r\n", "\n")

    m = RE_URL.search(cuerpo)
    if m:
        return m.group(0).rstrip(".,;)")

    # sin URL: buscar un slug suelto en alguna linea, ignorando encabezados
    for linea in cuerpo.split("\n"):
        linea = linea.strip()
        if not linea or linea.startswith(("#", ">", "-", "_")):
            continue
        if linea.lower() in {"_no response_", "n/a", "ninguna"}:
            continue
        if intelaf.RE_SLUG.match(linea.lower()):
            return linea.lower()
    return ""


def _resultado(ok: bool, mensaje: str, **extra) -> dict:
    return {"ok": ok, "mensaje": mensaje, **extra}


def agregar(entrada: str) -> dict:
    productos, maximo = alm.cargar_catalogo()

    try:
        slug = intelaf.slug_de_url(entrada)
    except intelaf.UrlInvalida as e:
        return _resultado(False, f"**No pude leer el producto.** {e}")

    existente = next((p for p in productos if p.id == slug), None)
    if existente and existente.activo:
        return _resultado(
            False,
            f"El producto `{slug}` ya esta en la lista y activo. "
            "No hay nada que hacer.",
            id=slug,
        )

    activos = sum(1 for p in productos if p.activo)
    if not existente and activos >= maximo:
        return _resultado(
            False,
            f"**Lista llena.** Hay {activos} productos activos y el tope es "
            f"{maximo}. Da de baja alguno antes de agregar otro.",
        )

    try:
        cap = intelaf.capturar(slug)
    except intelaf.SinDatos as e:
        return _resultado(
            False,
            f"**El codigo `{slug}` no devolvio precios.** {e}\n\n"
            "Revisa que el enlace sea de una pagina de producto. "
            "Ojo: el sitio puede responder 200 con un fragmento vacio para un "
            "codigo que no existe, por eso valido por contenido y no por "
            "codigo de estado.",
        )
    except intelaf.ErrorIntelaf as e:
        return _resultado(
            False,
            f"**No pude consultar `{slug}`.** {e}\n\n"
            "Puede ser un problema temporal del sitio. Vuelve a intentar.",
        )

    if existente:
        existente.activo = True
        existente.nombre = cap.nombre or existente.nombre
        producto = existente
        verbo = "reactivado"
    else:
        producto = alm.Producto(
            id=slug,
            nombre=cap.nombre,
            marca=cap.marca,
            categoria=cap.categoria,
            mpn=cap.mpn,
            activo=True,
            agregado=datetime.now(intelaf.ZONA_GT).date().isoformat(),
        )
        productos.append(producto)
        verbo = "agregado"

    alm.guardar_catalogo(productos, maximo)
    intelaf.guardar_muestra(cap.html, slug, alm.DIR_MUESTRAS)

    precios = "\n".join(
        f"- {etiqueta}: **Q{monto:,.2f}**"
        for etiqueta, monto in cap.precios.values()
    )
    extra = []
    if cap.vigente_hasta:
        extra.append(f"- Oferta vigente hasta: {cap.vigente_hasta}")
    if cap.sucursales:
        extra.append(
            f"- Disponible en {len(cap.sucursales)} sucursal(es), "
            f"{cap.total_unidades} unidad(es)"
        )

    return _resultado(
        True,
        f"Producto **{verbo}**: `{slug}`\n\n"
        f"**{cap.nombre}**\n\n{precios}\n" + ("\n".join(extra)) +
        "\n\nQuedara incluido en la captura de esta medianoche.",
        id=slug,
    )


def quitar(entrada: str) -> dict:
    productos, maximo = alm.cargar_catalogo()

    try:
        slug = intelaf.slug_de_url(entrada)
    except intelaf.UrlInvalida as e:
        return _resultado(False, f"**No pude leer el producto.** {e}")

    existente = next((p for p in productos if p.id == slug), None)
    if existente is None:
        return _resultado(False, f"`{slug}` no esta en la lista.")
    if not existente.activo:
        return _resultado(False, f"`{slug}` ya estaba dado de baja.", id=slug)

    existente.activo = False
    alm.guardar_catalogo(productos, maximo)
    return _resultado(
        True,
        f"Producto dado de baja: `{slug}`\n\n"
        "Se marco como inactivo, **no se borro**: el historico que ya se "
        "capturo sigue en los CSV y en la grafica. Si lo vuelves a agregar, "
        "la serie continua donde quedo.",
        id=slug,
    )


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--accion", choices=["agregar", "quitar"], required=True)
    ap.add_argument("--cuerpo", default="")
    ap.add_argument("--cuerpo-archivo")
    args = ap.parse_args()

    cuerpo = args.cuerpo
    if args.cuerpo_archivo:
        cuerpo = Path(args.cuerpo_archivo).read_text(encoding="utf-8")

    entrada = extraer_entrada(cuerpo)
    if not entrada:
        res = _resultado(
            False,
            "**No encontre ninguna URL ni codigo de producto en el issue.** "
            "Pega el enlace completo del producto, por ejemplo "
            "`https://www.intelaf.com/producto/audif-arg-525a`.",
        )
    else:
        res = agregar(entrada) if args.accion == "agregar" else quitar(entrada)

    DIR_SALIDA.mkdir(parents=True, exist_ok=True)
    (DIR_SALIDA / "resultado.json").write_text(
        json.dumps(res, indent=2, ensure_ascii=False), encoding="utf-8")
    (DIR_SALIDA / "comentario.md").write_text(
        res["mensaje"] + "\n", encoding="utf-8")

    print(("OK: " if res["ok"] else "RECHAZADO: ") + res["mensaje"][:300])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
