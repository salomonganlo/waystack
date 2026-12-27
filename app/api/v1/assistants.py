"""JSON API: the assistants the developer connected (#303), for "Your account". An assistant cannot
call these: like the download and the deletion, they need the website's session (ADR 0006)."""

from typing import Self

from fastapi import APIRouter, BackgroundTasks, Request, status
from pydantic import BaseModel, Field

from app import assistants
from app.api.v1.dependencies import ApiAccountHolder
from app.api.v1.problems import (
    ASSISTANT_CONNECTED_AGAIN,
    NOT_FOUND,
    WRITE_PROBLEMS,
    ProblemError,
    problem_responses,
)
from app.utc import UtcDatetime
from app.web import CurrentTime, DbSession, RowId
from app.your_account import end_grants_at_sign_in, get_sign_in_removals

router = APIRouter(prefix="/account/assistants", tags=["Your account"])


class AssistantOut(BaseModel):
    """An assistant that can use the developer's data."""

    id: int
    name: str = Field(
        max_length=assistants.MAX_NAME,
        description="The site it belongs to, such as `assistant.example.com`, in ASCII; only the"
        " end of a long one. `Unknown assistant` when its ID does not clearly name a site.",
    )
    client_id: str = Field(
        description="Its full ID at the sign-in service, usually an address. It tells apart two"
        " assistants of one site."
    )
    first_used_at: UtcDatetime
    last_used_at: UtcDatetime = Field(description="At most an hour behind.")

    @classmethod
    def of(cls, assistant: assistants.ConnectedAssistant) -> Self:
        return cls.model_validate(assistant, from_attributes=True)


@router.get("", operation_id="list_assistants")
def list_assistants(session: DbSession, holder: ApiAccountHolder) -> list[AssistantOut]:
    """The assistants that can use the developer's data, the last used one first. One is listed
    from its first call on; in local mode there are none, as nobody signs in."""
    assert holder.developer.id is not None  # a stored developer
    found = assistants.connected_assistants(session, holder.developer.id)
    return [AssistantOut.of(assistant) for assistant in found]


@router.delete(
    "/{assistant_id}",
    operation_id="remove_assistant",
    status_code=status.HTTP_204_NO_CONTENT,
    responses=problem_responses(*WRITE_PROBLEMS, NOT_FOUND, ASSISTANT_CONNECTED_AGAIN),
)
def remove_assistant(
    request: Request,
    session: DbSession,
    holder: ApiAccountHolder,
    now: CurrentTime,
    assistant_id: RowId,
    after_the_answer: BackgroundTasks,
) -> None:
    """Remove the assistant's access: it is refused on its next call. It can only come back when
    the developer connects it again. Removing it twice is fine. When they have connected it again
    since this `id` was listed, nothing is removed (409): read the list again."""
    account = holder.signed_in.account if holder.signed_in else None
    person = (account.issuer, account.subject) if account else None
    assert holder.developer.id is not None  # a stored developer
    removal = assistants.remove_assistant(session, holder.developer.id, assistant_id, now=now)
    if removal is None:
        raise ProblemError(NOT_FOUND, "No such assistant.")
    if removal.connected_again:
        raise ProblemError(
            ASSISTANT_CONNECTED_AGAIN,
            "This access had ended, but the assistant was connected again and still has access.",
        )
    if removal.ended and person:
        removals = get_sign_in_removals(request)
        after_the_answer.add_task(end_grants_at_sign_in, removals, person, removal)
