"""
Save a MIP when its plan is downloaded (Saathi 1.5.0, BE-03a).

Called from CommonResponseHandler._handle_freeflow_function_call as soon as the
download_file tool arrives (the user clicked Download), before the PDF and DOCX
are translated and rendered. The MIP never depends on its files: it is saved
even when rendering fails (e.g. Gotenberg is down). save_mip_files then adds
the files that were rendered; a file that failed stays None in MipDetails.files
until a later download of the plan renders it (redownload_mip finds the MIP).

A MIP is created only when the plan is complete (goal, objective, duration,
action steps and the success indicators field, which may be an empty list because
the user can remove every indicator; an absent field means an in-progress
download, which is not saved), the chat belongs to the
profile (services/session_ownership.py), and the chat is below
its MIP limit (CompanyBot.other_params.mip.max_per_chat; when the bot sets none,
settings.MIP_DEFAULT_MAX_PER_CHAT from env MIP_DEFAULT_MAX_PER_CHAT, 1 when unset). The plan
is stored in English, from the LLM's original tool arguments, the same
internal language as CompanyChat.message; MipDetails.language records the
chat language, and the rendered files are in that language.
Mip.title is the tool's `title` ("[challenge], [school or organisation]") with
any leading plan label such as "Improvement Plan — " removed; the goal when empty.

next_check_in_rule / next_check_in_on stay empty here (BE-03b fills them).
Mip.company is the company of the chat's bot (`company_bot`), set once here; the
admin filters and moderator scoping read it.
Mip.user_id is the chat's user_id, else the owner profile's Elevate userid
(Profile.userid, from Elevate's verified response). A chat signed in through Elevate
can have no user_id of its own, e.g. when the local token decode gave none.
"""
import logging
from typing import NamedTuple

from django.conf import settings
from django.db import transaction

from chatbot.constants.constants import (
    DAYS_PER_MONTH, DAYS_PER_WEEK, DEFAULT_LANGUAGE_CODE, DURATION_UNIT_MONTH_PREFIX, DURATION_UNIT_WEEK_PREFIX,
    LOGGER_NAME, MIP_ARG_ACTION_PLAN, MIP_ARG_DURATION, MIP_ARG_GOAL, MIP_ARG_OBJECTIVE, MIP_ARG_SUCCESS_INDICATORS,
    MIP_ARG_TITLE, MIP_BARE_NUMBER_RE, MIP_DURATION_DAYS_MAX, MIP_DURATION_DAYS_MIN, MIP_DURATION_JOIN_RE,
    MIP_DURATION_PLUS_JOIN_RE, MIP_DURATION_RE, MIP_FIELDS, MIP_FILE_DOCX, MIP_FILE_PDF, MIP_HISTORY_REASON_CREATED,
    MIP_MAX_PER_CHAT_KEY, MIP_NUMBER_RE, MIP_OTHER_PARAMS_KEY, MIP_RULE_ASK_START_DATE, MIP_RULE_PLACEHOLDER_END_DATE,
    MIP_RULE_PLACEHOLDER_START_DATE, MIP_RULE_PLACEHOLDER_TITLE, MIP_STEP_ACTION, MIP_STEP_STATUS,
    MIP_STEP_STATUS_PENDING, MIP_STEP_WEEK, MIP_TITLE_LABEL_RE,
)
from chatbot.models import ChatSession, Mip, MipCheckInRule, MipDetails, Profile
from chatbot.models.enums import MipStatus
from chatbot.services.session_ownership import is_session_owner

logger = logging.getLogger(LOGGER_NAME)

# Read from the schema, so they follow the model if a max_length changes.
_TITLE_MAX = Mip._meta.get_field('title').max_length
_LANGUAGE_MAX = MipDetails._meta.get_field('language').max_length


class MipFollowup(NamedTuple):
    """What the download handler sends after it saved a MIP, or found the chat's MIP downloaded again."""
    mip: Mip
    question: tuple | None   # (message, chips) of the start-date question; None without an ASK_START_DATE rule
    extra: dict              # extra_content that sets the chat's MIP tag in the sidebar
    created: bool = True     # False: the chat's existing MIP, downloaded again (redownload_mip)


def is_mip_download(arguments):
    """True when the download_file call carries any MIP-only field (knowledge downloads carry none)."""
    if not isinstance(arguments, dict):
        return False
    return any(arguments.get(field) not in (None, '', [], {}) for field in MIP_FIELDS)


