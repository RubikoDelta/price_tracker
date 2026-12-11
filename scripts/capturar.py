#!/usr/bin/env python3
"""Captura diaria de precios y disponibilidad de los productos activos.

Uso:
    python scripts/capturar.py                 # todos los activos
    python scripts/capturar.py --solo SLUG     # uno, para depurar
    python scripts/capturar.py --sin-red       # no pide nada (prueba de E/S)

Escribe en datos/*.csv y actualiza datos/estado.json con la racha de fallos
por producto. Si un producto que antes funcionaba falla N dias seguidos,
deja constancia en salida/alertas.json para que el workflow abra un issue.
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import almacen as alm
import intelaf

FALLOS_PARA_ALERTAR = 3
DIR_SALIDA = alm.RAIZ / "salida"


def _fila_precios(cap: intelaf.Captura, fecha: str) -> list[dict]:
    return [
        {
            "id_producto": cap.slug,
            "fecha": fecha,
            "tipo_precio": tipo,
            "etiqueta": etiqueta,
            "precio": f"{monto:.2f}",
            "moneda": "GTQ",
            "vigente_hasta": cap.vigente_hasta or "",
            "capturado_en": cap.capturado_en,
        }
        for tipo, (etiqueta, monto) in sorted(cap.precios.items())
    ]


def _fila_disponibilidad(cap: intelaf.Captura, fecha: str) -> dict:
    def tri(v: bool | None) -> str:
        return "" if v is None else ("1" if v else "0")

    return {
        "id_producto": cap.slug,
        "fecha": fecha,
        "envio_domicilio": cap.envio_domicilio or "",
        "en_bodega": tri(cap.en_bodega),
        "en_transito": tri(cap.en_transito),
        "ingresa_el": cap.ingresa_el or "",
        "sucursales_con_stock": len(cap.sucursales),
        "total_unidades": cap.total_unidades,
        "capturado_en": cap.capturado_en,
    }


def _filas_sucursales(cap: intelaf.Captura, fecha: str) -> list[dict]:
    return [
        {"id_producto": cap.slug, "fecha": fecha,
         "sucursal": nombre, "cantidad": cantidad}
        for nombre, cantidad in cap.sucursales
    ]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--solo", help="capturar un solo slug")
    ap.add_argument("--sin-red", action="store_true",
                    help="no hace peticiones; solo valida el catalogo")
    ap.add_argument("--rehacer", action="store_true",
                    help="reemplaza las filas de hoy en vez de respetarlas "
                         "(para re-capturar un dia tras corregir el parser)")
    args = ap.parse_args()

    productos, maximo = alm.cargar_catalogo()
    activos = [p for p in productos if p.activo]
    if args.solo:
        activos = [p for p in activos if p.id == args.solo] or [
            alm.Producto(id=args.solo)
        ]

    if not activos:
        print("No hay productos activos. Agrega uno con un issue.")
        return 0

    if len(activos) > maximo:
        print(f"AVISO: {len(activos)} activos supera el tope de {maximo}; "
              f"se capturan los primeros {maximo}.")
        activos = activos[:maximo]

    fecha = datetime.now(intelaf.ZONA_GT).date().isoformat()
    print(f"Captura del {fecha} -- {len(activos)} producto(s)\n")

    if args.sin_red:
        for p in activos:
            print(f"  (sin-red) {p.id}")
        return 0

    if args.rehacer:
        ids = {p.id for p in activos}
        borradas = sum(
            alm.borrar_filas_de(arch, ids, fecha)
            for arch in (alm.CSV_PRECIOS, alm.CSV_DISPONIBILIDAD, alm.CSV_SUCURSALES)
        )
        print(f"--rehacer: {borradas} fila(s) de hoy eliminadas antes de recapturar.\n")

    ya_precios = alm.claves_existentes(
        alm.CSV_PRECIOS, ["id_producto", "fecha", "tipo_precio"])
    ya_disp = alm.claves_existentes(
        alm.CSV_DISPONIBILIDAD, ["id_producto", "fecha"])
    ya_suc = alm.claves_existentes(
        alm.CSV_SUCURSALES, ["id_producto", "fecha", "sucursal"])

    estado = alm.cargar_estado()
    sesion = intelaf.nueva_sesion()
    nuevas_precios: list[dict] = []
    nuevas_disp: list[dict] = []
    nuevas_suc: list[dict] = []
    alertas: list[dict] = []
    ok = fallos = 0

    for i, prod in enumerate(activos):
        if i:
            intelaf.pausa()
        marca_estado = estado.setdefault(prod.id, {})
        try:
            cap = intelaf.capturar(prod.id, sesion)
        except intelaf.ErrorIntelaf as e:
            fallos += 1
            racha = int(marca_estado.get("fallos_seguidos", 0)) + 1
            marca_estado.update(
                fallos_seguidos=racha,
                ultimo_error=str(e),
                ultimo_intento=fecha,
            )
            print(f"  FALLO  {prod.id:<22} {e}")
            if racha == FALLOS_PARA_ALERTAR and marca_estado.get("ok_alguna_vez"):
                alertas.append({
                    "id": prod.id,
                    "nombre": prod.nombre or prod.id,
                    "racha": racha,
                    "error": str(e),
                })
            continue

        ok += 1
        marca_estado.update(
            fallos_seguidos=0,
            ok_alguna_vez=True,
            ultimo_exito=fecha,
            ultimo_error=None,
        )

        # metadatos: se refrescan si el sitio los trae
        if cap.nombre:
            prod.nombre = cap.nombre
        prod.marca = prod.marca or cap.marca
        prod.categoria = prod.categoria or cap.categoria
        prod.mpn = prod.mpn or cap.mpn

        for fila in _fila_precios(cap, fecha):
            if (fila["id_producto"], fila["fecha"], fila["tipo_precio"]) not in ya_precios:
                nuevas_precios.append(fila)
        if (cap.slug, fecha) not in ya_disp:
            nuevas_disp.append(_fila_disponibilidad(cap, fecha))
        for fila in _filas_sucursales(cap, fecha):
            if (fila["id_producto"], fila["fecha"], fila["sucursal"]) not in ya_suc:
                nuevas_suc.append(fila)

        # Guarda el HTML crudo la primera vez (y si no se pudo leer stock),
        # para poder escribir el selector exacto despues sin perder historia.
        muestra = alm.DIR_MUESTRAS / f"{cap.slug}.html.gz"
        if not muestra.exists() or not cap.sucursales:
            intelaf.guardar_muestra(cap.html, cap.slug, alm.DIR_MUESTRAS)

        precios_txt = "  ".join(
            f"{etiqueta}=Q{monto:,.2f}" for etiqueta, monto in cap.precios.values()
        )
        print(f"  ok     {prod.id:<22} {precios_txt}  "
              f"[{len(cap.sucursales)} suc / {cap.total_unidades} u]")

    escritas = (
        alm.agregar_filas(alm.CSV_PRECIOS, nuevas_precios)
        + alm.agregar_filas(alm.CSV_DISPONIBILIDAD, nuevas_disp)
        + alm.agregar_filas(alm.CSV_SUCURSALES, nuevas_suc)
    )

    # el catalogo solo se reescribe si hubo al menos un exito
    if ok:
        por_id = {p.id: p for p in productos}
        for p in activos:
            if p.id in por_id:
                por_id[p.id] = p
            else:
                por_id[p.id] = p
        alm.guardar_catalogo(list(por_id.values()), maximo)
    alm.guardar_estado(estado)

    if alertas:
        DIR_SALIDA.mkdir(parents=True, exist_ok=True)
        (DIR_SALIDA / "alertas.json").write_text(
            json.dumps(alertas, indent=2, ensure_ascii=False), encoding="utf-8")

    print(f"\n{ok} ok, {fallos} con fallo, {escritas} fila(s) nueva(s).")
    # Falla el job solo si TODO fallo: un producto caido no debe tumbar la corrida.
    return 1 if (fallos and not ok) else 0


if __name__ == "__main__":
    raise SystemExit(main())