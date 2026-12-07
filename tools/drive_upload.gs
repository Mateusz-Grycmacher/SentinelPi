/**
 * SentinelPi endpoint (Google Apps Script web app): write-only Drive upload and e-mail alerts.
 *
 * Restrictions:
 *  - The script is limited to the `drive.file` and `script.send_mail` scopes
 *    (tools/appsscript.json): it can only access files and folders it created, never the rest of
 *    the Drive, and it can send e-mail but not read the mailbox.
 *  - Every request is signed by the device with HMAC-SHA256 using SECRET; the secret itself is
 *    never sent. Requests with a bad signature, older than MAX_CLOCK_SKEW_S or replayed (same
 *    nonce) are rejected before the Drive or the mail is touched.
 *  - Upload can only create a new file in one folder: no listing, reading, overwriting or deleting.
 *  - E-mail goes only to the addresses in the MAIL_TO script property; the request cannot choose
 *    the recipients, so a stolen secret cannot be used to send mail to anyone else.
 *  - Daily limits of files, bytes and e-mails, so a stolen secret cannot flood the Drive or the inbox.
 *
 * Setup (see README):
 *   1. script.google.com -> New project. Project Settings -> "Show appsscript.json manifest file
 *      in editor", replace it with tools/appsscript.json, paste this file into Code.gs.
 *   2. Project Settings -> Script properties -> add MAIL_TO (comma-separated addresses) for e-mail alerts.
 *   3. Run `setup` once and grant access ("only the specific Google Drive files you use with this
 *      app" and "send email as you"). It creates the "SentinelPi" folder and a SECRET.
 *   4. Deploy -> New deployment -> Web app: Execute as "Me", Who has access "Anyone".
 *      Copy the /exec URL into secrets/upload.env on the device.
 *   After editing the script: Deploy -> Manage deployments -> Edit -> Version "New version".
 *   To revoke a leaked secret: delete the SECRET property and run `setup` again.
 */

const FOLDER_NAME = 'SentinelPi';
const FOLDER_MIME = 'application/vnd.google-apps.folder';
const NAME_RE = /^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$/;
const HEX_RE = /^[0-9a-f]+$/;
const EMAIL_RE = /^[^@\s,;]+@[^@\s,;]+\.[^@\s,;]+$/;
const MAX_BYTES = 35 * 1024 * 1024;
const MAX_CLOCK_SKEW_S = 300;
const MAX_FILES_PER_DAY = 500;
const MAX_BYTES_PER_DAY = 1024 * 1024 * 1024;
const MAX_MAILS_PER_DAY = 50;
const MAX_SUBJECT = 200;
const MAX_TEXT = 5000;
const MAX_IMAGE_BYTES = 5 * 1024 * 1024;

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
  const to = recipients();
  console.log(to.length
    ? 'E-mail alerts to ' + to.length + ' address(es), quota left today: ' + MailApp.getRemainingDailyQuota()
    : 'E-mail alerts off: add the MAIL_TO script property (comma-separated addresses)');
}

function doPost(e) {
  let req;
  try {
    req = JSON.parse(e.postData.contents);
  } catch (err) {
    return reply({ ok: false, error: 'bad request' });
  }
  if (!req || typeof req !== 'object') return reply({ ok: false, error: 'bad request' });
  return reply(req.action === 'mail' ? handleMail(req) : handleUpload(req));
}

function handleUpload(req) {
  // 1. Authentication - cheap checks first, nothing on the Drive is touched before they pass.
  const name = String(req.name || '');
  const type = String(req.mimeType || '');
  const digest = String(req.sha256 || '');
  if (!HEX_RE.test(digest)) return { ok: false, error: 'unauthorized' };
  const denied = authenticate(req, [name, type, digest]);
  if (denied) return { ok: false, error: denied };

  // 2. Validation of the (now authenticated) request.
  // The regex also guarantees the name is safe inside the Drive query below.
  if (!NAME_RE.test(name)) return { ok: false, error: 'bad name' };
  const bytes = Utilities.base64Decode(String(req.data || ''));
  if (bytes.length > MAX_BYTES) return { ok: false, error: 'too large' };
  if (hex(Utilities.computeDigest(Utilities.DigestAlgorithm.SHA_256, bytes)) !== digest) {
    return { ok: false, error: 'checksum mismatch' };
  }

  const folderId = PropertiesService.getScriptProperties().getProperty('FOLDER_ID');
  const lock = LockService.getScriptLock();
  lock.waitLock(30000);
  try {
    // 3. Replay protection.
    if (!useNonce(String(req.nonce))) return { ok: false, error: 'replay' };

    // 4. A retry after a lost response must not create a copy.
    const existing = Drive.Files.list({
      q: `name = '${name}' and '${folderId}' in parents and trashed = false`,
      fields: 'files(id)',
      pageSize: 1,
    });
    if (existing.files && existing.files.length) return { ok: true, duplicate: true };

    // 5. Daily limit.
    if (!takeQuota('files', bytes.length, MAX_FILES_PER_DAY, MAX_BYTES_PER_DAY)) {
      return { ok: false, error: 'daily limit' };
    }
    const mime = type || 'application/octet-stream';
    Drive.Files.create({ name: name, parents: [folderId], mimeType: mime }, Utilities.newBlob(bytes, mime, name));
  } finally {
    lock.releaseLock();
  }
  return { ok: true };
}

