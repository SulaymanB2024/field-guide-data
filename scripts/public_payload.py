"""Remove credentials embedded in structured public-source captures before publication."""
import gzip
import re
from pathlib import Path

TOKEN = re.compile(
    rb'(?<![A-Za-z0-9])(?:gh[pousr]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{40,}'
    rb'|sk-(?:proj-)?[A-Za-z0-9_-]{39,}|AIza[0-9A-Za-z_-]{35}|AKIA[A-Z0-9]{16}'
    rb'|xox[baprs]-[A-Za-z0-9-]{20,})(?![A-Za-z0-9])')
JWT = re.compile(rb'eyJ[A-Za-z0-9_-]{12,}\.[A-Za-z0-9_-]{12,}\.[A-Za-z0-9_-]{12,}')
BEARER = re.compile(rb'(Bearer )[A-Za-z0-9_-]{20,}', re.I)
KEY_FIELD = re.compile(
    rb'("(?:access_token|refresh_token|client_secret|password|session_cookie|api_key)"\s*:\s*")'
    rb'[^" \\]{8,}', re.I)
QUERY = re.compile(
    rb'((?:[?&]|\\u0026)(?:api[_-]?key|access[_-]?token|client[_-]?secret'
    rb'|auth[_-]?token|session[_-]?token|signature|x-amz-credential|x-amz-security-token'
    rb'|x-amz-signature)\s*=)[A-Za-z0-9_.%+/-]{10,}', re.I)
REDACTED = b'[redacted]'

# These source families include raw browser payloads or URL manifests with signed links.
REVIEWED_FAMILIES = {
    'housing_facts', 'ut_housing_facts', 'rent_history', 'safety',
    'tamu_acquisition', 'tamu_publisher_payloads',
}


def scrub(line):
    line = TOKEN.sub(REDACTED, line)
    line = JWT.sub(REDACTED, line)
    for expression in (BEARER, KEY_FIELD, QUERY):
        line = expression.sub(rb'\1' + REDACTED, line)
    return line


def prepare(path):
    """Rewrite only files with redactions and preserve all other source bytes."""
    path = Path(path)
    temporary = path.with_name(path.name + '.redacting')
    changed = False
    try:
        with gzip.open(path, 'rb') as source, gzip.open(temporary, 'wb', compresslevel=4) as target:
            for line in source:
                clean = scrub(line)
                changed |= clean != line
                target.write(clean)
        if changed:
            temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)
    return changed
