"""
The chat's MIP tag in the sidebar (Saathi 1.5.0).

The frontend's chat list shows, on each chat that has a MIP, a tag for where that MIP
stands; there is no red dot. This module is the one place that says which tag a chat shows:

| MIP                              | Tag             |
|----------------------------------|-----------------|
| GENERATED (no start date yet)    | Generated       |
| STARTED or PAUSED                | In Progress     |
| COMPLETED                        | Completed       |
| its story (report) is GENERATED  | Story Generated |
| CLOSED, or the chat has no MIP   | no tag          |

A story that is in progress or declined leaves the tag at Completed.

- GET /api/chatsession/ (list and both detail routes) returns mip_tag per chat, worked out
  at that moment by annotate_mip_tag. Nothing is stored on the chat.
- Live replies that change the tag carry extra_content.mip_indicator {session, tag}
  (mip_indicator_extra), so the open page updates that chat without a refetch. Only MIP
  creation sends it; a status changed any other way (e.g. in the Django admin) shows the
  next time the chat list loads.

A chat holds one MIP (one MIP per session); if it ever holds more, its latest MIP counts.
"""
from django.db.models import OuterRef, Subquery

from chatbot.constants.constants import (
    MIP_INDICATOR_KEY, MIP_INDICATOR_SESSION_KEY, MIP_INDICATOR_TAG_KEY, MIP_LATEST_ID_ANNOTATION,
    MIP_LATEST_STATUS_ANNOTATION, MIP_LATEST_STORY_STATUS_ANNOTATION, MIP_TAG_COMPLETED, MIP_TAG_GENERATED,
    MIP_TAG_IN_PROGRESS, MIP_TAG_STORY_GENERATED,
)
from chatbot.models import Mip, MipStory
from chatbot.models.enums import MipStatus, MipStoryStatus

_LATEST_FIRST = ('-created_at', '-pk')

_TAG_BY_STATUS = {
    MipStatus.GENERATED: MIP_TAG_GENERATED,
    MipStatus.STARTED: MIP_TAG_IN_PROGRESS,
    MipStatus.PAUSED: MIP_TAG_IN_PROGRESS,
    MipStatus.COMPLETED: MIP_TAG_COMPLETED,
}


def mip_tag(mip_status, story_status=None):
    """The sidebar tag for a MIP in this state, or None (no tag). mip_status None means no MIP."""
    if mip_status is None or mip_status == MipStatus.CLOSED:
        return None
    if story_status == MipStoryStatus.GENERATED:
        return MIP_TAG_STORY_GENERATED
    return _TAG_BY_STATUS.get(mip_status)


def annotate_mip_tag(chat_sessions):
    """Annotate each ChatSession with its latest MIP's id, status and story status (None
    without a MIP or story), the inputs of mip_tag.

    Correlated subqueries inside the same SELECT, on the indexed chat_session_id FK and the
    story's unique mip_id, so a list costs no extra query per row.
    """
    latest_mip = Mip.objects.filter(chat_session=OuterRef('pk')).order_by(*_LATEST_FIRST)
    return chat_sessions.annotate(
        **{MIP_LATEST_ID_ANNOTATION: Subquery(latest_mip.values('pk')[:1])},
    ).annotate(**{
        MIP_LATEST_STATUS_ANNOTATION: Subquery(
            Mip.objects.filter(pk=OuterRef(MIP_LATEST_ID_ANNOTATION)).values('status')[:1]),
        MIP_LATEST_STORY_STATUS_ANNOTATION: Subquery(
            MipStory.objects.filter(mip_id=OuterRef(MIP_LATEST_ID_ANNOTATION)).values('status')[:1]),
    })


def annotated_mip_tag(chat_session):
    """The tag of a ChatSession annotated by annotate_mip_tag."""
    return mip_tag(getattr(chat_session, MIP_LATEST_STATUS_ANNOTATION),
                   getattr(chat_session, MIP_LATEST_STORY_STATUS_ANNOTATION))


def mip_tag_of(chat_session):
    """The tag of a ChatSession that wasn't annotated (one query)."""
    latest = (
        Mip.objects
        .filter(chat_session=chat_session)
        .order_by(*_LATEST_FIRST)
        .values('status', 'story__status')
        .first()
    )
    if latest is None:
        return None
    return mip_tag(latest['status'], latest['story__status'])


def mip_indicator_extra(session_id, tag):
    """The extra_content entry that updates the chat's MIP tag in the open page.

    tag is one of the MIP_TAG_* values (a plain string) or None for no tag.
    """
    return {
        MIP_INDICATOR_KEY: {
            MIP_INDICATOR_SESSION_KEY: session_id,
            MIP_INDICATOR_TAG_KEY: tag,
        },
    }
