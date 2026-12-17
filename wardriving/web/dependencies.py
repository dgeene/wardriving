from typing import Annotated

from fastapi import Depends, Request
from sqlalchemy.orm import Session


def database(request: Request):
    with Session(request.app.state.engine) as db:
        # sqlite3's legacy transaction mode does not BEGIN on SELECT. Pin one
        # read snapshot so pagination counts and items agree during an import.
        db.connection().exec_driver_sql('BEGIN')
        yield db  # close rolls the read-only transaction back


DB = Annotated[Session, Depends(database)]
