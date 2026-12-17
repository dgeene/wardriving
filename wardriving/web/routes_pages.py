from typing import Annotated

from fastapi import APIRouter, Query, Request
from fastapi.responses import RedirectResponse

from ..services import queries
from ..models import MacAddress
from ..services.storage import ImportProblem
from .dependencies import DB
from .schemas import MapSelection, NetworkFilters, Pagination, SessionFilters, StatusFilter
from .security import csrf_token, set_csrf_cookie
from .uploads import import_upload

router = APIRouter()


class SessionPageFilters(SessionFilters):
    status: StatusFilter = 'all'


def render(request, name, *, status_code=200, **context):
    token = csrf_token(request)
    response = request.app.state.templates.TemplateResponse(
        request=request, name=name,
        context=dict(csrf_token=token, **context), status_code=status_code)
    set_csrf_cookie(response, request, token)
    return response


@router.get('/')
def index():
    return RedirectResponse('/sessions', status_code=307)


@router.get('/map')
def map_page(request: Request, db: DB, filters: Annotated[MapSelection, Query()]):
    selected = queries.session_detail(db, filters.session_id) if filters.session_id else None
    mac = db.get(MacAddress, filters.mac_id) if filters.mac_id else None
    if filters.mac_id and mac is None:
        raise ImportProblem('not_found', 'MAC address not found')
    sessions = queries.sessions(db, limit=50)
    settings = request.app.state.settings
    selected_view = ({key: selected[key] for key in
                      ('id', 'display_name', 'status', 'gps_coverage', 'bounds', 'counts')}
                     if selected else None)
    session_page = dict(items=[dict(id=row['id'], display_name=row['display_name'])
                               for row in sessions['items']],
                        total=sessions['total'], page=sessions['page'], limit=sessions['limit'])
    config = dict(tileUrl=settings.tile_url, maxFeatures=settings.max_map_features,
                  initialSession=selected_view, sessionPage=session_page,
                  initialFilters=filters.model_dump(mode='json'))
    return render(request, 'map.html', title='Sighting map', config=config,
                  filters=filters, tile_attribution=settings.tile_attribution,
                  tile_attribution_url=settings.tile_attribution_url,
                  tile_enabled=bool(settings.tile_url))


@router.get('/sessions')
def sessions(request: Request, db: DB, filters: Annotated[SessionPageFilters, Query()]):
    return render(request, 'sessions.html', title='Scan sessions',
                  result=queries.sessions(db, **filters.model_dump()), filters=filters,
                  max_upload_bytes=request.app.state.settings.max_upload_bytes)


@router.post('/imports')
async def upload(request: Request):
    result = await import_upload(request)
    if result.status == 'failed':
        return render(request, 'upload_result.html', status_code=422,
                      title='Import failed', result=result)
    suffix = '?already_imported=1' if result.already_imported else ''
    return RedirectResponse(f'/sessions/{result.session_id}{suffix}', status_code=303)


@router.get('/sessions/{session_id}')
def session_detail(request: Request, session_id: int, db: DB,
                   filters: Annotated[NetworkFilters, Query()]):
    return render(request, 'session.html', title='Session detail',
                  capture=queries.session_detail(db, session_id),
                  result=queries.networks(db, session_id, **filters.model_dump()),
                  issue_preview=queries.issues(db, session_id, limit=5), filters=filters)


@router.get('/sessions/{session_id}/issues')
def issues(request: Request, session_id: int, db: DB,
           pagination: Annotated[Pagination, Query()]):
    return render(request, 'issues.html', title='Import diagnostics', session_id=session_id,
                  result=queries.issues(db, session_id, **pagination.model_dump()))


@router.get('/networks/{network_id}')
def network(request: Request, network_id: int, db: DB,
            pagination: Annotated[Pagination, Query()]):
    return render(request, 'network.html', title='Network observations',
                  result=queries.observations(db, network_id, **pagination.model_dump()))


@router.get('/macs/{mac_id}')
def mac(request: Request, mac_id: int, db: DB,
        pagination: Annotated[Pagination, Query()]):
    return render(request, 'mac.html', title='MAC history',
                  result=queries.mac_history(db, mac_id, **pagination.model_dump()))
