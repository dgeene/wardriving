"""One bounded multipart path for HTML forms and the JSON API."""
from fastapi import HTTPException, Request
from pydantic import ValidationError
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import UploadFile

from ..parsers.base import ParseOptions
from ..services.imports import ImportOptions
from .schemas import ImportResponse, UploadOptions
from .security import verify_csrf


async def import_upload(request: Request):
    if not request.headers.get('content-type', '').lower().startswith('multipart/form-data;'):
        raise HTTPException(415, 'A multipart file upload is required')
    async with request.form(max_files=1, max_fields=6, max_part_size=8192) as form:
        verify_csrf(request, form)
        allowed = {'file', 'csrf_token', *UploadOptions.model_fields}
        if any(key not in allowed or len(form.getlist(key)) != 1 for key in form):
            raise HTTPException(422, 'Unknown or repeated upload field')
        file = form.get('file')
        if not isinstance(file, UploadFile) or not file.filename:
            raise HTTPException(422, 'Exactly one file with a filename is required')
        raw = {key: value for key, value in form.items() if key not in ('file', 'csrf_token')}
        if raw.get('date_override') == '':
            raw.pop('date_override')
        if raw.get('format_id') == '':
            raw.pop('format_id')
        try:
            options = UploadOptions.model_validate(raw)
        except ValidationError:
            raise HTTPException(422, 'Invalid upload options') from None
        settings = request.app.state.settings
        result = await run_in_threadpool(request.app.state.imports.import_stream,
            file.file, file.filename, ImportOptions(
                parser=ParseOptions(encoding=options.encoding, date_override=options.date_override),
                strict=options.strict, retry_failed=options.retry_failed,
                format_id=options.format_id, max_bytes=settings.max_upload_bytes,
                max_issues=settings.max_issues))
        return ImportResponse.model_validate(result.to_dict())
