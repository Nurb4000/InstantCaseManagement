"""Shared CSV helpers.

L9: spreadsheet programs treat cells beginning with ``=``, ``+``, ``-`` or ``@``
as formulas. Case titles, descriptions, usernames and audit details are all
user-controlled, so exports must neutralise those values before writing them.
We also emit a UTF-8 BOM so Excel opens non-ASCII text correctly.
"""
import csv
from io import StringIO

from flask import Response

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