def _valid_days(days):
    return days if days is not None and MIP_DURATION_DAYS_MIN <= days <= MIP_DURATION_DAYS_MAX else None


def _unit_days(unit):
    """Days in one duration unit ("week" -> 7, "month" -> 30, "day" -> 1)."""
    unit = unit.lower()
    if unit.startswith(DURATION_UNIT_WEEK_PREFIX):
        return DAYS_PER_WEEK
    if unit.startswith(DURATION_UNIT_MONTH_PREFIX):
        return DAYS_PER_MONTH
    return 1


def _duration_text_days(text):
    """
    Days in a duration's text, adding up the parts of a compound duration:
    "5 weeks and 5 days" -> 40, "1 month, 2 weeks" -> 44.
    An explicit "plus" or "+" between two parts states a sum, so the next part is always added,
    whatever its unit or size: "1 week plus 10 days" -> 17, "10 days + 1 week" -> 17.
    After any other joiner (space, comma, and, &) a next part is added only when its unit is smaller
    and it is a remainder (fewer units than fit in one of the previous unit: under 7 days after
    weeks, under 4 weeks after months). Anything else between the parts stops the count. So a
    restatement such as "35 days (5 weeks)", "5 weeks (35 days)" or "5 weeks, 35 days total" is not
    counted twice (-> 35).
    Returns None when the text has no number with a unit.
    """
    total = prev_size = prev_end = None
    for match in MIP_DURATION_RE.finditer(text):
        count, size = int(match.group(1)), _unit_days(match.group(2))
        if total is not None:
            explicit_sum = MIP_DURATION_PLUS_JOIN_RE.fullmatch(text, prev_end, match.start())
            remainder = (size < prev_size and count < prev_size // size
                         and MIP_DURATION_JOIN_RE.fullmatch(text, prev_end, match.start()))
            if not (explicit_sum or remainder):
                break
        total = (total or 0) + count * size
        prev_size, prev_end = size, match.end()
    return total


def parse_duration_days(duration, action_plan=None):
    """
    Plan length in days: "30 days" -> 30, "4 weeks" -> 28, "1 month" -> 30, "30" -> 30,
    "5 weeks and 5 days" -> 40, "1 week plus 10 days" -> 17 (the same length the downloaded files show).
    Falls back to the last action step's week label x 7 ("Week 3–4" -> 28).
    Returns None when neither can be read (the plan then counts as incomplete).
    """
    if isinstance(duration, (int, float)) and not isinstance(duration, bool):
        return _valid_days(int(duration))
    if isinstance(duration, str):
        days = _duration_text_days(duration)
        if days is not None:
            return _valid_days(days)
        bare = MIP_BARE_NUMBER_RE.match(duration)
        if bare:
            return _valid_days(int(bare.group(1)))

    if isinstance(action_plan, list) and action_plan:
        last = action_plan[-1]
        week = last.get(MIP_STEP_WEEK) if isinstance(last, dict) else None
        numbers = [int(n) for n in MIP_NUMBER_RE.findall(str(week or ''))]
        if numbers:
            return _valid_days(max(numbers) * DAYS_PER_WEEK)
    return None


def _text(value):
    """Non-empty stripped string, joining a list of strings; otherwise None."""
    if isinstance(value, str):
        return value.strip() or None
    if isinstance(value, list):
        parts = [str(v).strip() for v in value if isinstance(v, (str, int, float)) and str(v).strip()]
        return '\n'.join(parts) or None
    return None


def _clean_title(title):
    """
    The MIP title without a leading plan label: "Improvement Plan — Basic Mathematics Concepts, LFGHS"
    -> "Basic Mathematics Concepts, LFGHS". None when nothing is left (the caller then uses the goal).
    """
    if not title:
        return None
    cleaned = MIP_TITLE_LABEL_RE.sub('', title, count=1).strip()
    if cleaned != title:
        logger.info('[mip] removed the plan label from title %r', title)
    return cleaned or None


