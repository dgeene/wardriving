from typing import Annotated

from fastapi import APIRouter, Query, Request
from fastapi.responses import JSONResponse

from ..parsers.netstumbler_text import VARIANTS
from ..services import map_queries, queries
from .dependencies import DB
from .schemas import (CsrfResponse, ErrorResponse, FormatCapability, ImportResponse, IssuePage, MacHistory,
                      MapFilters, MapResponse, NetworkFilters, NetworkSummary, ObservationPage, Page,
                      Pagination, SessionDetail, SessionFilters, SessionSummary, UploadOptions)
from .security import csrf_token, set_csrf_cookie
from .uploads import import_upload

router = APIRouter(prefix='/api')


@router.get('/csrf', response_model=CsrfResponse)
def csrf(request: Request):
    token = csrf_token(request)
    response = JSONResponse({'csrf_token': token})
    set_csrf_cookie(response, request, token)
    return response


@router.get('/formats', response_model=list[FormatCapability])
def formats():
    return [dict(id='netstumbler_text', supported=True, variants=list(VARIANTS), note='Text export; extension optional'),
            *[dict(id=id_, supported=False, variants=[], note='Planned; not implemented')
              for id_ in ('netstumbler_ns1', 'wigle_csv', 'kismet')]]


@router.post('/imports', response_model=ImportResponse, status_code=201,
             responses={200: {'model': ImportResponse}, 422: {'model': ImportResponse | ErrorResponse}},
             openapi_extra={'requestBody': {'required': True, 'content': {'multipart/form-data': {
                 'schema': {'type': 'object', 'required': ['file'], 'properties': {
                     **UploadOptions.model_json_schema()['properties'],
                     'file': {'type': 'string', 'format': 'binary'},
                     'csrf_token': {'type': 'string', 'description': 'Alternatively send X-CSRF-Token header'}
                 }}}}}})
async def upload(request: Request):
    result = await import_upload(request)
    status = 422 if result.status == 'failed' else (200 if result.already_imported else 201)
    return JSONResponse(result.model_dump(mode='json'), status_code=status)


@router.get('/map', response_model=MapResponse)
def map_sightings(request: Request, db: DB, filters: Annotated[MapFilters, Query()]):
    """Bounded located sightings. Representatives are selected AFTER all filters."""
    options = filters.model_dump()
    options['limit'] = min(options['limit'], request.app.state.settings.max_map_features)
    return map_queries.sightings(db, **options)


@router.get('/sessions', response_model=Page[SessionSummary])
def sessions(db: DB, filters: Annotated[SessionFilters, Query()]):
    return queries.sessions(db, **filters.model_dump())


@router.get('/sessions/{session_id}', response_model=SessionDetail)
def session_detail(session_id: int, db: DB):
    return queries.session_detail(db, session_id)


@router.get('/sessions/{session_id}/issues', response_model=IssuePage)
def issues(session_id: int, db: DB, pagination: Annotated[Pagination, Query()]):
    return queries.issues(db, session_id, **pagination.model_dump())


@router.get('/sessions/{session_id}/networks', response_model=Page[NetworkSummary])
def networks(session_id: int, db: DB, filters: Annotated[NetworkFilters, Query()]):
    return queries.networks(db, session_id, **filters.model_dump())


@router.get('/networks/{network_id}/observations', response_model=ObservationPage)
def observations(network_id: int, db: DB, pagination: Annotated[Pagination, Query()]):
    return queries.observations(db, network_id, **pagination.model_dump())


@router.get('/macs/{mac_id}', response_model=MacHistory)
def mac_history(mac_id: int, db: DB, pagination: Annotated[Pagination, Query()]):
    return queries.mac_history(db, mac_id, **pagination.model_dump())
