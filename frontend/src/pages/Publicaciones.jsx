import React, { useEffect, useState } from 'react';
import { PackagePlus, FileSpreadsheet, Download, AlertTriangle, Check, Loader2, History } from 'lucide-react';
import PageHeader from '../components/PageHeader';
import { pubProveedores, pubAnalizar, pubGenerar, pubReportes, pubDescargarReporte } from '../services/api';

// Cuerpo fijo de la descripción. Es el mismo texto de la plantilla real de Gaby:
// ella lo edita una vez por proveedor y no lo vuelve a tocar.
const DESCRIPCION_BASE_DEFAULT = `IMPORTANTE

1. ¿No estas seguro de que el producto sea el que estás buscando?, ¿tienes dudas de su compatibilidad, originalidad o función?

R: Nosotros te apoyamos con todas tus dudas en la sección de preguntas, por favor NO realices la compra si no estas seguro de que el producto es el que necesitas, realiza todas las preguntas que consideres pertinentes antes de realizar la compra.

2. ¿Realizaste la compra pero no estas conforme con el producto?
R: ¡Contáctanos! por medio del chat de la compra, estamos para apoyarte en todo lo que necesites, por favor NO devuelvas el producto sin antes habernos contactado, te responderemos lo más pronto posible.

Horarios de atención: Lun-Vie 08:30 a 5:30 y Sábados de 8:00 a 4:00

BENEFICIOS DE COMPRAR EN LA TIENDA OFICIAL RELUVSA:
RELUVSA es la marca más reconocida de Autopartes en México, manejamos los productos más novedosos, la mayor variedad y una calidad excelente. El mercado de los accesorios para autos es muy amplio y existen muchos productos sin marca o piratas, nosotros te garantizamos los mejores productos del mercado 100% originales con el respaldo y la calidad que solo RELUVSA puede ofrecerte. Tú compra está completamente protegida.

¡GARANTÍA DE SATISFACCIÓN TOTAL!
Si el producto no satisface tus expectativas la devolución es ¡Gratis!

FACTURACIÓN
Contamos con un Sistema de auto-facturación, al momento de recibir tu producto te llegará un enlace para poder realizarla.

Todas las aplicaciones son referenciales, se debe validar físicamente el producto.`;

// Amazon: descripción total ≤ 2,000 caracteres y sin promociones ni datos de contacto
// (políticas de Amazon). Por eso tiene su propio texto base, corto y neutro.
const DESCRIPCION_BASE_AMAZON = `Todas las aplicaciones son referenciales: verifica año, modelo y motor de tu vehículo antes de comprar. Contamos con facturación.`;

const MESES_CORTOS = ['ene', 'feb', 'mar', 'abr', 'may', 'jun', 'jul', 'ago', 'sep', 'oct', 'nov', 'dic'];

// '2026-12-11T10:32:05' -> '11 dic 2026, 10:32'
function fechaHoraCorta(iso) {
  if (!iso) return '—';
  const m = String(iso).match(/^(\d{4})-(\d{2})-(\d{2})(?:[T ](\d{2}):(\d{2}))?/);
  if (!m) return iso;
  const [, anio, mes, dia, hh, mm] = m;
  const fecha = `${parseInt(dia, 10)} ${MESES_CORTOS[parseInt(mes, 10) - 1]} ${anio}`;
  return hh ? `${fecha}, ${hh}:${mm}` : fecha;
}

function descargarBlob(data, nombre) {
  const url = URL.createObjectURL(new Blob([data]));
  const a = document.createElement('a');
  a.href = url;
  a.download = nombre;
  a.click();
  URL.revokeObjectURL(url);
}

function Campo({ label, hint, children }) {
  return (
    <label className="block">
      <span className="text-sm font-medium">{label}</span>
      {hint && <span className="block text-xs text-notion-text-secondary mb-1">{hint}</span>}
      {children}
    </label>
  );
}

const inputCls = 'w-full px-3 py-2 border border-notion-border rounded-lg text-sm mt-1';

