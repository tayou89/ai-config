// The morning decision report's mail relay, a web app in the user's own Google account (decision 2026-12-11).
// It mails only the account's owner, only with a key whose SHA-256 it stored at the first enrollment, at most three
// times a day, plain text under a fixed subject prefix, so a leaked key can only put up to three fake reports in the
// owner's inbox. It keeps no request text: nothing here writes to the log, and the manifest turns exception logging off.
// Paste into the editor's Code.gs; scripts/daily-decisions.py mail and mail-setup call it.

const SUBJECT_PREFIX = '[아침 결정 보고 · 자동 발송] ';
const SENDER_NAME = '아침 결정 보고';
const DAILY_LIMIT = 3;
const SUBJECT_LIMIT = 150;
const BODY_LIMIT = 20000;
const SECRET_MIN_LENGTH = 32;
const SECRET_MAX_LENGTH = 256;
const LOCK_WAIT_MILLISECONDS = 10000;
const HASH_PROPERTY = 'secret_sha256';
const COUNT_PROPERTY_PREFIX = 'sent_';
const DATE_FORMAT = 'yyyy-MM-dd';
const BYTE_MASK = 0xff;
const HEX_RADIX = 16;
const HEX_DIGITS = 2;
const LINE_BREAKS = /[\r\n]+/g;
const ACTION = { ENROLL: 'enroll', SEND: 'send' };
const ERROR = {
    BAD_REQUEST: 'bad-request',
    UNKNOWN_ACTION: 'unknown-action',
    POST_ONLY: 'post-only',
    BUSY: 'busy',
    ALREADY_ENROLLED: 'already-enrolled',
    SHORT_SECRET: 'short-secret',
    NOT_ENROLLED: 'not-enrolled',
    UNAUTHORIZED: 'unauthorized',
    INVALID_TEXT: 'invalid-text',
    TOO_LONG: 'too-long',
    DAILY_LIMIT: 'daily-limit',
    SEND_FAILED: 'send-failed',
    SERVICE_FAILED: 'service-failed',
};

// A web app handler: a Google service that fails (a lock, the properties, a revoked permission) answers one error word
// instead of Google's HTML error page.
function doPost(event) {
    try {
        const request = parseRequest(event);

        if (request) {
            return makeReply(runLocked(request));
        } else {
            return makeReply(makeFailure(ERROR.BAD_REQUEST));
        }
    } catch {
        return makeReply(makeFailure(ERROR.SERVICE_FAILED));
    }
}

function doGet() {
    return makeReply(makeFailure(ERROR.POST_ONLY));
}

function parseRequest(event) {
    try {
        const request = JSON.parse(event.postData.contents);

        return request && typeof request === 'object' ? request : undefined;
    } catch {
        // A body that is not JSON is answered as a bad request by the caller.
    }
}

function runLocked(request) {
    const lock = LockService.getScriptLock();

    if (lock.tryLock(LOCK_WAIT_MILLISECONDS)) {
        try {
            return runAction(request);
        } finally {
            lock.releaseLock();
        }
    } else {
        return makeFailure(ERROR.BUSY);
    }
}

function runAction(request) {
    if (request.action === ACTION.ENROLL) {
        return enrollSecret(request.secret);
    } else if (request.action === ACTION.SEND) {
        return sendReport(request);
    } else {
        return makeFailure(ERROR.UNKNOWN_ACTION);
    }
}

function enrollSecret(secret) {
    const properties = PropertiesService.getScriptProperties();

    if (properties.getProperty(HASH_PROPERTY)) {
        return makeFailure(ERROR.ALREADY_ENROLLED);
    } else if (typeof secret !== 'string' || secret.length < SECRET_MIN_LENGTH || secret.length > SECRET_MAX_LENGTH) {
        return makeFailure(ERROR.SHORT_SECRET);
    } else {
        properties.setProperty(HASH_PROPERTY, hashText(secret));
        return { ok: true };
    }
}

function sendReport(request) {
    const properties = PropertiesService.getScriptProperties();
    const storedHash = properties.getProperty(HASH_PROPERTY);
    const today = Utilities.formatDate(new Date(), Session.getScriptTimeZone(), DATE_FORMAT);
    const countProperty = COUNT_PROPERTY_PREFIX + today;
    const sentToday = Number(properties.getProperty(countProperty) || 0);

    if (!storedHash) {
        return makeFailure(ERROR.NOT_ENROLLED);
    } else if (!isKeyText(request.secret) || !isSameText(hashText(request.secret), storedHash)) {
        return makeFailure(ERROR.UNAUTHORIZED);
    } else if (!isMailText(request.subject) || !isMailText(request.body)) {
        return makeFailure(ERROR.INVALID_TEXT);
    } else if (request.subject.length > SUBJECT_LIMIT || request.body.length > BODY_LIMIT) {
        return makeFailure(ERROR.TOO_LONG);
    } else if (!Number.isFinite(sentToday) || sentToday >= DAILY_LIMIT) {
        return makeFailure(ERROR.DAILY_LIMIT);
    } else {
        return deliverMail(properties, countProperty, sentToday, request);
    }
}

function deliverMail(properties, countProperty, sentToday, request) {
    if (sendMessage(request)) {
        recordSent(properties, countProperty, sentToday);
        return { ok: true };
    } else {
        return makeFailure(ERROR.SEND_FAILED);
    }
}

// The owner's address is read here, inside the try, since a revoked permission fails on that read.
function sendMessage(request) {
    try {
        const owner = Session.getEffectiveUser().getEmail();

        if (owner) {
            MailApp.sendEmail({
                to: owner,
                subject: SUBJECT_PREFIX + request.subject.replace(LINE_BREAKS, ' '),
                body: request.body,
                name: SENDER_NAME,
            });
            return true;
        } else {
            return false;
        }
    } catch {
        return false;
    }
}

// Auxiliary to a mail that already went out: a count that cannot be stored must not report the mail as failed.
function recordSent(properties, countProperty, sentToday) {
    try {
        for (const key of properties.getKeys()) {
            if (key.startsWith(COUNT_PROPERTY_PREFIX) && key !== countProperty) {
                properties.deleteProperty(key);
            }
        }
        properties.setProperty(countProperty, String(sentToday + 1));
    } catch {
        // The next request reads the count again; Google keeps no other copy to repair.
    }
}

// Utilities.computeDigest gives signed bytes (-128 to 127), so each is masked before it becomes two hex digits.
function hashText(text) {
    const bytes = Utilities.computeDigest(Utilities.DigestAlgorithm.SHA_256, text, Utilities.Charset.UTF_8);

    return bytes.map((value) => (value & BYTE_MASK).toString(HEX_RADIX).padStart(HEX_DIGITS, '0')).join('');
}

// Compares every character, so the time taken does not tell how much of a guessed key matched.
function isSameText(left, right) {
    let difference = left.length ^ right.length;

    for (let index = 0; index < Math.min(left.length, right.length); index += 1) {
        difference |= left.charCodeAt(index) ^ right.charCodeAt(index);
    }
    return difference === 0;
}

function isKeyText(value) {
    return typeof value === 'string' && value.length <= SECRET_MAX_LENGTH;
}

function isMailText(value) {
    return typeof value === 'string' && value.length > 0;
}

function makeFailure(error) {
    return { ok: false, error };
}

function makeReply(result) {
    return ContentService.createTextOutput(JSON.stringify(result)).setMimeType(ContentService.MimeType.JSON);
}
