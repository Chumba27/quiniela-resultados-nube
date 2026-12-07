# Generador Automático de Planillas de Quiniela (100% Nube)

Ejecuta automáticamente de **lunes a sábados** (30 minutos después de cada sorteo: `10:45`, `12:30`, `15:30`, `18:30` y `21:30 hs AR`) en **GitHub Actions**, incluso con tu PC apagada:
- Cruza resultados de `quesalio.com`, `notitimba.com/lots/` y `jugandoonline.com.ar/SorteosQuiniela3.aspx` (consenso mínimo de 2 fuentes y 4 cifras, incluido Montevideo).
- Si falta algún resultado o hay diferencia entre fuentes, espera **15 minutos** y reintenta automáticamente hasta completarlo.
- Genera la planilla `1080×1920` con el diseño oficial de **Nano Banana 2** y la sube directo a **`Mi unidad / Quiniela / RESULTADOS / YYYY-MM-DD / YYYY-MM-DD_<turno>.jpg`**.
- Borra automáticamente las carpetas diarias con **10 días o más**.

---

## Configuración única (3 pasos, ~3 minutos)

### Paso 1 — Publicar el receptor en Google Apps Script (`script.google.com`)
1. Entrá a [script.google.com](https://script.google.com) con la misma cuenta de Google donde tenés `Quiniela/RESULTADOS`.
2. Tocá **Nuevo proyecto**, borrá el código de ejemplo y pegá completo el contenido de `google-apps-script/drive_uploader.gs`.
3. Andá a **Configuración del proyecto** (ícono de engranaje ⚙️) → **Propiedades de la secuencia de comandos** → **Agregar propiedad**:
   - **`UPLOAD_SECRET`**: inventá una clave secreta larga (ej: `ezelar-drive-2026-x9k2`).
   - *(Opcional)* **`RESULTADOS_FOLDER_ID`**: el ID de la URL de tu carpeta `RESULTADOS` en Drive (si lo dejás vacío, la busca automáticamente en `Mi unidad/Quiniela/RESULTADOS`).
4. Tocá **Implementar → Nueva implementación**:
   - Tipo: **Aplicación web**
   - Ejecutar como: **Yo**
   - Quién tiene acceso: **Cualquier persona**
5. Autorizá los permisos de Google Drive cuando te lo pida y copiá la **URL de la aplicación web** (`https://script.google.com/macros/s/.../exec`).

### Paso 2 — Subir esta carpeta a un repositorio privado en GitHub
1. En GitHub creá un repositorio **privado** nuevo (por ejemplo `Chumba27/quiniela-resultados-nube`).
2. Subí todo el contenido de `C:\Users\ezequ\.gemini\antigravity\scratch\quiniela-resultados-nube` a la rama `main` (incluyendo la carpeta oculta `.github/workflows/`).

### Paso 3 — Cargar los 2 Secrets en GitHub y probar
1. En tu repositorio de GitHub → **Settings → Secrets and variables → Actions → New repository secret**:
   - **`GDRIVE_WEBHOOK_URL`**: la URL `https://script.google.com/macros/s/.../exec` del Paso 1.
   - **`GDRIVE_WEBHOOK_SECRET`**: exactamente la misma clave que pusiste en `UPLOAD_SECRET`.
2. Andá a la pestaña **Actions → Generar Planillas Quiniela (Nube) → Run workflow**:
   - Elegí por ejemplo `turno: matutina` y `fecha: 2026-12-07` para hacer la primera prueba en vivo y verificar que aparece en tu Google Drive.
