/**
 * SentinelPi write-only upload endpoint (Google Apps Script web app).
 *
 * Restrictions:
 *  - The script itself is limited to the `drive.file` scope (tools/appsscript.json): it can only
 *    access files and folders it created, never the rest of the Drive.
 *  - Every request is signed by the device with HMAC-SHA256 using SECRET; the secret itself is
 *    never sent. Requests with a bad signature, older than MAX_CLOCK_SKEW_S or replayed (same
 *    nonce) are rejected before the Drive is touched.
 *  - doPost can only create a new file in one folder: no listing, reading, overwriting or deleting.
 *  - Daily limit of files and bytes, so a stolen secret cannot flood the Drive.
 *
 * Setup (see README):
 *   1. script.google.com -> New project. Project Settings -> "Show appsscript.json manifest file
 *      in editor", replace it with tools/appsscript.json, paste this file into Code.gs.
 *   2. Run `setup` once and grant access ("only the specific Google Drive files you use with
 *      this app"). It creates the "SentinelPi" folder and a SECRET (Project Settings -> Script properties).
 *   3. Deploy -> New deployment -> Web app: Execute as "Me", Who has access "Anyone".
 *      Copy the /exec URL into secrets/upload.env on the device.
 *   After editing the script: Deploy -> Manage deployments -> Edit -> Version "New version".
 *   To revoke a leaked secret: delete the SECRET property and run `setup` again.
 */

const FOLDER_NAME = 'SentinelPi';
const FOLDER_MIME = 'application/vnd.google-apps.folder';
const NAME_RE = /^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$/;
const HEX_RE = /^[0-9a-f]+$/;
const MAX_BYTES = 35 * 1024 * 1024;
const MAX_CLOCK_SKEW_S = 300;
const MAX_FILES_PER_DAY = 500;
const MAX_BYTES_PER_DAY = 1024 * 1024 * 1024;

function setup() {
  const props = PropertiesService.getScriptProperties();
  if (!props.getProperty('FOLDER_ID')) {
    const folder = Drive.Files.create({ name: FOLDER_NAME, mimeType: FOLDER_MIME });
    props.setProperty('FOLDER_ID', folder.id);
  }
  if (!props.getProperty('SECRET')) {
    props.setProperty('SECRET', (Utilities.getUuid() + Utilities.getUuid()).replace(/-/g, ''));
  }
  // The secret is deliberately not logged: execution logs are stored by Google.
  console.log('Folder: https://drive.google.com/drive/folders/' + props.getProperty('FOLDER_ID'));
  console.log('SECRET set - copy it from Project Settings -> Script properties into UPLOAD_SECRET');
}

function doPost(e) {
  const props = PropertiesService.getScriptProperties();
  const secret = props.getProperty('SECRET');
  const folderId = props.getProperty('FOLDER_ID');
  let req;
  try {
    req = JSON.parse(e.postData.contents);
  } catch (err) {
    return reply({ ok: false, error: 'bad request' });
  }

  // 1. Authentication - cheap checks first, nothing on the Drive is touched before they pass.
  const name = String(req.name || '');
  const type = String(req.mimeType || '');
  const digest = String(req.sha256 || '');
  const nonce = String(req.nonce || '');
  const ts = Number(req.ts);
  if (!secret || !HEX_RE.test(String(req.sig || '')) || !HEX_RE.test(digest) || !HEX_RE.test(nonce)) {
    return reply({ ok: false, error: 'unauthorized' });
  }
  const expected = hex(Utilities.computeHmacSha256Signature([ts, nonce, name, type, digest].join('\n'), secret));
  if (!safeEqual(expected, String(req.sig))) return reply({ ok: false, error: 'unauthorized' });
  if (!isFinite(ts) || Math.abs(Date.now() / 1000 - ts) > MAX_CLOCK_SKEW_S) {
    return reply({ ok: false, error: 'stale request' });
  }

  // 2. Validation of the (now authenticated) request.
  // The regex also guarantees the name is safe inside the Drive query below.
  if (!NAME_RE.test(name)) return reply({ ok: false, error: 'bad name' });
  const bytes = Utilities.base64Decode(String(req.data || ''));
  if (bytes.length > MAX_BYTES) return reply({ ok: false, error: 'too large' });
  if (hex(Utilities.computeDigest(Utilities.DigestAlgorithm.SHA_256, bytes)) !== digest) {
    return reply({ ok: false, error: 'checksum mismatch' });
  }

  const lock = LockService.getScriptLock();
  lock.waitLock(30000);
  try {
    // 3. Replay protection: a nonce is accepted once (kept longer than the clock window).
    const cache = CacheService.getScriptCache();
    if (cache.get('nonce:' + nonce)) return reply({ ok: false, error: 'replay' });
    cache.put('nonce:' + nonce, '1', 2 * MAX_CLOCK_SKEW_S + 60);

    // 4. A retry after a lost response must not create a copy.
    const existing = Drive.Files.list({
      q: `name = '${name}' and '${folderId}' in parents and trashed = false`,
      fields: 'files(id)',
      pageSize: 1,
    });
    if (existing.files && existing.files.length) return reply({ ok: true, duplicate: true });

    // 5. Daily limit.
    const day = 'usage:' + Utilities.formatDate(new Date(), Session.getScriptTimeZone(), 'yyyy-MM-dd');
    const usage = JSON.parse(props.getProperty(day) || '{"files":0,"bytes":0}');
    if (usage.files + 1 > MAX_FILES_PER_DAY || usage.bytes + bytes.length > MAX_BYTES_PER_DAY) {
      return reply({ ok: false, error: 'daily limit' });
    }

    const mime = type || 'application/octet-stream';
    Drive.Files.create({ name: name, parents: [folderId], mimeType: mime }, Utilities.newBlob(bytes, mime, name));

    usage.files += 1;
    usage.bytes += bytes.length;
    props.getKeys()
      .filter((k) => k.startsWith('usage:') && k !== day)
      .forEach((k) => props.deleteProperty(k));
    props.setProperty(day, JSON.stringify(usage));
  } finally {
    lock.releaseLock();
  }
  return reply({ ok: true });
}

function hex(bytes) {
  return bytes.map((b) => ((b + 256) % 256).toString(16).padStart(2, '0')).join('');
}

function safeEqual(a, b) {
  if (a.length !== b.length) return false;
  let diff = 0;
  for (let i = 0; i < a.length; i++) diff |= a.charCodeAt(i) ^ b.charCodeAt(i);
  return diff === 0;
}

function reply(obj) {
  return ContentService.createTextOutput(JSON.stringify(obj)).setMimeType(ContentService.MimeType.JSON);
}
