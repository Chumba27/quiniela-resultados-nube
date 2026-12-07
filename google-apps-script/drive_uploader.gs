/**
 * Agencia Oficial EZE-LAR — Receptor en Google Drive para GitHub Actions
 * Recibe la planilla .jpg en Base64 desde la nube, la guarda en:
 *   Mi unidad / Quiniela / RESULTADOS / YYYY-MM-DD / YYYY-MM-DD_<turno>.jpg
 * y elimina carpetas diarias con 10 días o más de antigüedad.
 *
 * Propiedad obligatoria en Configuración del proyecto -> Propiedades de la secuencia de comandos:
 *   - UPLOAD_SECRET          (una clave secreta inventada por vos, la misma que en GitHub Secret GDRIVE_WEBHOOK_SECRET)
 *   - RESULTADOS_FOLDER_ID   (opcional: si queda vacío busca/crea automáticamente Mi unidad/Quiniela/RESULTADOS)
 */

const TZ = 'America/Argentina/Buenos_Aires';

function doPost(e) {
  try {
    const body = JSON.parse((e && e.postData && e.postData.contents) || '{}');
    const props = PropertiesService.getScriptProperties();
    const expectedSecret = props.getProperty('UPLOAD_SECRET') || '';

    if (!expectedSecret || body.secret !== expectedSecret) {
      return jsonResponse({ ok: false, error: 'Unauthorized: UPLOAD_SECRET inválido o no configurado.' });
    }

    const dateIso = String(body.date || '').trim();
    const filename = String(body.filename || '').trim();
    const contentB64 = String(body.content_b64 || '').trim();
    const retentionDays = Number(body.retention_days || 10);

    if (!/^\d{4}-\d{2}-\d{2}$/.test(dateIso) || !filename || !contentB64) {
      return jsonResponse({ ok: false, error: 'Parámetros inválidos (date, filename, content_b64).' });
    }

    const resultadosFolder = getOrCreateResultadosFolder(props);
    const dayFolder = getOrCreateSubfolder(resultadosFolder, dateIso);

    // Reemplaza archivo previo del mismo turno si ya existía
    const existing = dayFolder.getFilesByName(filename);
    while (existing.hasNext()) {
      existing.next().setTrashed(true);
    }

    const bytes = Utilities.base64Decode(contentB64);
    const blob = Utilities.newBlob(bytes, 'image/jpeg', filename);
    const created = dayFolder.createFile(blob);

    const cleaned = cleanupOldFolders(resultadosFolder, retentionDays, dateIso);

    return jsonResponse({
      ok: true,
      fileId: created.getId(),
      fileName: created.getName(),
      folderId: dayFolder.getId(),
      cleaned: cleaned,
    });
  } catch (err) {
    return jsonResponse({ ok: false, error: String(err) });
  }
}

function getOrCreateResultadosFolder(props) {
  const configuredId = props.getProperty('RESULTADOS_FOLDER_ID');
  if (configuredId) {
    return DriveApp.getFolderById(configuredId);
  }
  const quiniela = getOrCreateSubfolder(DriveApp.getRootFolder(), 'Quiniela');
  return getOrCreateSubfolder(quiniela, 'RESULTADOS');
}

function getOrCreateSubfolder(parent, name) {
  const it = parent.getFoldersByName(name);
  if (it.hasNext()) return it.next();
  return parent.createFolder(name);
}

function cleanupOldFolders(resultadosFolder, retentionDays, excludeDate) {
  if (!retentionDays || retentionDays <= 0) return [];
  const todayStr = Utilities.formatDate(new Date(), TZ, 'yyyy-MM-dd');
  const todayMs = Date.parse(`${todayStr}T00:00:00Z`);
  const dayMs = 24 * 60 * 60 * 1000;
  const cleaned = [];

  const it = resultadosFolder.getFolders();
  while (it.hasNext()) {
    const f = it.next();
    const name = f.getName();
    if (/^\d{4}-\d{2}-\d{2}$/.test(name) && name !== excludeDate) {
      const folderMs = Date.parse(`${name}T00:00:00Z`);
      if (!isNaN(folderMs) && Math.floor((todayMs - folderMs) / dayMs) >= retentionDays) {
        f.setTrashed(true);
        cleaned.push(name);
      }
    }
  }
  return cleaned;
}

function jsonResponse(obj) {
  return ContentService
    .createTextOutput(JSON.stringify(obj))
    .setMimeType(ContentService.MimeType.JSON);
}
