"""AI customer support endpoint."""

from fastapi import APIRouter, Depends
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.orm import Session

from app.database import get_db
from app.dependencies import AuthContext, get_current_auth
from app.schemas.support import SupportAskRequest, SupportAskResponse
from app.services.support_service import answer_support_question

router = APIRouter(prefix="/api/support", tags=["Support"])
_optional_bearer = HTTPBearer(auto_error=False)


def _get_optional_auth(
    credentials: HTTPAuthorizationCredentials | None = Depends(_optional_bearer),
    db: Session = Depends(get_db),
) -> AuthContext | None:
    if credentials is None:
        return None
    return get_current_auth(credentials=credentials, db=db)


@router.post("/ask", response_model=SupportAskResponse)
def ask_support(
    payload: SupportAskRequest,
    auth: AuthContext | None = Depends(_get_optional_auth),
    db: Session = Depends(get_db),
) -> SupportAskResponse:
    """Answer order questions using verified database tools and delay classification."""
    return answer_support_question(db, payload, auth=auth)
