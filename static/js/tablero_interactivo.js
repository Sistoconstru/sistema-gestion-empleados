/*
 * Tablero interactivo para los reportes (comportamiento tipo Power BI).
 *
 * - Pasar el mouse por una barra o porción muestra el detalle: valor, % del
 *   total y, si el gráfico lo define, información adicional.
 * - Clic en una barra/porción filtra TODA la página por ese valor (los demás
 *   gráficos, los indicadores y las tablas). Ctrl/Cmd + clic suma valores al
 *   filtro. Otro clic sobre lo mismo lo quita.
 * - Cada gráfico se calcula con todos los filtros salvo el suyo, y resalta lo
 *   elegido (lo demás se atenúa): así se sigue viendo el contexto.
 * - Los filtros activos se muestran como etiquetas con ✕ y hay "Limpiar".
 * - Tablas con búsqueda, orden por columna y exportación a Excel de lo filtrado.
 * - Filtros iniciales desde la URL: ?f_area=Producción&f_mes=2026-03
 *
 * Los datos llegan del servidor ya acotados al período (json_script); el
 * cruce se hace aquí para que filtrar sea instantáneo.
 *
 * Uso: new Tablero({datos, auxiliares, dimensiones, kpis, graficos, tablas, ...})
 */
(function () {
    'use strict';

    const PALETA = ['#0e5f3f', '#2c7be5', '#f5a623', '#d64545', '#6f42c1', '#17a2b8',
                    '#8bc34a', '#e83e8c', '#795548', '#607d8b', '#20c997', '#fd7e14'];

    function hexA(hex, alfa) {
        const n = parseInt(hex.slice(1), 16);
        return `rgba(${(n >> 16) & 255}, ${(n >> 8) & 255}, ${n & 255}, ${alfa})`;
    }

    function fmt(n, decimales) {
        if (n === null || n === undefined || Number.isNaN(n)) return '—';
        return Number(n).toLocaleString('es-CO', {
            minimumFractionDigits: decimales || 0, maximumFractionDigits: decimales || 0,
        });
    }

    function escapar(t) {
        return String(t ?? '').replace(/[&<>"']/g, c => ({
            '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
        }[c]));
    }

    class Tablero {
        constructor(cfg) {
            this.cfg = cfg;
            this.datos = cfg.datos || [];
            this.auxiliares = cfg.auxiliares || {};           // otros conjuntos que comparten dimensiones
            this.dimensiones = cfg.dimensiones || {};         // {area: 'Área', mes: 'Mes', ...}
            this.filtros = {};                                // {dim: Set}
            this.graficos = [];
            this.estadoTablas = {};
            this._leerFiltrosDeUrl();
            this._montar();
            this.render();
        }

        // ---------------- filtros ----------------

        _leerFiltrosDeUrl() {
            const params = new URLSearchParams(window.location.search);
            for (const [clave, valor] of params.entries()) {
                if (clave.startsWith('f_') && valor) {
                    const dim = clave.slice(2);
                    (this.filtros[dim] = this.filtros[dim] || new Set()).add(valor);
                }
            }
        }

        alternar(dim, valor, acumular) {
            const actual = this.filtros[dim] || new Set();
            if (acumular) {
                actual.has(valor) ? actual.delete(valor) : actual.add(valor);
            } else if (actual.size === 1 && actual.has(valor)) {
                actual.clear();
            } else {
                actual.clear();
                actual.add(valor);
            }
            if (actual.size) this.filtros[dim] = actual; else delete this.filtros[dim];
            this.render();
        }

        limpiar() {
            this.filtros = {};
            this.render();
        }

        /** Filas que pasan todos los filtros, salvo el de `excepto`. Solo se
         *  aplican las dimensiones que existen en esas filas. */
        filtrar(filas, excepto) {
            const activos = Object.entries(this.filtros).filter(([d, s]) => d !== excepto && s.size);
            if (!activos.length) return filas;
            return filas.filter(f => activos.every(([d, s]) => !(d in f) || s.has(String(f[d]))));
        }

        aux(nombre, excepto) {
            return this.filtrar(this.auxiliares[nombre] || [], excepto);
        }

        // ---------------- montaje ----------------

        _montar() {
            const cfg = this.cfg;
            if (cfg.limpiar) {
                const b = document.querySelector(cfg.limpiar);
                if (b) b.addEventListener('click', () => this.limpiar());
            }
            (cfg.slicers || []).forEach(sl => this._montarSlicer(sl));
            (cfg.graficos || []).forEach(g => this._montarGrafico(g));
            (cfg.tablas || []).forEach(t => this._montarTabla(t));
        }

        _montarSlicer(sl) {
            const el = document.querySelector(sl.el);
            if (!el) return;
            const fuente = sl.fuente ? (this.auxiliares[sl.fuente] || []) : this.datos;
            const valores = [...new Set(fuente.map(f => f[sl.dimension]).filter(v => v !== '' && v != null))]
                .sort((a, b) => String(a).localeCompare(String(b), 'es'));
            el.innerHTML = `<option value="">${escapar(sl.todos || 'Todos')}</option>` +
                valores.map(v => `<option value="${escapar(v)}">${escapar(v)}</option>`).join('');
            el.addEventListener('change', () => {
                if (el.value) this.filtros[sl.dimension] = new Set([el.value]);
                else delete this.filtros[sl.dimension];
                this.render();
            });
            sl._el = el;
        }

        _montarGrafico(g) {
            const canvas = document.getElementById(g.el);
            if (!canvas || typeof Chart === 'undefined') return;
            const tipoChart = g.tipo === 'barH' ? 'bar' : g.tipo;
            const yo = this;
            g.chart = new Chart(canvas, {
                type: tipoChart,
                data: {labels: [], datasets: []},
                options: {
                    responsive: true,
                    maintainAspectRatio: false,
                    indexAxis: g.tipo === 'barH' ? 'y' : 'x',
                    interaction: {mode: 'nearest', intersect: true},
                    onHover: (evt, elementos) => {
                        evt.native.target.style.cursor = elementos.length ? 'pointer' : 'default';
                    },
                    onClick: (evt, elementos) => {
                        if (!elementos.length) return;
                        const etiqueta = g.chart.data.labels[elementos[0].index];
                        const clave = (g._claves || [])[elementos[0].index] ?? etiqueta;
                        yo.alternar(g.dimension, String(clave), evt.native.ctrlKey || evt.native.metaKey);
                    },
                    plugins: {
                        legend: {display: !!g.series || g.tipo === 'doughnut',
                                 position: g.tipo === 'doughnut' ? 'right' : 'top',
                                 labels: {boxWidth: 12, font: {size: 11}}},
                        tooltip: {
                            callbacks: {
                                label: (ctx) => {
                                    // Dona: número. Barras: {x, y}; en las horizontales el valor está en x.
                                    const v = typeof ctx.parsed === 'number' ? ctx.parsed
                                        : (g.tipo === 'barH' ? ctx.parsed.x : ctx.parsed.y);
                                    const total = ctx.dataset.data.reduce((a, b) => a + (Number(b) || 0), 0);
                                    const pct = total ? ` (${fmt(v / total * 100, 1)}% del total)` : '';
                                    const nombre = ctx.dataset.label ? `${ctx.dataset.label}: ` : '';
                                    return `${nombre}${fmt(v, g.decimales)} ${g.unidad || ''}${g.porcentajeEnTooltip === false ? '' : pct}`;
                                },
                                afterBody: (items) => {
                                    if (!g.detalle || !items.length) return '';
                                    const clave = (g._claves || [])[items[0].dataIndex] ?? items[0].label;
                                    const filas = (g._filasPorClave || {})[clave] || [];
                                    return g.detalle(filas, clave);
                                },
                                footer: () => 'Clic para filtrar · Ctrl+clic para sumar',
                            },
                            footerFont: {size: 10, style: 'italic', weight: 'normal'},
                        },
                    },
                    scales: g.tipo === 'doughnut' ? {} : {
                        x: {stacked: !!g.apilado, ticks: {font: {size: 11}}, grid: {display: g.tipo === 'barH'}},
                        y: {stacked: !!g.apilado, beginAtZero: true, ticks: {font: {size: 11}}, grid: {display: g.tipo !== 'barH'}},
                    },
                },
            });
            this.graficos.push(g);
        }

        _montarTabla(t) {
            const cont = document.querySelector(t.el);
            if (!cont) return;
            this.estadoTablas[t.el] = {orden: t.orden || null, desc: !!t.desc, buscar: ''};
            if (t.buscar) {
                const inp = document.querySelector(t.buscar);
                if (inp) inp.addEventListener('input', () => {
                    this.estadoTablas[t.el].buscar = inp.value.trim().toLowerCase();
                    this._renderTabla(t);
                });
            }
            if (t.exportar) {
                const b = document.querySelector(t.exportar);
                if (b) b.addEventListener('click', () => this.exportar(t));
            }
        }

        // ---------------- render ----------------

        render() {
            this._renderChips();
            (this.cfg.slicers || []).forEach(sl => {
                if (!sl._el) return;
                const s = this.filtros[sl.dimension];
                sl._el.value = s && s.size === 1 ? [...s][0] : '';
            });
            this.graficos.forEach(g => this._renderGrafico(g));
            (this.cfg.kpis || []).forEach(k => this._renderKpi(k));
            (this.cfg.tablas || []).forEach(t => this._renderTabla(t));
            if (this.cfg.alRenderizar) this.cfg.alRenderizar(this);
        }

        _renderChips() {
            const el = this.cfg.chips && document.querySelector(this.cfg.chips);
            if (!el) return;
            const partes = Object.entries(this.filtros).flatMap(([dim, valores]) =>
                [...valores].map(v => ({dim, v, etiqueta: this._etiquetaValor(dim, v)})));
            el.innerHTML = partes.length ? partes.map(p =>
                `<span class="badge rounded-pill bg-corporativo me-1 mb-1 chip-filtro" data-dim="${escapar(p.dim)}" data-valor="${escapar(p.v)}">
                    ${escapar(this.dimensiones[p.dim] || p.dim)}: ${escapar(p.etiqueta)}
                    <i class="fas fa-times ms-1" role="button" aria-label="Quitar filtro"></i></span>`).join('')
                : '<span class="text-muted small">Sin filtros: haz clic en una barra o porción para filtrar.</span>';
            el.querySelectorAll('.chip-filtro').forEach(chip => chip.addEventListener('click', () =>
                this.alternar(chip.dataset.dim, chip.dataset.valor, true)));
            const limpiar = this.cfg.limpiar && document.querySelector(this.cfg.limpiar);
            if (limpiar) limpiar.classList.toggle('d-none', !partes.length);
        }

        _etiquetaValor(dim, v) {
            const mapa = (this.cfg.etiquetas || {})[dim];
            return mapa && mapa[v] ? mapa[v] : v;
        }

        _agrupar(filas, g) {
            const grupos = {};
            filas.forEach(f => {
                const clave = String(f[g.dimension] ?? '(sin dato)');
                (grupos[clave] = grupos[clave] || []).push(f);
            });
            return grupos;
        }

        _valor(filas, g, serie) {
            const sub = serie && serie.filtro ? filas.filter(serie.filtro) : filas;
            const fn = (serie && serie.valor) || g.valor;
            if (typeof fn === 'function') return fn(sub);
            if (typeof fn === 'string') return sub.reduce((a, f) => a + (Number(f[fn]) || 0), 0);
            return sub.length;
        }

        _renderGrafico(g) {
            if (!g.chart) return;
            const base = g.fuente ? this.aux(g.fuente, g.dimension) : this.filtrar(this.datos, g.dimension);
            const filas = g.prefiltro ? base.filter(g.prefiltro) : base;
            const grupos = this._agrupar(filas, g);
            let claves = Object.keys(grupos);
            if (Array.isArray(g.orden)) {
                claves = g.orden.filter(c => grupos[c] || g.mostrarVacios).concat(claves.filter(c => !g.orden.includes(c)));
            } else if (g.orden === 'etiqueta') {
                claves.sort((a, b) => a.localeCompare(b, 'es', {numeric: true}));
            } else {
                claves.sort((a, b) => this._valor(grupos[b] || [], g) - this._valor(grupos[a] || [], g));
            }
            if (g.maximo) claves = claves.slice(0, g.maximo);
            g._claves = claves;
            g._filasPorClave = grupos;
            const seleccion = this.filtros[g.dimension];
            const etiquetas = claves.map(c => this._etiquetaValor(g.dimension, c));
            const series = g.series || [{nombre: g.nombreSerie || '', color: g.color}];
            g.chart.data.labels = etiquetas;
            g.chart.data.datasets = series.map((s, i) => {
                const color = s.color || PALETA[i % PALETA.length];
                const colores = claves.map((c, j) => {
                    const c0 = g.tipo === 'doughnut' ? PALETA[j % PALETA.length] : color;
                    return !seleccion || seleccion.has(c) ? c0 : hexA(c0, 0.25);
                });
                return {
                    label: s.nombre,
                    data: claves.map(c => this._valor(grupos[c] || [], g, s)),
                    backgroundColor: g.tipo === 'line' ? hexA(color, 0.15) : colores,
                    borderColor: g.tipo === 'line' ? color : (g.tipo === 'doughnut' ? '#fff' : colores),
                    borderWidth: g.tipo === 'line' ? 2 : 1,
                    fill: g.tipo === 'line',
                    tension: 0.3,
                    pointBackgroundColor: colores,
                    pointRadius: g.tipo === 'line' ? 4 : 0,
                    borderRadius: g.tipo === 'doughnut' || g.tipo === 'line' ? 0 : 3,
                };
            });
            g.chart.update();
            const vacio = document.getElementById(g.el + '-vacio');
            if (vacio) vacio.classList.toggle('d-none', claves.length > 0);
        }

        _renderKpi(k) {
            const el = document.querySelector(k.el);
            if (!el) return;
            const filas = k.fuente ? this.aux(k.fuente) : this.filtrar(this.datos);
            const valor = k.calc(filas, this);
            el.textContent = k.formato ? k.formato(valor) : fmt(valor, k.decimales);
            if (k.sub) {
                const sub = document.querySelector(k.sub.el);
                if (sub) sub.textContent = k.sub.calc(filas, this);
            }
        }

        _filasTabla(t) {
            const est = this.estadoTablas[t.el];
            let filas = t.fuente ? this.aux(t.fuente) : this.filtrar(this.datos);
            if (t.prefiltro) filas = filas.filter(t.prefiltro);
            if (est.buscar) {
                filas = filas.filter(f => t.columnas.some(c =>
                    String(f[c.campo] ?? '').toLowerCase().includes(est.buscar)));
            }
            if (est.orden) {
                const k = est.orden;
                filas = [...filas].sort((a, b) => {
                    const va = a[k], vb = b[k];
                    const r = (typeof va === 'number' && typeof vb === 'number')
                        ? va - vb : String(va ?? '').localeCompare(String(vb ?? ''), 'es', {numeric: true});
                    return est.desc ? -r : r;
                });
            }
            return filas;
        }

        _renderTabla(t) {
            const cont = document.querySelector(t.el);
            if (!cont) return;
            const est = this.estadoTablas[t.el];
            const filas = this._filasTabla(t);
            const limite = t.limite || 300;
            const cab = t.columnas.map(c => {
                const flecha = est.orden === c.campo ? (est.desc ? ' ▼' : ' ▲') : '';
                return `<th role="button" data-campo="${escapar(c.campo)}" class="${c.clase || ''} text-nowrap">${escapar(c.titulo)}${flecha}</th>`;
            }).join('');
            const cuerpo = filas.slice(0, limite).map(f => '<tr>' + t.columnas.map(c => {
                let v = c.formato ? c.formato(f[c.campo], f) : escapar(f[c.campo] ?? '');
                if (c.enlace && f[c.enlace]) v = `<a href="${escapar(f[c.enlace])}">${v}</a>`;
                return `<td class="${c.clase || ''}">${v}</td>`;
            }).join('') + '</tr>').join('');
            cont.innerHTML = `
                <table class="table table-sm table-hover align-middle mb-0">
                    <thead class="table-light"><tr>${cab}</tr></thead>
                    <tbody>${cuerpo || `<tr><td colspan="${t.columnas.length}" class="text-center text-muted py-4">Sin registros con estos filtros.</td></tr>`}</tbody>
                </table>
                <div class="small text-muted px-2 py-1">${filas.length > limite ? `Mostrando ${limite} de ${fmt(filas.length)} · exporta a Excel para verlos todos` : `${fmt(filas.length)} registro(s)`}</div>`;
            cont.querySelectorAll('th[data-campo]').forEach(th => th.addEventListener('click', () => {
                const campo = th.dataset.campo;
                est.desc = est.orden === campo ? !est.desc : false;
                est.orden = campo;
                this._renderTabla(t);
            }));
            const contador = t.contador && document.querySelector(t.contador);
            if (contador) contador.textContent = fmt(filas.length);
        }

        exportar(t) {
            if (typeof XLSX === 'undefined') { alert('No se pudo cargar el exportador de Excel.'); return; }
            const filas = this._filasTabla(t);
            const columnas = t.columnas.filter(c => c.exportar !== false);
            const datos = filas.map(f => Object.fromEntries(columnas.map(c => [c.titulo,
                c.valorExcel ? c.valorExcel(f[c.campo], f) : (f[c.campo] ?? '')])));
            const libro = XLSX.utils.book_new();
            const hoja = XLSX.utils.json_to_sheet(datos);
            hoja['!cols'] = columnas.map(c => ({wch: c.ancho || Math.max(12, c.titulo.length + 2)}));
            XLSX.utils.book_append_sheet(libro, hoja, 'Datos');
            const filtros = Object.entries(this.filtros).map(([d, s]) =>
                ({Filtro: this.dimensiones[d] || d, Valor: [...s].map(v => this._etiquetaValor(d, v)).join(', ')}));
            const info = [{Filtro: 'Reporte', Valor: t.titulo || document.title},
                          {Filtro: 'Período', Valor: this.cfg.periodo || ''},
                          {Filtro: 'Generado', Valor: new Date().toLocaleString('es-CO')},
                          ...(filtros.length ? filtros : [{Filtro: 'Filtros', Valor: 'Ninguno'}])];
            XLSX.utils.book_append_sheet(libro, XLSX.utils.json_to_sheet(info), 'Filtros');
            const hoy = new Date().toISOString().slice(0, 10);
            XLSX.writeFile(libro, `${t.nombreArchivo || 'reporte'}_${hoy}.xlsx`);
        }
    }

    Tablero.fmt = fmt;
    Tablero.escapar = escapar;
    Tablero.PALETA = PALETA;
    window.Tablero = Tablero;
})();