function handleMail(req) {
  // 1. Authentication. The "action:mail" part (":" is not allowed in file names) keeps upload and
  //    mail signatures apart.
  const subject = String(req.subject || '');
  const text = String(req.text || '');
  const imageDigest = String(req.imageSha256 || '');
  if (imageDigest && !HEX_RE.test(imageDigest)) return { ok: false, error: 'unauthorized' };
  const denied = authenticate(req, ['action:mail', sha256Text(subject), sha256Text(text), imageDigest]);
  if (denied) return { ok: false, error: denied };

  // 2. Validation.
  if (!subject || subject.length > MAX_SUBJECT || text.length > MAX_TEXT) return { ok: false, error: 'bad request' };
  const attachments = [];
  if (imageDigest) {
    const bytes = Utilities.base64Decode(String(req.image || ''));
    if (bytes.length > MAX_IMAGE_BYTES) return { ok: false, error: 'too large' };
    if (hex(Utilities.computeDigest(Utilities.DigestAlgorithm.SHA_256, bytes)) !== imageDigest) {
      return { ok: false, error: 'checksum mismatch' };
    }
    attachments.push(Utilities.newBlob(bytes, 'image/jpeg', 'alarm.jpg'));
  }
  const to = recipients();
  if (!to.length) return { ok: false, error: 'mail not configured' };

  const lock = LockService.getScriptLock();
  lock.waitLock(30000);
  try {
    if (!useNonce(String(req.nonce))) return { ok: false, error: 'replay' };
    if (MailApp.getRemainingDailyQuota() < to.length) return { ok: false, error: 'mail quota' };
    if (!takeQuota('mail', 0, MAX_MAILS_PER_DAY, Infinity)) return { ok: false, error: 'daily limit' };
    const folderId = PropertiesService.getScriptProperties().getProperty('FOLDER_ID');
    const body = text + (folderId ? '\n\nNagrania: https://drive.google.com/drive/folders/' + folderId : '');
    MailApp.sendEmail({ to: to.join(','), subject: subject, body: body, name: 'SentinelPi', attachments: attachments });
  } finally {
    lock.releaseLock();
  }
  return { ok: true };
}

/** Returns '' when the signature and the timestamp are valid, otherwise the error. */
function authenticate(req, parts) {
  const secret = PropertiesService.getScriptProperties().getProperty('SECRET');
  const sig = String(req.sig || '');
  const nonce = String(req.nonce || '');
  const ts = Number(req.ts);
  if (!secret || !HEX_RE.test(sig) || !HEX_RE.test(nonce)) return 'unauthorized';
  const expected = hex(Utilities.computeHmacSha256Signature([ts, nonce].concat(parts).join('\n'), secret));
  if (!safeEqual(expected, sig)) return 'unauthorized';
  if (!isFinite(ts) || Math.abs(Date.now() / 1000 - ts) > MAX_CLOCK_SKEW_S) return 'stale request';
  return '';
}

/** A nonce is accepted once (kept longer than the clock window). Call under the script lock. */
function useNonce(nonce) {
  const cache = CacheService.getScriptCache();
  if (cache.get('nonce:' + nonce)) return false;
  cache.put('nonce:' + nonce, '1', 2 * MAX_CLOCK_SKEW_S + 60);
  return true;
}

/** Counts one item of `kind` for today; false when the daily limit would be exceeded. Call under the lock. */
function takeQuota(kind, bytes, maxCount, maxBytes) {
  const props = PropertiesService.getScriptProperties();
  const day = Utilities.formatDate(new Date(), Session.getScriptTimeZone(), 'yyyy-MM-dd');
  const key = 'usage:' + kind + ':' + day;
  const usage = JSON.parse(props.getProperty(key) || '{"count":0,"bytes":0}');
  if (usage.count + 1 > maxCount || usage.bytes + bytes > maxBytes) return false;
  usage.count += 1;
  usage.bytes += bytes;
  props.getKeys()
    .filter((k) => k.startsWith('usage:') && !k.endsWith(':' + day))
    .forEach((k) => props.deleteProperty(k));
  props.setProperty(key, JSON.stringify(usage));
  return true;
}

function recipients() {
  const raw = PropertiesService.getScriptProperties().getProperty('MAIL_TO') || '';
  return raw.split(/[,;\s]+/).filter((a) => EMAIL_RE.test(a));
}

function sha256Text(text) {
  return hex(Utilities.computeDigest(Utilities.DigestAlgorithm.SHA_256, text, Utilities.Charset.UTF_8));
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
