"""The text of every posted form, checked once for all routes (#306). The website posts two, which
sign out; a form from anywhere else gets this far too.

A multipart form names its own encoding, and some encodings can spell half of a surrogate pair,
which is no character: no database stores it and no answer can hold it. The JSON API checks its
bodies the same way (`RequestModel` in `app/api/v1/schemas.py`). The framework decodes addresses
without ever failing.
"""

from fastapi import HTTPException, Request, status

from app.csrf import SAFE_METHODS, has_form
from app.domain.safe_input import is_unicode

INVALID_TEXT = "The form holds a character that is not valid Unicode."


async def verify_form_text(request: Request) -> None:
    """App-wide dependency: refuse a form with invalid characters before any route sees it.
    Starlette keeps the parsed form, so nothing is read twice."""
    if request.method in SAFE_METHODS or not has_form(request):
        return
    try:
        form = await request.form()
    except UnicodeError:  # an encoding that decodes nothing
        raise HTTPException(status.HTTP_400_BAD_REQUEST, INVALID_TEXT) from None
    for name, value in form.multi_items():
        if not is_unicode(name) or (isinstance(value, str) and not is_unicode(value)):
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, INVALID_TEXT)