export default function Publicaciones() {
  const [soportados, setSoportados] = useState([]);
  const [marcas, setMarcas] = useState({});
  const [nombres, setNombres] = useState({});
  const [envioPendiente, setEnvioPendiente] = useState(false);
  const [proveedor, setProveedor] = useState('KG');
  const [tipoAg, setTipoAg] = useState('kits');
  // VAZLO: piezas individuales o Kits VAZLO (docs/kits-vazlo-portal.md).
  const [tipoVazlo, setTipoVazlo] = useState('individuales');
  const esKitsVazlo = proveedor === 'VAZLO' && tipoVazlo === 'kits';
  // Destino de la plantilla: Mercado Libre (default) o Amazon (docs/amazon-publicaciones-masivas.md).
  const [destino, setDestino] = useState('ml');
  const esAmazon = destino === 'amazon';
  const [plantillaAmazon, setPlantillaAmazon] = useState(null);
  const [amazonCfg, setAmazonCfg] = useState({
    nodo: '', tiempo_tramitacion: 3, descripcion_base: DESCRIPCION_BASE_AMAZON,
  });
  const [catalogo, setCatalogo] = useState(null);
  const [publicacionesML, setPublicacionesML] = useState(null);
  const [imagenesCauplas, setImagenesCauplas] = useState(null);
  const [imagenesAg, setImagenesAg] = useState(null);
  const [imagenesVazlo, setImagenesVazlo] = useState(null);

  const [analisis, setAnalisis] = useState(null);
  const [lineasSel, setLineasSel] = useState([]);
  const [sistemasSel, setSistemasSel] = useState([]);
  const [cargando, setCargando] = useState(false);
  const [generando, setGenerando] = useState(false);
  const [error, setError] = useState(null);
  const [resultadoImagenes, setResultadoImagenes] = useState(null);
  const [reportes, setReportes] = useState([]);
  const [retencionDias, setRetencionDias] = useState(30);
  const [cargandoReportes, setCargandoReportes] = useState(false);
  const [descargandoId, setDescargandoId] = useState(null);
  const [errorReportes, setErrorReportes] = useState(null);

  const cargarReportes = () => {
    setCargandoReportes(true);
    pubReportes()
      .then(({ data }) => {
        setReportes(data.reportes || []);
        setRetencionDias(data.retencion_dias || 30);
        setErrorReportes(null);
      })
      .catch(() => setErrorReportes('No pude cargar el historial de reportes.'))
      .finally(() => setCargandoReportes(false));
  };

  const descargarReporte = async (reporte) => {
    setDescargandoId(reporte.id); setErrorReportes(null);
    try {
      const { data } = await pubDescargarReporte(reporte.id);
      descargarBlob(data, reporte.nombre_archivo);
      cargarReportes();
    } catch (err) {
      let detalle = 'No pude descargar el reporte.';
      try { detalle = JSON.parse(await err.response.data.text()).detail || detalle; } catch (_) {}
      setErrorReportes(detalle);
    } finally {
      setDescargandoId(null);
    }
  };

  const [config, setConfig] = useState({
    marca: '', categoria_ml: '',
    iva: 0.16, utilidad: 0.5, comision_ml: 0.13, envio: 0, tipo_cambio_usd: 18.50,
    descripcion_base: DESCRIPCION_BASE_DEFAULT,
  });

  useEffect(() => {
    pubProveedores()
      .then(({ data }) => {
        setSoportados(data.soportados || []);
        setMarcas(data.marcas || {});
        setNombres(data.nombres || {});
        setEnvioPendiente(!!data.envio_pendiente);
        if (data.soportados?.length) {
          // Mantiene KG como punto de partida histórico; AG exige dos archivos.
          const inicial = data.soportados.includes('KG') ? 'KG' : data.soportados[0];
          setProveedor(inicial);
          setConfig((prev) => ({ ...prev, marca: data.marcas?.[inicial] || '' }));
        }
      })
      .catch(() => {});
    cargarReportes();
  }, []);

  const analizar = async () => {
    if (!catalogo) return;
    setCargando(true); setError(null); setAnalisis(null); setLineasSel([]); setSistemasSel([]);
    try {
      const { data } = await pubAnalizar(proveedor, catalogo, esAmazon ? null : publicacionesML, imagenesCauplas, imagenesAg, tipoAg, imagenesVazlo,
        proveedor === 'VAZLO' ? tipoVazlo : '', destino, esAmazon ? plantillaAmazon : null);
      setAnalisis(data);
    } catch (err) {
      setError(err.response?.data?.detail || 'No pude analizar el catálogo.');
    } finally {
      setCargando(false);
    }
  };

  const generar = async () => {
    if (!catalogo) return;
    setGenerando(true); setError(null); setResultadoImagenes(null);
    try {
      const respuesta = await pubGenerar({
        codigo_bodega: proveedor,
        catalogo,
        publicaciones_ml: publicacionesML,
        imagenes_cauplas: imagenesCauplas,
        imagenes_ag: imagenesAg,
        imagenes_vazlo: imagenesVazlo,
        tipo_ag: tipoAg,
        tipo_vazlo: proveedor === 'VAZLO' ? tipoVazlo : null,
        lineas: lineasSel.length ? JSON.stringify(lineasSel) : '',
        sistemas: sistemasSel.length ? JSON.stringify(sistemasSel) : '',
        solo_faltantes: true,
        ...config,
        ...(esAmazon ? {
          marketplace: 'amazon',
          publicaciones_ml: null,
          plantilla_amazon: plantillaAmazon,
          nodo_amazon: amazonCfg.nodo,
          tiempo_tramitacion: amazonCfg.tiempo_tramitacion,
          descripcion_base: amazonCfg.descripcion_base,
          categoria_ml: '',
          envio: 0,
        } : {}),
      });
      const { data } = respuesta;
      descargarBlob(data, esAmazon
        ? `amazon_${proveedor.toLowerCase()}.xlsx`
        : `publicaciones_${proveedor.toLowerCase()}${esKitsVazlo ? '_kits' : ''}.xlsx`);
      cargarReportes();
      const revisadas = Number(respuesta.headers['x-imagenes-revisadas'] || 0);
      if (revisadas) {
        setResultadoImagenes({
          revisadas,
          validas: Number(respuesta.headers['x-imagenes-validas'] || 0),
          eliminadas: Number(respuesta.headers['x-imagenes-eliminadas'] || 0),
          noDisponibles: Number(respuesta.headers['x-imagenes-no-disponibles'] || 0),
          resolucionInsuficiente: Number(respuesta.headers['x-imagenes-resolucion-insuficiente'] || 0),
          dominioNoAutorizado: Number(respuesta.headers['x-imagenes-dominio-no-autorizado'] || 0),
          formatoNoVerificable: Number(respuesta.headers['x-imagenes-formato-no-verificable'] || 0),
          minimoPixeles: Number(respuesta.headers['x-imagenes-minimo-pixeles'] || 1200),
        });
      }
    } catch (err) {
      // El error viene como Blob porque pedimos responseType blob.
      let detalle = 'No pude generar la plantilla.';
      try { detalle = JSON.parse(await err.response.data.text()).detail || detalle; } catch (_) {}
      setError(detalle);
    } finally {
      setGenerando(false);
    }
  };

  const toggleLinea = (linea) =>
    setLineasSel((prev) =>
      prev.includes(linea) ? prev.filter((l) => l !== linea) : [...prev, linea]);
  const toggleSistema = (sistema) =>
    setSistemasSel((prev) => prev.includes(sistema)
      ? prev.filter((s) => s !== sistema) : [...prev, sistema]);

  const cambiarDestino = (valor) => {
    setDestino(valor);
    setAnalisis(null);
    setLineasSel([]);
    setSistemasSel([]);
    setResultadoImagenes(null);
    if (valor === 'amazon' && tipoVazlo === 'kits') setTipoVazlo('individuales');
    // Comisión default de cada canal (editable): ML 13 %, Amazon 15 %.
    setConfig((prev) => ({ ...prev, comision_ml: valor === 'amazon' ? 0.15 : 0.13 }));
  };

  const cambiarProveedor = (codigo) => {
    setProveedor(codigo);
    setAnalisis(null);
    setLineasSel([]);
    setSistemasSel([]);
    setImagenesCauplas(null);
    setImagenesAg(null);
    setImagenesVazlo(null);
    setConfig((prev) => ({ ...prev, marca: marcas[codigo] || '' }));
  };

  const publicacionesElegidas = analisis && esAmazon
    ? (lineasSel.length
      ? analisis.por_linea.filter((l) => lineasSel.includes(l.linea)).reduce((s, l) => s + (l.publicaciones_faltantes || 0), 0)
      : sistemasSel.length
        ? (analisis.por_sistema || []).filter((x) => sistemasSel.includes(x.sistema)).reduce((s, x) => s + (x.publicaciones_faltantes || 0), 0)
        : (analisis.fichas_estimadas || 0))
    : analisis
    ? (lineasSel.length || sistemasSel.length ? analisis.variantes_faltantes :
      analisis.por_linea.reduce((s, l) => s + (l.publicaciones_faltantes ?? l.piezas), 0))
    : 0;
  const productosVisibles = analisis?.formato === 'master_kims' && sistemasSel.length
    ? new Set((analisis.por_sistema || [])
        .filter((s) => sistemasSel.includes(s.sistema))
        .flatMap((s) => s.productos || []))
    : null;

  return (
    <div>
      <PageHeader
        title="Publicaciones masivas"
        subtitle="Convierte el catálogo de un proveedor en la plantilla lista para subir a Mercado Libre o Amazon"
      />

      {error && (
        <div className="mb-4 p-3 bg-red-50 text-danger rounded-lg text-sm flex gap-2">
          <AlertTriangle size={16} className="shrink-0 mt-0.5" /> {error}
        </div>
      )}

      {/* PASO 1 — cargar */}
      <div className="bg-white rounded-xl border border-notion-border p-5 mb-4">
        <div className="flex items-center gap-2 mb-4">
          <span className="w-6 h-6 rounded-full bg-reluvsa-black text-reluvsa-yellow text-xs font-bold flex items-center justify-center">1</span>
          <h3 className="font-semibold">Elige el proveedor y carga su catálogo</h3>
        </div>

        <div className="mb-4">
          <span className="text-sm font-medium">Destino</span>
          <span className="block text-xs text-notion-text-secondary mb-2">
            {esAmazon
              ? 'Amazon: una ficha por SKU; las compatibilidades van dentro de la ficha.'
              : 'Mercado Libre: una publicación por compatibilidad.'}
          </span>
          <div className="inline-flex rounded-lg border border-notion-border overflow-hidden">
            {[['ml', 'Mercado Libre'], ['amazon', 'Amazon']].map(([valor, etiqueta]) => (
              <button key={valor} onClick={() => cambiarDestino(valor)}
                      className={`px-4 py-2 text-sm font-semibold ${destino === valor
                        ? 'bg-reluvsa-black text-reluvsa-yellow' : 'bg-white hover:bg-notion-bg'}`}>
                {etiqueta}
              </button>
            ))}
          </div>
        </div>

        <div className="grid md:grid-cols-3 gap-4">
          <Campo label="Proveedor" hint="Cada uno manda su información distinta">
            <select value={proveedor} onChange={(e) => cambiarProveedor(e.target.value)} className={inputCls}>
              {soportados.map((p) => <option key={p} value={p}>{nombres[p] || p}</option>)}
            </select>
          </Campo>

          {proveedor === 'AG' && (
            <Campo label="Formato de catálogo AG">
              <select value={tipoAg} onChange={(e) => { setTipoAg(e.target.value); setCatalogo(null); setAnalisis(null); }} className={inputCls}>
                <option value="kits">Kits AG</option>
                <option value="individuales">Productos individuales AG</option>
              </select>
            </Campo>
          )}

          {proveedor === 'VAZLO' && (
            <Campo label="Qué quieres publicar" hint={tipoVazlo === 'kits'
              ? 'Kits armados con la regla aprobada por RELUVSA (mismo master y mismas fotos)'
              : 'Una publicación por pieza y rango de años'}>
              <select value={tipoVazlo} onChange={(e) => { setTipoVazlo(e.target.value); setAnalisis(null); setLineasSel([]); }} className={inputCls}>
                <option value="individuales">Piezas individuales VAZLO</option>
                {!esAmazon && <option value="kits">Kits VAZLO</option>}
              </select>
            </Campo>
          )}

          <Campo label={proveedor === 'AG' ? (tipoAg === 'kits' ? 'Catálogo de kits AG' : 'Catálogo de productos individuales AG') : 'Catálogo del proveedor'}
                 hint={proveedor === 'AG' ? (tipoAg === 'kits' ? 'Combos por aplicaciones AG.xlsx; Código, Producto, Aplicación, años, Stock y Precio' : 'Master AG.xlsx; catálogo individual con equivalencias y compatibilidades') : proveedor === 'VAZLO' ? (tipoVazlo === 'kits' ? 'MASTER VAZLO.xlsx; sólo la primera pestaña. Para los kits, Precio (costo sin IVA) y Existencias son obligatorios en cada pieza: un kit con una pieza sin ellos no se crea' : 'MASTER VAZLO.xlsx; sólo la primera pestaña: Marca, Modelo, Cilindraje, Años, Posición, Línea, Producto (SKU), Descripción, Notas Esp, Precio y Existencias') : proveedor === 'SPR' ? 'MASIVO SPR.xlsx tal cual, con sus 4 pestañas: Aplicaciones, Propiedades (precio y existencias), OEMs y Conversiones' : 'El Excel con sus claves y precios'}>
            <input type="file" accept=".xlsx" className="w-full text-sm mt-2"
                   onChange={(e) => setCatalogo(e.target.files?.[0] || null)} />
          </Campo>

          {esAmazon ? (
            <Campo label="Plantilla de Amazon (.xlsx)" hint="Descárgala de Seller Central (Agregar productos mediante carga, Autopartes) y súbela sin modificar; obligatoria">
              <input type="file" accept=".xlsx" className="w-full text-sm mt-2"
                     onChange={(e) => { setPlantillaAmazon(e.target.files?.[0] || null); setAnalisis(null); }} />
            </Campo>
          ) : (
            <Campo label="Publicaciones ML (opcional)" hint="Para saber qué ya está publicado">
              <input type="file" accept=".xlsx" className="w-full text-sm mt-2"
                     onChange={(e) => setPublicacionesML(e.target.files?.[0] || null)} />
            </Campo>
          )}

          {proveedor === 'CAUPLAS' && (
            <Campo label="Archivo de imágenes CAUPLAS (.csv)" hint="Export de ImageKit con las columnas Name y URL; obligatorio">
              <input type="file" accept=".csv,text/csv" className="w-full text-sm mt-2"
                     onChange={(e) => setImagenesCauplas(e.target.files?.[0] || null)} />
            </Campo>
          )}
          {proveedor === 'AG' && (
            <Campo label="Archivo de fotos AG" hint={`Libro FOTOS AG.xlsx; obligatorio. ${tipoAg === 'kits' ? 'Los kits cruzan por código completo' : 'Los productos cruzan por SKU y número de imagen'}, hasta 10 fotos`}>
              <input type="file" accept=".xlsx" className="w-full text-sm mt-2"
                     onChange={(e) => setImagenesAg(e.target.files?.[0] || null)} />
            </Campo>
          )}
          {proveedor === 'VAZLO' && (
            <Campo label="Archivo de fotos VAZLO (opcional)" hint="Export de AutoAzur con NOMBRE y URL (imagenes-vazlo.xlsx). Sólo se usan las fotos de la carpeta VAZLO, cruzadas por SKU completo">
              <input type="file" accept=".xlsx" className="w-full text-sm mt-2"
                     onChange={(e) => { setImagenesVazlo(e.target.files?.[0] || null); setAnalisis(null); }} />
            </Campo>
          )}
        </div>

        <button onClick={analizar} disabled={!catalogo || (proveedor === 'CAUPLAS' && !imagenesCauplas) || (proveedor === 'AG' && !imagenesAg) || (esAmazon && !plantillaAmazon) || cargando}
                className="mt-4 px-4 py-2 bg-reluvsa-black text-reluvsa-yellow rounded-lg text-sm font-semibold hover:bg-gray-800 disabled:opacity-50 flex items-center gap-2">
          {cargando ? <Loader2 size={16} className="animate-spin" /> : <FileSpreadsheet size={16} />}
          {cargando ? 'Analizando…' : 'Analizar catálogo'}
        </button>
      </div>

      {/* PASO 2 — el cruce */}
      {analisis && (
        <div className="bg-white rounded-xl border border-notion-border p-5 mb-4">
          <div className="flex items-center gap-2 mb-4">
            <span className="w-6 h-6 rounded-full bg-reluvsa-black text-reluvsa-yellow text-xs font-bold flex items-center justify-center">2</span>
            <h3 className="font-semibold">{esAmazon ? 'Qué se va a publicar en Amazon' : 'Qué falta publicar'}</h3>
          </div>

          <div className="grid grid-cols-2 md:grid-cols-4 gap-3 mb-4">
            {(esAmazon ? [
              ['Filas del master', analisis.filas_master ?? analisis.total_catalogo, ''],
              ['SKU únicos', analisis.sku_unicos ?? analisis.total_catalogo, ''],
              ['Fichas a generar', analisis.fichas_estimadas ?? 0, 'text-success font-bold'],
              ['Por corregir (título > 75)', analisis.por_corregir ?? 0, 'text-reluvsa-red'],
              ['Compatibilidades por revisar', analisis.por_revisar ?? 0, 'text-reluvsa-red'],
              ['Con código de barras', analisis.con_gtin ?? 0, 'text-success'],
              ['Exento de GTIN', analisis.sin_gtin ?? 0, ''],
              ['Sin precio', analisis.sin_precio ?? 0, ''],
            ] : [
              ['Filas del master', analisis.filas_master ?? analisis.total_catalogo, ''],
              ['SKU únicos', analisis.sku_unicos ?? analisis.total_catalogo, ''],
              ['Compatibilidades válidas', analisis.compatibilidades_validas ?? analisis.total_catalogo, 'text-success'],
              ['Compatibilidades inválidas', analisis.compatibilidades_invalidas ?? 0, 'text-reluvsa-red'],
              ...(analisis.formato === 'master_cauplas'
                ? [['Compatibilidades universales', analisis.universales ?? 0, 'text-success']]
                : []),
              ['Variantes estimadas', analisis.variantes_estimadas ?? analisis.publicaciones_estimadas, ''],
              ['Variantes existentes', analisis.variantes_existentes ?? analisis.ya_publicadas, 'text-success'],
              ['Variantes faltantes', analisis.variantes_faltantes ?? analisis.faltantes, 'text-reluvsa-red font-bold'],
              ['Duplicados descartados', (analisis.duplicados_descartados ?? 0) + (analisis.variantes_deduplicadas ?? 0), ''],
            ]).map(([label, valor, cls]) => (
              <div key={label} className="bg-notion-bg rounded-lg p-3">
                <p className="text-xs text-notion-text-secondary">{label}</p>
                <p className={`text-2xl font-semibold ${cls}`}>{valor.toLocaleString('es-MX')}</p>
              </div>
            ))}
          </div>

          {esAmazon && (
            <div className="mb-3 p-3 bg-notion-bg rounded-lg text-xs text-notion-text-secondary space-y-1">
              <p><strong>Amazon genera una ficha por SKU</strong> (el SKU no se puede repetir y las fichas
                duplicadas están prohibidas). El título admite 75 caracteres: marca + producto +
                «Compatible para» + vehículo + motor + años. Las 5 viñetas llevan sólo compatibilidades
                y la descripción todo lo demás.</p>
              <p>Si los vehículos no caben en las viñetas, siguen en la descripción. La hoja
                «Revisar compatibilidades» lista esas fichas y dónde quedó cada vehículo
                {(analisis.vehiculos_sin_lugar ?? 0) > 0
                  ? ` (${analisis.vehiculos_sin_lugar.toLocaleString('es-MX')} no cupieron en la ficha)` : ''}.
                Los títulos que no caben van a «Por corregir (no subir)». Todavía no se cruza contra lo ya publicado en Amazon.</p>
            </div>
          )}

          {esAmazon && (analisis.marcas_no_registradas || []).length > 0 && (
            <div className="mb-3 p-3 bg-amber-50 text-amber-800 rounded-lg text-xs flex gap-2">
              <AlertTriangle size={14} className="shrink-0 mt-0.5" />
              <span>La plantilla de tu cuenta sólo acepta hoy estas marcas: las fichas con
                {' '}<strong>{analisis.marcas_no_registradas.join(', ')}</strong> serán rechazadas hasta que
                la marca esté dada de alta en Seller Central.</span>
            </div>
          )}

          {esAmazon && analisis.sin_gtin > 0 && (
            <div className="mb-3 p-3 bg-amber-50 text-amber-800 rounded-lg text-xs flex gap-2">
              <AlertTriangle size={14} className="shrink-0 mt-0.5" />
              <span><strong>{analisis.sin_gtin.toLocaleString('es-MX')} fichas salen como «Exento de GTIN»</strong>
                {' '}(el master no trae código de barras válido). Amazon las acepta sólo si la marca tiene la
                exención aprobada en Seller Central.</span>
            </div>
          )}

          {!esAmazon && !analisis.cruce_realizado && (
            <div className="mb-3 p-3 bg-amber-50 text-amber-800 rounded-lg text-xs">
              No cargaste el reporte de Publicaciones de ML, así que <strong>no se pudo cruzar</strong>:
              se está contando todo el catálogo como faltante.
            </div>
          )}

          {analisis.precio_presente === false && (
            <div className="mb-3 p-3 bg-amber-50 text-amber-800 rounded-lg text-xs flex gap-2">
              <AlertTriangle size={14} className="shrink-0 mt-0.5" />
              <span>El master no trae la columna <strong>Precio</strong>. La plantilla sí se puede
                generar, pero las celdas de precio quedarán vacías para revisión manual.</span>
            </div>
          )}

          {analisis.sku_sin_precio > 0 && (
            <div className="mb-3 p-3 bg-amber-50 text-amber-800 rounded-lg text-xs flex gap-2">
              <AlertTriangle size={14} className="shrink-0 mt-0.5" />
              <span><strong>{analisis.sku_sin_precio.toLocaleString('es-MX')} SKU no tienen un costo utilizable.</strong>{' '}
                Su Precio y Envío Gratis quedarán vacíos, nunca en cero.</span>
            </div>
          )}

          {analisis.sku_precio_inconsistente > 0 && (
            <div className="mb-3 p-3 bg-amber-50 text-amber-800 rounded-lg text-xs flex gap-2">
              <AlertTriangle size={14} className="shrink-0 mt-0.5" />
              <span><strong>{analisis.sku_precio_inconsistente.toLocaleString('es-MX')} SKU traen costos distintos.</strong>{' '}
                No se eligió uno arbitrariamente; sus precios quedarán vacíos.</span>
            </div>
          )}

          {analisis.aplicaciones_truncadas > 0 && (
            <div className="mb-3 p-3 bg-amber-50 text-amber-800 rounded-lg text-xs flex gap-2">
              <AlertTriangle size={14} className="shrink-0 mt-0.5" />
              <span>
                <strong>{analisis.aplicaciones_truncadas} aplicaciones vienen cortadas</strong> en el
                catálogo del proveedor (su archivo recorta la celda). Se excluyen para no publicar
                piezas diciendo que sirven para menos autos de los que sirven. Pídele el catálogo completo.
              </span>
            </div>
          )}

          {analisis.formato === 'master_cauplas' && (
            <div className="mb-3 p-3 bg-notion-bg rounded-lg text-xs text-notion-text-secondary">
              CAUPLAS consolida automáticamente equivalencias por marca, OEM y medidas para
              mangueras. Sus imágenes se cruzan por SKU desde el CSV de ImageKit.
            </div>
          )}

          {analisis.formato === 'master_kims' && (
            <div className="mb-3 p-3 bg-notion-bg rounded-lg text-xs text-notion-text-secondary">
              KIMS excluye el SKU completo cuando stock o precio USD son cero, negativos,
              inválidos o inconsistentes. La marca se toma directamente del catálogo.
            </div>
          )}

          {analisis.formato === 'master_gonher' && (
            <div className="mb-3 p-3 bg-notion-bg rounded-lg text-xs text-notion-text-secondary">
              GONHER procesa únicamente la hoja de aplicaciones Gonher; la hoja GC no se procesa.
              El stock y las imágenes se completan manualmente después de generar la plantilla.
            </div>
          )}
          {analisis.formato === 'master_vazlo' && (
            <div className="mb-3 p-3 bg-notion-bg rounded-lg text-xs text-notion-text-secondary">
              VAZLO procesa sólo la primera pestaña del master y genera una publicación por rango de
              años (sin desglose por año). Precio (K) y Existencias (L) son
              opcionales: si vienen vacías, Precio y Cantidad quedan vacíos para captura manual.
              {analisis.fotos ? 'Las fotos salen del archivo de fotos VAZLO.' : 'Sin archivo de fotos, las imágenes se capturan a mano.'}
            </div>
          )}
          {analisis.formato === 'kits_vazlo' && analisis.kits && (
            <div className="mb-3 p-3 bg-notion-bg rounded-lg text-xs text-notion-text-secondary space-y-1">
              <p>
                <strong>{analisis.kits.total.toLocaleString('es-MX')} kits</strong> armados con la regla aprobada
                (marca + modelo + año + cilindraje + línea, separados por versión). Cada kit conserva su código KVZ
                para siempre{analisis.kits.codigos_nuevos ? `; ${analisis.kits.codigos_nuevos.toLocaleString('es-MX')} códigos nuevos se registrarán al generar` : ''}.
              </p>
              <p>
                <strong>{analisis.kits.por_revisar.toLocaleString('es-MX')} kits por revisar</strong> ({analisis.kits.publicaciones_por_revisar.toLocaleString('es-MX')} publicaciones)
                traen dos piezas posibles en una misma posición: van a la hoja «Kits por revisar», no a Publicaciones.
                {' '}{analisis.kits.titulos_por_corregir.toLocaleString('es-MX')} títulos pasan de 60 caracteres y van a «Títulos por corregir».
              </p>
              <p>
                <strong>Precio</strong> = suma del costo de las piezas × su cantidad en el kit, con la fórmula de abajo
                (IVA, utilidad, envío y comisión). <strong>Cantidad</strong> = kits que se pueden armar: manda la pieza con menos stock.
                {analisis.kits.excluidos_sin_datos > 0 && (
                  <> <strong>{analisis.kits.excluidos_sin_datos.toLocaleString('es-MX')} kits no se crearon</strong> porque
                  a alguna pieza le falta Precio o Existencias ({analisis.kits.piezas_sin_datos.toLocaleString('es-MX')} piezas;
                  la lista está en «Registros excluidos»).</>
                )}
              </p>
              <p>
                Fotos: {analisis.kits.kits_con_todas.toLocaleString('es-MX')} kits con
                todas, {analisis.kits.kits_con_algunas.toLocaleString('es-MX')} con algunas y {analisis.kits.kits_sin_foto.toLocaleString('es-MX')} sin foto.
                Al generar, las piezas de cada kit se cargan al Módulo 1 para que las facturas de VAZLO crucen.
              </p>
              <p>
                El archivo trae la pestaña «Componentes de kits» (una fila por pieza de cada kit, con filtros)
                y «Kits por revisar» suma la columna COMPONENTES.
              </p>
            </div>
          )}
          {analisis.formato === 'master_spr' && (
            <div className="mb-3 p-3 bg-notion-bg rounded-lg text-xs text-notion-text-secondary">
              SPR lee las 4 pestañas del archivo sin unificarlas: Aplicaciones genera una publicación por
              cada año y otra con el rango completo; Propiedades aporta especificaciones, precio y existencias; OEMs y Conversiones
              van a la descripción. La marca de cada publicación es la EMPRESA del SKU (Partech, Rodatech o
              Shark). Los SKU con existencias #N/A o sin Propiedades se excluyen y aparecen abajo. Todo el
              archivo da más de 200 mil publicaciones: si la descarga tarda o falla, genera por línea.
            </div>
          )}
          {analisis.formato === 'master_ag' && (
            <div className="mb-3 p-3 bg-notion-bg rounded-lg text-xs text-notion-text-secondary">
              {tipoAg === 'kits'
                ? 'Kits AG toma los combos de Combos por aplicaciones AG.xlsx. Consolida componentes y aplicaciones por Código; Stock y Precio deben ser únicos por SKU. Las fotos se relacionan por código completo desde FOTOS AG.xlsx.'
                : 'Productos individuales AG procesa Master AG.xlsx y conserva equivalencias, compatibilidades, stock y fotos por SKU desde FOTOS AG.xlsx.'}
            </div>
          )}

          {analisis.fotos && (
            <div className="mb-3 p-3 bg-blue-50 text-blue-900 rounded-lg text-xs">
              <strong>Fotos {analisis.formato === 'master_ag' ? 'AG' : ['master_vazlo', 'kits_vazlo'].includes(analisis.formato) ? 'VAZLO' : 'CAUPLAS'}:</strong> {analisis.fotos.skus_con_fotos.toLocaleString('es-MX')} SKU con fotos,
              {' '}{analisis.fotos.urls_detectadas.toLocaleString('es-MX')} URLs detectadas y
              {' '}{analisis.fotos.urls_validas.toLocaleString('es-MX')} cruzadas.
              {' '}{analisis.fotos.urls_omitidas.toLocaleString('es-MX')} omitidas
              {' '}({analisis.fotos.urls_sin_match.toLocaleString('es-MX')} sin match{analisis.fotos.urls_otra_carpeta ? `, ${analisis.fotos.urls_otra_carpeta.toLocaleString('es-MX')} de otras carpetas` : ''}) y
              {' '}{analisis.fotos.sku_master_sin_foto.toLocaleString('es-MX')} SKU del master sin foto.
              <span className="block mt-1">Las URLs se validarán al descargar: HTTPS, {analisis.formato === 'master_ag' ? 'bucket autorizado' : ['master_vazlo', 'kits_vazlo'].includes(analisis.formato) ? 'almacenamiento de AutoAzur' : 'ImageKit'}, archivo de imagen y mínimo {(analisis.fotos.minimo_pixeles || 1200)}×{(analisis.fotos.minimo_pixeles || 1200)}.</span>
            </div>
          )}

          {analisis.formato === 'master_kims' && <>
            <p className="text-sm font-medium mb-2">1. Filtra por sistema
              <span className="text-notion-text-secondary font-normal"> — ninguno = todos</span>
            </p>
            <div className="flex flex-wrap gap-2 max-h-40 overflow-y-auto mb-4">
              {(analisis.por_sistema || []).map(({ sistema, piezas, productos }) => (
                <button key={sistema} onClick={() => toggleSistema(sistema)}
                        className={`px-3 py-1.5 rounded-lg text-xs border ${sistemasSel.includes(sistema)
                          ? 'bg-reluvsa-black text-reluvsa-yellow border-reluvsa-black'
                          : 'bg-white border-notion-border hover:bg-notion-bg'}`}>
                  {sistemasSel.includes(sistema) && <Check size={12} className="inline mr-1" />}
                  {sistema} <span className="opacity-60">({piezas} SKU · {productos.length} productos)</span>
                </button>
              ))}
            </div>
          </>}
          <p className="text-sm font-medium mb-2">
            {analisis.formato === 'master_kims' ? '2. Filtra por producto' : 'Filtra por categoría de producto para trabajar por tandas'}
            <span className="text-notion-text-secondary font-normal"> — ninguna seleccionada = todas</span>
          </p>
          <div className="flex flex-wrap gap-2 max-h-52 overflow-y-auto">
            {analisis.por_linea
              .filter(({ linea }) => !productosVisibles || productosVisibles.has(linea))
              .map(({ linea, piezas, compatibilidades, publicaciones_faltantes }) => (
              <button key={linea} onClick={() => toggleLinea(linea)}
                      className={`px-3 py-1.5 rounded-lg text-xs border transition-colors ${
                        lineasSel.includes(linea)
                          ? 'bg-reluvsa-black text-reluvsa-yellow border-reluvsa-black'
                          : 'bg-white border-notion-border hover:bg-notion-bg'}`}>
                {lineasSel.includes(linea) && <Check size={12} className="inline mr-1" />}
                {linea} <span className="opacity-60">({piezas} {analisis.formato === 'kits_vazlo' ? 'kits' : 'SKU'} · {compatibilidades ?? piezas} compat. · {publicaciones_faltantes ?? piezas} pub.)</span>
              </button>
            ))}
          </div>

          {(analisis.errores_total > 0 || analisis.variantes_excluidas > 0) && (
            <div className="mt-5 border border-red-200 rounded-lg overflow-hidden">
              <div className="px-3 py-2 bg-red-50 text-red-800 text-sm font-semibold">
                Registros excluidos ({analisis.errores_total?.toLocaleString('es-MX')})
              </div>
              <div className="max-h-64 overflow-auto">
                {(analisis.errores || []).map((e, i) => (
                  <div key={`${e.fila}-${i}`} className="px-3 py-2 border-t border-red-100 text-xs grid md:grid-cols-[70px_140px_1fr] gap-2">
                    <span>Fila {e.fila ?? '—'}</span><span className="font-mono">{e.clave || 'Sin clave'}</span>
                    <span>{[e.armadora, e.modelo, e.anio].filter(Boolean).join(' · ')}{e.titulo ? `«${e.titulo}» (${e.titulo.length})` : ''} — <strong>{e.motivo}</strong></span>
                  </div>
                ))}
              </div>
              {analisis.errores_total > (analisis.errores || []).length && (
                <p className="px-3 py-2 text-xs text-notion-text-secondary">Se muestran los primeros {(analisis.errores || []).length}; el total completo se conserva en la métrica.</p>
              )}
            </div>
          )}
        </div>
      )}

      {/* PASO 3 — generar */}
      {analisis && (
        <div className="bg-white rounded-xl border border-notion-border p-5">
          <div className="flex items-center gap-2 mb-4">
            <span className="w-6 h-6 rounded-full bg-reluvsa-black text-reluvsa-yellow text-xs font-bold flex items-center justify-center">3</span>
            <h3 className="font-semibold">{esAmazon ? 'Genera la plantilla de Amazon' : 'Genera la plantilla'}</h3>
          </div>

          <div className="grid md:grid-cols-3 gap-4 mb-4">
            <Campo label="Marca" hint={proveedor === 'KIM' ? 'KIMS la toma de la columna Marca del catálogo'
                : proveedor === 'SPR' ? 'SPR la toma de EMPRESA por SKU (Partech, Rodatech o Shark)' : esAmazon ? 'Va en Marca y Fabricante de Amazon' : 'Va en la columna Marca de ML'}>
              <input className={inputCls} value={config.marca}
                     disabled={proveedor === 'KIM' || proveedor === 'SPR'}
                     onChange={(e) => setConfig({ ...config, marca: e.target.value })}
                     placeholder={marcas[proveedor] || 'Marca'} />
            </Campo>
            {esAmazon ? <>
              <Campo label="Nodo de búsqueda" hint="Categoría de Amazon para todo el archivo; genera por línea si mezcla productos">
                <select className={inputCls} value={amazonCfg.nodo}
                        onChange={(e) => setAmazonCfg({ ...amazonCfg, nodo: e.target.value })}>
                  <option value="">— Sin nodo —</option>
                  {(analisis.nodos || []).map((n) => <option key={n} value={n}>{n.replace(/^Automotriz y Motocicletas > /, '')}</option>)}
                </select>
              </Campo>
              <Campo label="Tiempo de tramitación (días)" hint="Días entre el pedido y el envío del proveedor">
                <input type="number" min="1" max="30" step="1" className={inputCls} value={amazonCfg.tiempo_tramitacion}
                       onChange={(e) => setAmazonCfg({ ...amazonCfg, tiempo_tramitacion: +e.target.value })} />
              </Campo>
            </> : (
              <Campo label="Categoría ML" hint="Ej. MLM163963">
                <input className={inputCls} value={config.categoria_ml}
                       onChange={(e) => setConfig({ ...config, categoria_ml: e.target.value })} />
              </Campo>
            )}
          </div>

          <p className="text-sm font-medium mb-1">Cómo se calcula el precio</p>
          <p className="text-xs text-notion-text-secondary mb-2">
            costo × (1 + IVA) × (1 + utilidad), más el envío, dividido entre (1 − comisión).
            La comisión se <strong>divide</strong> porque {esAmazon ? 'Amazon' : 'ML'} la cobra sobre el precio final.
          </p>
          <div className="grid grid-cols-2 md:grid-cols-4 gap-4 mb-2">
            {[['IVA', 'iva'], ['Utilidad', 'utilidad'], [esAmazon ? 'Comisión Amazon' : 'Comisión ML', 'comision_ml']].map(([label, key]) => (
              <Campo key={key} label={label}>
                <input type="number" step="0.01" className={inputCls} value={config[key]}
                       onChange={(e) => setConfig({ ...config, [key]: +e.target.value })} />
              </Campo>
            ))}
            {!esAmazon && (
              <Campo label="Envío" hint="⬜ pendiente por línea">
                <input type="number" step="1" className={inputCls} value={config.envio}
                       onChange={(e) => setConfig({ ...config, envio: +e.target.value })} />
              </Campo>
            )}
          </div>

          {proveedor === 'KIM' && (
            <div className="grid md:grid-cols-4 gap-4 mb-4">
              <Campo label="Tipo de cambio USD" hint="USD → MXN; debe ser mayor que cero">
                <input type="number" min="0.01" step="0.01" className={inputCls}
                       value={config.tipo_cambio_usd}
                       onChange={(e) => setConfig({ ...config, tipo_cambio_usd: +e.target.value })} />
              </Campo>
            </div>
          )}

          {!esAmazon && envioPendiente && config.envio === 0 && (
            <div className="mb-4 p-3 bg-amber-50 text-amber-800 rounded-lg text-xs">
              El <strong>costo de envío todavía no está cargado</strong>, así que el precio sale sin él
              y queda por debajo del real. Puedes poner un monto aquí mientras tanto; lo definitivo es
              una tabla por línea de producto (radiadores, tomas de agua…).
            </div>
          )}

          {esAmazon ? (
            <Campo label="Descripción base (Amazon)"
                   hint={`Va al final de cada ficha. Amazon admite 2,000 caracteres en total: si no cabe, se recortan primero las compatibilidades que no entraron en las viñetas. Sin promociones ni datos de contacto. ${amazonCfg.descripcion_base.length.toLocaleString('es-MX')} caracteres.`}>
              <textarea rows={4} className={`${inputCls} font-mono text-xs`}
                        value={amazonCfg.descripcion_base}
                        onChange={(e) => setAmazonCfg({ ...amazonCfg, descripcion_base: e.target.value })} />
            </Campo>
          ) : (
            <Campo label="Descripción base"
                   hint="El texto fijo que va al final de todas. Arriba se agregan solas la pieza, el OEM y las compatibilidades.">
              <textarea rows={7} className={`${inputCls} font-mono text-xs`}
                        value={config.descripcion_base}
                        onChange={(e) => setConfig({ ...config, descripcion_base: e.target.value })} />
            </Campo>
          )}

          <div className="mt-4 p-3 bg-notion-bg rounded-lg text-xs text-notion-text-secondary">
            {esAmazon ? (
              <><strong>Amazon admite 1 imagen principal + 8 adicionales.</strong> Se usan las mismas fotos
              validadas que en Mercado Libre (HTTPS, dominio autorizado, resolución mínima). La principal debe tener
              fondo blanco. País de origen: México; garantía: 2 meses con el vendedor.</>
            ) : analisis.formato === 'master_cauplas' ? (
              <><strong>CAUPLAS llena Imagen 1–10 desde el CSV de ImageKit.</strong> Las URLs inválidas,
              inaccesibles o sin cruce se omiten sin impedir la descarga. La descripción sí incluirá
              equivalencias y, cuando sea manguera, sus medidas.</>
            ) : analisis.formato === 'master_ag' ? (
              <><strong>ARGENPARTS llena Imagen 1–10 desde FOTOS AG.xlsx.</strong> Sólo se aceptan imágenes HTTPS del bucket autorizado, sin redirecciones y de al menos 1200×1200.</>
            ) : analisis.formato === 'master_kims' ? (
              <><strong>KIMS conserva FOTO 1–4 en su posición original.</strong> Sólo se acepta HTTPS
              desde www.kimsauto.com.mx y cada imagen debe medir al menos 1200×1200.</>
            ) : analisis.formato === 'master_gonher' ? (
              <><strong>GONHER deja vacíos el stock y las imágenes.</strong> Se completan manualmente;
              la hoja GC no forma parte de este proceso.</>
            ) : analisis.formato === 'master_vazlo' ? (
              analisis.fotos
                ? <><strong>VAZLO llena Imagen 1 desde el archivo de fotos.</strong> Sólo se aceptan imágenes HTTPS
                  de la carpeta VAZLO de AutoAzur, sin redirecciones y de al menos {(analisis.fotos.minimo_pixeles || 1200)}×{(analisis.fotos.minimo_pixeles || 1200)}.
                  El stock y el precio quedan vacíos si el master no los trae.</>
                : <><strong>VAZLO deja vacías las imágenes</strong> (y el stock y el precio si el master no los trae).
                  Sube el archivo de fotos VAZLO para llenarlas, o complétalas después de generar la plantilla.</>
            ) : analisis.formato === 'master_spr' ? (
              <><strong>SPR deja vacías las imágenes</strong>: el master no trae fotos. Complétalas después
              de generar la plantilla.</>
            ) : (
              <><strong>Imagen 1–5 se conservan desde el catálogo cuando existan</strong> y sólo pasan si el dominio está autorizado, responden y miden al menos 1200×1200.
              Imagen 6–10 permanecen vacías.</>
            )}
          </div>

          {resultadoImagenes && (
            <div className="mt-3 p-3 bg-green-50 text-green-800 rounded-lg text-xs">
              Se verificaron <strong>{resultadoImagenes.revisadas.toLocaleString('es-MX')} URLs únicas</strong>:
              {' '}<strong>{resultadoImagenes.validas.toLocaleString('es-MX')}</strong> válidas.
              {resultadoImagenes.eliminadas > 0 && <> Se quitaron <strong>{resultadoImagenes.eliminadas.toLocaleString('es-MX')}</strong>: {resultadoImagenes.noDisponibles} no disponibles, {resultadoImagenes.resolucionInsuficiente} con resolución menor a {resultadoImagenes.minimoPixeles}×{resultadoImagenes.minimoPixeles}, {resultadoImagenes.dominioNoAutorizado} de dominio no autorizado y {resultadoImagenes.formatoNoVerificable} de formato no verificable.</>}
            </div>
          )}

          <button onClick={generar} disabled={generando}
                  className="mt-4 px-4 py-2 bg-reluvsa-yellow text-reluvsa-black rounded-lg text-sm font-bold hover:brightness-95 disabled:opacity-50 flex items-center gap-2">
            {generando ? <Loader2 size={16} className="animate-spin" /> : <Download size={16} />}
            {generando ? 'Verificando imágenes y generando…' : esAmazon
              ? `Descargar plantilla de Amazon (${publicacionesElegidas.toLocaleString('es-MX')} fichas)`
              : `Descargar plantilla (${publicacionesElegidas.toLocaleString('es-MX')} publicaciones)`}
          </button>
        </div>
      )}

      {/* HISTORIAL — plantillas generadas en los últimos 30 días */}
      <div className="bg-white rounded-xl border border-notion-border p-5 mt-4">
        <div className="flex items-center justify-between mb-1">
          <h3 className="font-semibold flex items-center gap-2">
            <History size={18} /> Historial de reportes
          </h3>
          <button onClick={cargarReportes} disabled={cargandoReportes}
                  className="text-xs text-notion-text-secondary hover:underline disabled:opacity-50">
            {cargandoReportes ? 'Actualizando…' : 'Actualizar'}
          </button>
        </div>
        <p className="text-xs text-notion-text-secondary mb-4">
          Plantillas generadas por cualquier administrador. Se conservan los últimos {retencionDias} días;
          después se borran automáticamente.
        </p>

        {errorReportes && (
          <div className="mb-3 p-3 bg-red-50 text-danger rounded-lg text-sm flex gap-2">
            <AlertTriangle size={16} className="shrink-0 mt-0.5" /> {errorReportes}
          </div>
        )}

        {reportes.length === 0 ? (
          <p className="text-sm text-notion-text-secondary">
            {cargandoReportes ? 'Cargando…' : `Todavía no hay reportes generados en los últimos ${retencionDias} días.`}
          </p>
        ) : (
          <div className="overflow-x-auto">
            <table className="w-full text-sm">
              <thead>
                <tr className="text-left text-xs text-notion-text-secondary border-b border-notion-border">
                  <th className="py-2 pr-3 font-semibold">Fecha</th>
                  <th className="py-2 pr-3 font-semibold">Destino</th>
                  <th className="py-2 pr-3 font-semibold">Proveedor</th>
                  <th className="py-2 pr-3 font-semibold">Catálogo</th>
                  <th className="py-2 pr-3 font-semibold text-right">Publicaciones / fichas</th>
                  <th className="py-2 pr-3 font-semibold text-right">Títulos por corregir</th>
                  <th className="py-2 pr-3 font-semibold">Generado por</th>
                  <th className="py-2 pr-3 font-semibold text-right">Descargas</th>
                  <th className="py-2" />
                </tr>
              </thead>
              <tbody>
                {reportes.map((r) => (
                  <tr key={r.id} className="border-b border-notion-border last:border-0">
                    <td className="py-2 pr-3 whitespace-nowrap">{fechaHoraCorta(r.creado_en)}</td>
                    <td className="py-2 pr-3">
                      <span className={`px-2 py-0.5 rounded text-xs font-semibold ${r.marketplace === 'amazon'
                        ? 'bg-amber-100 text-amber-900' : 'bg-yellow-100 text-yellow-900'}`}>
                        {r.marketplace === 'amazon' ? 'Amazon' : 'Mercado Libre'}
                      </span>
                    </td>
                    <td className="py-2 pr-3">
                      {nombres[r.codigo_bodega] || r.codigo_bodega}
                      {r.tipo_ag && <span className="text-xs text-notion-text-secondary"> · {r.tipo_ag === 'kits' ? 'Kits' : 'Individuales'}</span>}
                    </td>
                    <td className="py-2 pr-3 text-xs text-notion-text-secondary max-w-[220px] truncate" title={r.catalogo_nombre || ''}>
                      {r.catalogo_nombre || '—'}
                    </td>
                    <td className="py-2 pr-3 text-right">{(r.publicaciones ?? 0).toLocaleString('es-MX')}</td>
                    <td className="py-2 pr-3 text-right">{(r.titulos_por_corregir ?? 0).toLocaleString('es-MX')}</td>
                    <td className="py-2 pr-3 text-xs">{r.usuario_email || '—'}</td>
                    <td className="py-2 pr-3 text-right" title={r.ultima_descarga_en ? `Última: ${fechaHoraCorta(r.ultima_descarga_en)}` : ''}>
                      {r.descargas}
                    </td>
                    <td className="py-2 text-right">
                      <button onClick={() => descargarReporte(r)}
                              disabled={!r.disponible || descargandoId === r.id}
                              className="px-3 py-1.5 bg-reluvsa-yellow text-reluvsa-black rounded-lg text-xs font-bold hover:brightness-95 disabled:opacity-50 inline-flex items-center gap-1.5">
                        {descargandoId === r.id ? <Loader2 size={14} className="animate-spin" /> : <Download size={14} />}
                        {r.disponible ? 'Descargar' : 'No disponible'}
                      </button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </div>
    </div>
  );
}