def build_mip_content(arguments):
    """
    Validated MIP content from the original (English) download_file arguments.
    Returns (content, None) or (None, reason).
    """
    if not isinstance(arguments, dict):
        return None, 'arguments are not an object'

    goal = _text(arguments.get(MIP_ARG_GOAL))
    objective = _text(arguments.get(MIP_ARG_OBJECTIVE))
    if not goal:
        return None, 'goal is missing'
    if not objective:
        return None, 'objective is missing'

    raw_steps = arguments.get(MIP_ARG_ACTION_PLAN)
    if not isinstance(raw_steps, list) or not raw_steps:
        return None, 'action_plan is missing'
    steps = []
    for i, step in enumerate(raw_steps, start=1):
        if isinstance(step, dict):
            action = _text(step.get(MIP_STEP_ACTION))
            week = _text(step.get(MIP_STEP_WEEK)) or ''
        else:
            action, week = _text(step), ''
        if not action:
            return None, f'action step {i} has no action'
        steps.append({MIP_STEP_ACTION: action, MIP_STEP_WEEK: week, MIP_STEP_STATUS: MIP_STEP_STATUS_PENDING})

    # Absent means an in-progress download (the tool passes only the sections done so far).
    # Present but empty is a compiled plan: the Saathi prompt lets the user remove every indicator.
    raw_indicators = arguments.get(MIP_ARG_SUCCESS_INDICATORS)
    if raw_indicators is None:
        return None, 'success_indicators is missing'
    if isinstance(raw_indicators, str):
        raw_indicators = [raw_indicators]
    if not isinstance(raw_indicators, list):
        return None, 'success_indicators is not a list'
    indicators = [s.strip() for s in raw_indicators if isinstance(s, str) and s.strip()]

    duration_days = parse_duration_days(arguments.get(MIP_ARG_DURATION), raw_steps)
    if duration_days is None:
        return None, (f'duration {arguments.get(MIP_ARG_DURATION)!r} could not be read and no week label to '
                      f'fall back on')

    title = _clean_title(_text(arguments.get(MIP_ARG_TITLE))) or goal
    return {
        'title': title[:_TITLE_MAX],
        'goal': goal,
        'objective': objective,
        'duration_days': duration_days,
        'action_steps': steps,
        'success_indicators': indicators,
    }, None


def get_max_per_chat(company_bot):
    """
    MIPs allowed in one chat: CompanyBot.other_params.mip.max_per_chat when it is a positive whole number
    (a numeric string such as "2" is converted), otherwise settings.MIP_DEFAULT_MAX_PER_CHAT
    (env MIP_DEFAULT_MAX_PER_CHAT, 1 when unset).
    """
    params = getattr(company_bot, 'other_params', None)
    mip_config = params.get(MIP_OTHER_PARAMS_KEY) if isinstance(params, dict) else None
    value = mip_config.get(MIP_MAX_PER_CHAT_KEY) if isinstance(mip_config, dict) else None
    if isinstance(value, str) and value.strip().isdigit():
        value = int(value)
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        return settings.MIP_DEFAULT_MAX_PER_CHAT
    return value


def _mip_files(files=None):
    """
    MipDetails.files: the saved dict (other keys kept) with both "pdf" and "docx" keys, as the DB constraint
    requires. A file not rendered yet is None.
    """
    result = dict(files) if isinstance(files, dict) else {}
    for key in (MIP_FILE_PDF, MIP_FILE_DOCX):
        result[key] = result.get(key) or None
    return result


def create_mip_from_download(*, chat_session, profile_id, company_bot, content, language, files=None):
    """
    Create the Mip and its MipDetails in one transaction. Returns the Mip, or
    None when the chat is already at its MIP limit or required data is missing.

    Called before the plan's files are rendered, so `files` is usually None: MipDetails.files then
    starts as {"pdf": None, "docx": None} and save_mip_files adds the rendered links.
    """
    if not chat_session:
        logger.warning('[mip] no chat; MIP not saved')
        return None
    if not profile_id:
        logger.warning('[mip] no profile for chat %s; MIP not saved', chat_session.session)
        return None

    max_per_chat = get_max_per_chat(company_bot)
    with transaction.atomic():
        # Lock the chat row so two downloads at once can't both pass the limit check. The owner
        # is checked on this locked row, not on the copy loaded earlier in the turn, so a chat
        # that changed hands meanwhile gets no MIP and keeps its quota.
        locked = ChatSession.objects.select_for_update().only('id', 'profile', 'user_id').get(pk=chat_session.pk)
        profile = Profile.objects.only('id', 'userid').filter(pk=profile_id).first()
        if not is_session_owner(locked, profile):
            logger.warning('[mip] profile %s does not own chat %s (owner profile %s); MIP not saved',
                           profile_id, chat_session.session, locked.profile_id)
            return None
        # The chat's own user_id first (unchanged for chats that have one), else the owner's
        # verified Elevate userid. Safe: the owner was just checked on this locked row.
        user_id = locked.user_id or profile.userid
        if not user_id:
            logger.warning('[mip] chat %s and its profile %s have no user_id; MIP not saved',
                           chat_session.session, profile_id)
            return None
        existing = Mip.objects.filter(chat_session_id=chat_session.pk).count()
        if existing >= max_per_chat:
            logger.info('[mip] chat %s already has %s MIP(s) (max_per_chat=%s); not creating another',
                        chat_session.session, existing, max_per_chat)
            return None

        mip = Mip(
            profile_id=profile_id,
            user_id=user_id,
            chat_session=chat_session,
            company_id=getattr(company_bot, 'company_id', None),
            title=content['title'],
            status=MipStatus.GENERATED,
        )
        mip._change_reason = MIP_HISTORY_REASON_CREATED
        mip.save()

        details = MipDetails(
            mip=mip,
            goal=content['goal'],
            objective=content['objective'],
            duration_days=content['duration_days'],
            action_steps=content['action_steps'],
            success_indicators=content['success_indicators'],
            files=_mip_files(files),
            language=(language or DEFAULT_LANGUAGE_CODE)[:_LANGUAGE_MAX],
        )
        details._change_reason = MIP_HISTORY_REASON_CREATED
        details.save()

    logger.info('[mip] created MIP %s for chat %s (%s days, %s steps, language=%s)',
                mip.pk, chat_session.session, content['duration_days'], len(content['action_steps']), language)
    return mip


