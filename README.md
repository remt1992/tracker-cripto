# Tracker cripto (BTC · SOL · RENDER)

Todos los días a las **18:30 hora CDMX** (00:30 UTC, 30 min después del cierre diario cripto) GitHub Actions:

1. Baja las velas diarias cerradas de Kraken (si falla, usa CoinGecko).
2. Calcula SMA 20/50/200, RSI 14, MACD, Bollinger, volatilidad 30d, drawdown y rendimiento a 1D/1S/1M/3M/YTD/1A.
3. Calcula tu P&L con tus precios de entrada.
4. Te manda un resumen y alertas por **Telegram** y/o **correo**.
5. Actualiza el dashboard en GitHub Pages.

> La página de GitHub Pages es **pública**: solo muestra datos de mercado. Tus posiciones viven en un *secret* y solo llegan a tu Telegram o correo.

---

## Puesta en marcha (unos 20 min)

### 1. Crear el repositorio
1. Entra a github.com (crea tu cuenta si no tienes) → **New repository** → nombre `tracker-cripto` → **Public** → Create.
2. **Add file → Upload files** → arrastra: `tracker.py`, `plantilla.html`, `config.yaml`, `requirements.txt`, `posiciones.ejemplo.json`, `.gitignore`, `README.md` → Commit.
3. El workflow va en una carpeta oculta, así que créalo a mano: **Add file → Create new file**, escribe como nombre `.github/workflows/tracker.yml`, pega el contenido de ese archivo → Commit.

### 2. Bot de Telegram (alertas al celular)
1. En Telegram busca **@BotFather** → `/newbot` → ponle un nombre → te da un **token** (`123456:ABC...`).
2. Abre tu bot nuevo y mándale cualquier mensaje ("hola").
3. En el navegador abre `https://api.telegram.org/bot<TU_TOKEN>/getUpdates` y copia el número de `"chat":{"id": ...}`. Ese es tu **chat id**.

### 3. Cargar los secrets
En el repo: **Settings → Secrets and variables → Actions → New repository secret**:

| Secret | Valor |
|---|---|
| `POSICIONES` | Tus compras en JSON (formato abajo) |
| `TELEGRAM_TOKEN` | Token de BotFather |
| `TELEGRAM_CHAT_ID` | Tu chat id |
| `GMAIL_USUARIO` *(opcional)* | tu Gmail, si también quieres correo |
| `GMAIL_APP_PASSWORD` *(opcional)* | contraseña de aplicación de Google (myaccount.google.com/apppasswords, requiere verificación en 2 pasos) |
| `CORREO_DESTINO` *(opcional)* | a dónde llega; si no lo pones, llega al mismo Gmail |

**Formato de `POSICIONES`**. Cada activo admite varias compras. Usa `invertido_usd` **o** `cantidad`:
```json
{
  "BTC":    [{"entrada": 82000, "invertido_usd": 1500}, {"entrada": 95000, "invertido_usd": 500}],
  "SOL":    [{"entrada": 140, "cantidad": 10, "stop_loss": 95}],
  "RENDER": [{"entrada": 5.2, "invertido_usd": 800, "take_profit": 12}]
}
```
`stop_loss` y `take_profit` son opcionales; si los pones, te avisa cuando el cierre los cruza.

### 4. Primera corrida
**Actions → Tracker diario → Run workflow**. En 1–2 min te llega el Telegram y se crea `docs/index.html`.

### 5. Activar el dashboard
**Settings → Pages → Source: Deploy from a branch → Branch: `main` / carpeta `/docs`** → Save.
En ~1 min queda en `https://<tu-usuario>.github.io/tracker-cripto/`.

---

## Alertas
Se disparan **cuando algo cambia entre el cierre anterior y el último**, así que no te repiten la misma alerta todos los días:
- RSI entra en sobrecompra (>70) o sobreventa (<30)
- Movimiento diario mayor a ±8%
- El precio cruza la SMA50 o la SMA200
- Golden cross / death cross (SMA50 vs SMA200)
- Tu P&L cruza −30 / −20 / −10 / +25 / +50 / +100%
- Cierre debajo de tu stop loss o arriba de tu take profit
- (opcional) cruces de MACD

Los umbrales se cambian en `config.yaml`.

## Cambios comunes
- **Agregar una cripto:** añade un bloque en `config.yaml` con su par de Kraken (p. ej. `ETHUSD`) y su id de CoinGecko (p. ej. `ethereum`).
- **Registrar una compra nueva:** edita el secret `POSICIONES`.
- **Probar en tu compu:** `pip install -r requirements.txt` y luego `python tracker.py --demo`, que usa datos simulados y no manda nada.

*Lectura técnica para seguimiento; no es recomendación de inversión.*
