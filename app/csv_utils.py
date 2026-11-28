"""Shared CSV helpers.

L9: spreadsheet programs treat cells beginning with ``=``, ``+``, ``-`` or ``@``
as formulas. Case titles, descriptions, usernames and audit details are all
user-controlled, so exports must neutralise those values before writing them.
We also emit a UTF-8 BOM so Excel opens non-ASCII text correctly.
"""
import csv
from datetime import datetime
from io import StringIO

from email_validator import EmailNotValidError, validate_email
from flask import Response, current_app

FORMULA_PREFIXES = ('=', '+', '-', '@', '\t', '\r')


def safe_cell(value):
    """Return a spreadsheet-safe string for ``value`` (empty string for None)."""
    if value is None:
        return ''
    text = str(value)
    if text.startswith(FORMULA_PREFIXES):
        return "'" + text
    return text


def csv_text(rows):
    """Render rows as UTF-8 BOM-prefixed CSV text (M7: audit archives)."""
    out = StringIO()
    writer = csv.writer(out)
    for row in rows:
        writer.writerow([safe_cell(cell) for cell in row])
    return '\ufeff' + out.getvalue()


def csv_response(rows, filename):
    """Build an UTF-8 BOM-prefixed CSV response from an iterable of rows."""
    return Response(csv_text(rows),
                    content_type='text/csv; charset=utf-8',
                    headers={'Content-Disposition':
                             f'attachment; filename={filename}'})


def stream_csv_response(rows, filename):
    """M24: stream CSV rows so large exports never materialise in memory.

    ``rows`` may be a SQLAlchemy query using ``yield_per``. The generator runs
    inside a captured app context because Flask closes the request context
    before a streamed response is consumed.
    """
    app = current_app._get_current_object()

    def generate():
        with app.app_context():
            out = StringIO()
            writer = csv.writer(out)
            yield '\ufeff'
            for row in rows:
                out.seek(0)
                out.truncate(0)
                writer.writerow([safe_cell(cell) for cell in row])
                yield out.getvalue()

    return Response(generate(), content_type='text/csv; charset=utf-8',
                    headers={'Content-Disposition':
                             f'attachment; filename={filename}'})


def _import_rows(text):
    reader = csv.DictReader(StringIO(text.lstrip('\ufeff')))
    return [r for r in reader if any((v or '').strip() for v in r.values())]


_CSV_DATE_FORMATS = (
    '%Y-%m-%d %H:%M:%S.%f', '%Y-%m-%d %H:%M:%S', '%Y-%m-%d %H:%M', '%Y-%m-%d',
    '%Y-%m-%dT%H:%M:%S.%f', '%Y-%m-%dT%H:%M:%S', '%Y-%m-%dT%H:%M:%SZ',
)


def _parse_csv_datetime(value):
    """M5: parse an exported date; empty means None, bad input raises ValueError."""
    text = (value or '').strip()
    if not text:
        return None
    for fmt in _CSV_DATE_FORMATS:
        try:
            return datetime.strptime(text, fmt)
        except ValueError:
            continue
    raise ValueError(f'"{text}" is not a valid date')


def _parse_csv_int(value):
    """M5: exported pause seconds may be blank/fractional; store whole seconds."""
    text = (value or '').strip()
    if not text:
        return 0
    try:
        return max(0, int(float(text)))
    except ValueError:
        raise ValueError(f'SLA Paused (s) "{text}" is not a number')


IMPORT_STATUSES = ('open', 'in progress', 'resolved')
IMPORT_PRIORITIES = ('P1', 'P2', 'P3', 'P4', 'P5')


def _parse_import_fields(row):
    """M5: validate and normalise every supported CSV column before preview."""
    fields, problems = {}, []
    for column, key in (('Created', 'created_date'), ('Resolved', 'resolved_date')):
        try:
            fields[key] = _parse_csv_datetime(row.get(column))
        except ValueError as exc:
            problems.append(f'{column}: {exc}')

    status = (row.get('Status') or '').strip().lower()
    if status and status not in IMPORT_STATUSES:
        problems.append(f'Status "{status}" is not one of '
                        f'{", ".join(IMPORT_STATUSES)}')
    fields['status'] = status or 'open'

    priority = (row.get('Priority') or '').strip().upper()
    if priority and priority not in IMPORT_PRIORITIES:
        problems.append(f'Priority "{priority}" must be P1–P5')
    fields['priority'] = priority or None

    try:
        fields['sla_total_paused_seconds'] = _parse_csv_int(row.get('SLA Paused (s)'))
    except ValueError as exc:
        problems.append(str(exc))

    customer_email = (row.get('Submitted For Email') or '').strip()
    if customer_email:
        try:
            customer_email = validate_email(
                customer_email, check_deliverability=False).normalized
        except EmailNotValidError as exc:
            problems.append(f'Submitted For Email: {exc}')
    fields['submitted_for_email'] = customer_email or None

    fields['sla_status'] = (row.get('SLA Status') or '').strip() or None
    fields['ola_status'] = (row.get('OLA Status') or '').strip() or None
    # An export-format file carries timer columns; restore them verbatim
    # instead of starting fresh clocks at import time.
    fields['restore_timers'] = bool(
        fields['sla_status'] or fields['ola_status']
        or fields['sla_total_paused_seconds'])
    return fields, problems