def redownload_mip(*, chat_session, profile_id, company_bot):
    """
    The MIP that a complete download in a chat already at its MIP limit downloads again: the chat's newest
    MIP, so the download's files can be saved on it (save_mip_files). None when the profile doesn't own the
    chat or the chat is below its limit (then the download didn't create a MIP for another reason).
    """
    if not chat_session or not profile_id:
        return None
    owner_view = ChatSession.objects.only('id', 'profile', 'user_id').filter(pk=chat_session.pk).first()
    profile = Profile.objects.only('id', 'userid').filter(pk=profile_id).first()
    if not is_session_owner(owner_view, profile):
        return None
    mips = Mip.objects.filter(chat_session_id=chat_session.pk)
    if mips.count() < get_max_per_chat(company_bot):
        return None
    return mips.order_by('-created_at', '-pk').first()


def save_mip_files(*, mip_id, pdf_url, docx_url, reason):
    """
    Save a download's rendered files on MIP `mip_id` and return its files dict. A rendered file replaces
    the saved link; a file that failed this time (None) keeps the saved link, so a failed render never
    removes a working one. Saved, with history reason `reason`, only when a link changed.
    """
    with transaction.atomic():
        details = MipDetails.objects.select_for_update().get(mip_id=mip_id)
        files = _mip_files(details.files)
        for key, url in ((MIP_FILE_PDF, pdf_url), (MIP_FILE_DOCX, docx_url)):
            if url:
                files[key] = url
        if files != details.files:
            details.files = files
            details._change_reason = reason
            details.save()
    missing = [key for key in (MIP_FILE_PDF, MIP_FILE_DOCX) if not files[key]]
    logger.info('[mip] files of MIP %s: %s', mip_id,
                f'{", ".join(missing)} not generated yet' if missing else 'pdf and docx saved')
    return files


class _BlankDefault(dict):
    def __missing__(self, key):
        return ''


def render_rule_message(template, title):
    """Fill a check-in rule's English template; unknown placeholders become '' and a broken template is sent as is."""
    try:
        return (template or '').format_map(_BlankDefault({
            MIP_RULE_PLACEHOLDER_TITLE: title or '',
            MIP_RULE_PLACEHOLDER_START_DATE: '',
            MIP_RULE_PLACEHOLDER_END_DATE: '',
        }))
    except (ValueError, IndexError, AttributeError, KeyError):
        return template or ''


def rule_chips(rule):
    """A check-in rule's quick-reply chips, without blanks and non-strings; [] when it has none."""
    return [c for c in (rule.quick_reply_chips or []) if isinstance(c, str) and c.strip()]


def get_start_date_question(flow, title):
    """
    (message, chips) from the flow's active ASK_START_DATE rule, or None when there is no such rule.
    This is the first ask, sent right after the download, so it is the rule's fixed template; later
    asks of the same rule are written by check_in_messages.compose_check_in.
    """
    if flow is None:
        return None
    rule = MipCheckInRule.objects.filter(flow=flow, code=MIP_RULE_ASK_START_DATE, is_active=True).first()
    if rule is None:
        return None
    message = render_rule_message(rule.message_template, title).strip()
    if not message:
        return None
    return message, rule_chips(rule)
