# Precios Intelaf

Captura diaria del precio y la disponibilidad de productos de
[intelaf.com](https://www.intelaf.com), con una gráfica precio/tiempo publicada
en GitHub Pages. Todo corre en el tier gratuito: Actions es ilimitado en
repositorios públicos y los datos viven en CSV versionados, sin base de datos.

## Cómo funciona

```
Issue (formulario)  →  workflow valida  →  productos.json
                                               ↓
        cron 00:17 GT  →  scripts/capturar.py  →  datos/*.csv  →  commit
                                               ↓
                                   index.html (GitHub Pages)
```

El sitio consume el endpoint `precios_stock_detallado/<código>`, un fragmento
de HTML que la página del producto pide por AJAX. Es más estable que scrapear
la página completa y no pasa por la regla de WAF que bloquea las peticiones
automatizadas al sitio principal.

## Puesta en marcha

1. Crea el repo **público** (los minutos de Actions solo son ilimitados ahí) y
   sube estos archivos.
2. **Settings → Pages**: *Deploy from a branch*, rama `main`, carpeta `/ (root)`.
3. **Settings → Actions → General → Workflow permissions**: *Read and write
   permissions*. Sin esto el workflow no puede commitear los datos.
4. Crea la etiqueta `scraper-roto` (se usa en las alertas) y deja que las
   etiquetas `producto`, `alta` y `baja` se creen solas con el primer issue.
5. Lanza la primera captura a mano desde **Actions → Captura diaria → Run
   workflow**, para no esperar a medianoche.

### En local

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
python scripts/gestionar_producto.py --accion agregar --cuerpo "https://www.intelaf.com/producto/audif-arg-525a"
python scripts/capturar.py
python -m http.server 8000     # abre http://localhost:8000
```

## Agregar y quitar productos

Desde la página (campo *Agregar un producto*) o abriendo un issue con la
plantilla. El workflow valida en cuatro capas y responde en el mismo issue:

1. el dominio es de Intelaf;
2. se puede extraer un código con forma válida;
3. **el endpoint devuelve precios** — no basta un HTTP 200: el sitio responde
   200 con un fragmento vacío para códigos que no existen, así que la
   validación es por contenido;
4. hay espacio bajo `max_productos`.

Quitar un producto lo marca `activo: false`, **no lo borra**: el histórico
sigue en los CSV y la serie continúa si lo reactivas.

## Los datos

| archivo | grano | columnas |
|---|---|---|
| `datos/precios.csv` | producto × fecha × tipo de precio | `id_producto, fecha, tipo_precio, etiqueta, precio, moneda, vigente_hasta, capturado_en` |
| `datos/disponibilidad.csv` | producto × fecha | `id_producto, fecha, envio_domicilio, en_bodega, en_transito, sucursales_con_stock, total_unidades, capturado_en` |
| `datos/sucursales.csv` | producto × fecha × sucursal | `id_producto, fecha, sucursal, cantidad` |

`tipo_precio` es la columna clave: hay dos precios simultáneos y su etiqueta
cambia por producto (`Precio normal` + `Precio PROMO` en unos, `Promo ARGOM` en
otros). Sin esa columna no se distingue «bajó el precio» de «apareció una
promoción». Cada archivo tiene una clave única, así que correr el job dos veces
el mismo día no duplica filas.

## Límites

No los impone GitHub, los impone la cortesía hacia Intelaf. `max_productos` está
en **150** en `productos.json`; a ~2 s por producto son unos 5 minutos de
ejecución y una carga despreciable para el servidor. Súbelo si lo necesitas,
pero sube también la pausa de `intelaf.PAUSA_SEGUNDOS`.

## Cuando el scraper se rompa

Se va a romper: Intelaf cambiará una clase CSS en algún momento. Por eso:

- si un producto que antes funcionaba falla **3 días seguidos**, el workflow
  abre un issue con la etiqueta `scraper-roto`;
- el HTML crudo se guarda comprimido en `muestras/<código>.html.gz` la primera
  vez que se captura cada producto y cada vez que no se pudo leer el stock.
  Eso permite escribir el selector correcto contra el markup real y reprocesar
  sin haber perdido historia.

### Pendiente: las sucursales

`intelaf._sucursales()` es **heurístico**: prueba filas de tabla y, si no, busca
nodos hoja numéricos. Está escrito sin ver el markup real de esa sección, así
que puede devolver lista vacía sin romper la captura de precios. Con el primer
`muestras/*.html.gz` que genere la captura, ese selector se reescribe exacto en
quince minutos y los datos viejos se reprocesan desde los snapshots.

## Migrar a Cloudflare Worker

El formulario de la página hoy abre un issue porque GitHub Pages es estático y
no puede escribir en el repo sin exponer un token. Para que el formulario
escriba directo, un Worker recibe el POST, guarda el token del lado del
servidor y dispara el workflow. Solo cambia `urlIssue()` en `index.html`; el
resto del pipeline queda igual.
