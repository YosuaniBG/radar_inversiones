# 📡 Radar de inversiones

Sistema que todos los días hábiles le pide a Claude un informe de las empresas que sigues (noticias, señales a favor y en contra, riesgos, próximos eventos) y te lo muestra en una app instalable en el celular. Desde la app puedes agregar o quitar empresas y pedir un informe nuevo cuando quieras.

```
GitHub Actions (cron 6 a.m.)  ──►  scripts/radar.py  ──►  API de Claude + búsqueda web
        ▲                                │                 Finnhub (precios, opcional)
        │ workflow_dispatch              ▼
   App en tu celular  ◄── GitHub Pages ◄── docs/data/*.json        Telegram (opcional)
```

Todo corre en GitHub, sin servidor propio. El único costo es el uso de la API de Claude.

## Puesta en marcha (unos 15 minutos)

1. **Crea un repositorio público** en GitHub (por ejemplo `radar-inversiones`) y sube esta carpeta.
   GitHub Pages es gratis en repos públicos; en uno privado necesitas un plan de pago. Los informes quedan visibles para quien tenga el enlace. Son datos públicos, pero tenlo en cuenta.

2. **Agrega los secretos** en *Settings → Secrets and variables → Actions → New repository secret*:
   | Secreto | Obligatorio | Dónde se obtiene |
   |---|---|---|
   | `ANTHROPIC_API_KEY` | Sí | console.anthropic.com → API Keys. Activa la búsqueda web en la configuración de tu organización |
   | `FINNHUB_API_KEY` | Recomendado | finnhub.io (plan gratis). Da precios exactos, métricas y fechas de reporte |
   | `TELEGRAM_BOT_TOKEN` | Opcional | Habla con @BotFather en Telegram → `/newbot` |
   | `TELEGRAM_CHAT_ID` | Opcional | Escríbele a tu bot y abre `https://api.telegram.org/bot<TOKEN>/getUpdates` |

   Sin Finnhub, Claude busca el precio en la web y se marca como aproximado.

3. **Activa GitHub Pages**: *Settings → Pages → Source: **GitHub Actions***.

4. **Edita `config.yaml`**: pon tus empresas y en `app_url` la dirección de tu app, `https://TU-USUARIO.github.io/radar-inversiones/`.

5. **Primera corrida**: pestaña *Actions → Radar de inversiones → Run workflow*. Tarda unos minutos y al terminar publica la app.

6. **Instala la app** abriendo `app_url` en el celular:
   - iPhone (Safari): Compartir → *Agregar a inicio*
   - Android (Chrome): menú ⋮ → *Instalar app*

7. **Conecta la app con GitHub** para poder agregar empresas desde el celular. Crea un *fine-grained token* en *GitHub → Settings → Developer settings → Fine-grained tokens* con:
   - Repository access: **solo** este repositorio
   - Permissions → **Actions: Read and write** (nada más)

   Pégalo en *Ajustes* dentro de la app. El token se guarda solo en tu teléfono.

## Uso diario

- **6:00 a.m. (hora de Tijuana), lunes a viernes**: se actualizan todas las empresas y te llega el resumen por Telegram. El horario se cambia en `.github/workflows/radar.yml`. El cron está en UTC.
- **Botón “+ Empresa”**: escribe el ticker (para la BMV usa `.MX`, por ejemplo `WALMEX.MX`) y, si quieres, qué te interesa vigilar. En 3–5 minutos aparece su informe.
- **En cada empresa**: *Actualizar ahora* o *Dejar de seguir*.

## Costos aproximados

- GitHub Actions y Pages: $0.
- API de Claude: depende del modelo y de cuántas búsquedas web hace (`max_busquedas` en `config.yaml`). Cada búsqueda web tiene un cargo adicional. Para bajarlo usa `modelo: claude-haiku-5-5` o reduce `max_busquedas`. Revisa los precios vigentes en la página de precios de la API y pon un límite de gasto en la consola de Anthropic.

## Probar en tu computadora

```bash
pip install -r requirements.txt
export ANTHROPIC_API_KEY=...   # y FINNHUB_API_KEY si la tienes
python scripts/radar.py --accion actualizar --ticker MSFT
cd docs && python -m http.server 8000   # abre http://localhost:8000
```

Si abres `docs/index.html` sin datos, la app entra en **modo demo** con empresas ficticias.

## Archivos

- `scripts/radar.py`: obtiene datos, llama a Claude y escribe `docs/data/`
- `.github/workflows/radar.yml`: cron, ejecución manual o desde la app, y publicación en Pages
- `docs/`: la app (PWA). `index.html` lo contiene todo; `sw.js` permite abrirla sin conexión
- `config.yaml`: tus empresas y opciones

> ⚠️ Los informes los genera una IA a partir de fuentes públicas y pueden contener errores. Son información, no recomendaciones de inversión.
