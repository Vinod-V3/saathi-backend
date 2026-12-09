"""
Write the text of a MIP check-in message (Saathi 1.5.0).

A check-in rule (MipCheckInRule) says what Saathi asks and when. Its English
message_template is the reference wording, and also the fallback. The text actually
sent is written by the check-in writer bot (CompanyBot.other_params.mip.check_in_bot_route
of the chat's bot, /saathi-mip-check-in; prompt in
chatbot/scripts/bot_setup/mip_check_in_bot.py). The writer sees:
- the MIP's state and progress;
- the check-ins already sent for this MIP;
- the latest chat messages.

So a repeated question (the daily start-date reminder, the follow-ups) is phrased
differently each time and fits the conversation.

compose_check_in never raises. With no writer bot, a gateway error, no tool call, or
a message that is empty, too long or has a leftover placeholder, it returns the rule's
template. The chips always come from the rule, never from the LLM.

Callers:
- The first ASK_START_DATE question, sent right after the download, is the rule's
  fixed template (creation.get_start_date_question). It is saved with
  check_in_extra_content, like every check-in, so later asks can see it.
- The check-in engine (BE-05, not built yet) calls compose_check_in for every
  question it sends when a chat opens. It translates the text, saves it with
  check_in_extra_content, then sends it, the same way as the start-date question in
  common_handler._send_mip_start_date_question (saved first, so a failed send loses nothing).

The writer gets one user message: TODAY, CHECK-IN, MIP, PREVIOUS CHECK-INS, RECENT
CONVERSATION. Its prompt names these sections. A conversation that ends with a user
turn also suits models that reject an assistant prefill (Haiku 5.5).
"""
import json
import logging
from datetime import date
from typing import NamedTuple

from django.core.exceptions import ObjectDoesNotExist
from django.utils import timezone
import json_repair

from chatbot.constants.constants import (
    EXTRA_CONTENT_KEY, LLM_ROLE_ASSISTANT, LLM_ROLE_SYSTEM, LLM_ROLE_USER, LOGGER_NAME, MIP_CHECK_IN_BOT_ROUTE_KEY,
    MIP_CHECK_IN_CALL_KIND, MIP_CHECK_IN_CONVERSATION_LIMIT, MIP_CHECK_IN_KEY, MIP_CHECK_IN_MAX_CHARS,
    MIP_CHECK_IN_MESSAGE_CHARS, MIP_CHECK_IN_PREVIOUS_LIMIT, MIP_CHECK_IN_SOURCE_TEMPLATE,
    MIP_CHECK_IN_SOURCE_WRITER, MIP_CHECK_IN_STEP_CHARS, MIP_CHECK_IN_STEPS_LIMIT, MIP_CHECK_IN_TOOL,
    MIP_CHECK_IN_TOOL_MESSAGE, MIP_IDS_KEY, MIP_OTHER_PARAMS_KEY, MIP_STEP_ACTION, MIP_STEP_STATUS,
    MIP_STEP_STATUS_COMPLETED, MIP_STEP_WEEK, QUICK_REPLY_CHIPS_KEY,
)
from chatbot.llm_models.llm_gateway import (
    build_call_metadata, build_gateway_params, call_llm_gateway, get_effective_provider_model,
)
from chatbot.models import CompanyBot, CompanyChat, MipStory
from chatbot.models.enums import MipStatus, MipStoryStatus
from chatbot.services.mip.creation import render_rule_message, rule_chips
from chatbot.utils.chat_utils import format_message_as_per_openai_format
from chatbot.utils.usage_utils import track_session_usage

logger = logging.getLogger(LOGGER_NAME)

# How the MIP's status is described to the writer.
_STATUS_TEXT = {
    MipStatus.GENERATED: 'plan made, no start date yet',
    MipStatus.STARTED: 'in progress',
    MipStatus.PAUSED: 'paused by the school leader',
    MipStatus.COMPLETED: 'completed',
    MipStatus.CLOSED: 'closed without completing',
}
_SPEAKERS = {LLM_ROLE_USER: 'User', LLM_ROLE_ASSISTANT: 'Saathi'}


class CheckInMessage(NamedTuple):
    """A check-in ready to translate and send."""
    text: str          # English
    chips: list        # the rule's quick-reply chips ([] when it has none)
    source: str        # MIP_CHECK_IN_SOURCE_WRITER or MIP_CHECK_IN_SOURCE_TEMPLATE


class PreviousCheckIn(NamedTuple):
    """A check-in already sent for the MIP."""
    on: date
    code: str
    text: str


def check_in_extra_content(mip, rule_code, chips):
    """extra_content of a saved check-in message: its chips, the MIP it is about, and the rule it asked."""
    return {QUICK_REPLY_CHIPS_KEY: list(chips), MIP_IDS_KEY: [mip.pk], MIP_CHECK_IN_KEY: rule_code}


def compose_check_in(mip, rule, *, today=None, previous=None):
    """
    The check-in text for `rule` about `mip`, written for today. Never raises.

    previous: the check-ins already sent, newest first (list of PreviousCheckIn); read from the
    chat when None. Passing it lets a probe try several asks in a row without saving them.
    """
    chips = rule_chips(rule)
    template = render_rule_message(rule.message_template, mip.title).strip()
    try:
        text, reason = _write(mip, rule, today or timezone.localdate(), template, chips, previous)
    except Exception:
        logger.exception('[mip] writing check-in %s for MIP %s failed', rule.code, mip.pk)
        text, reason = None, 'error'
    if text:
        return CheckInMessage(text, chips, MIP_CHECK_IN_SOURCE_WRITER)
    logger.info('[mip] check-in %s for MIP %s: rule template used (%s)', rule.code, mip.pk, reason)
    return CheckInMessage(template, chips, MIP_CHECK_IN_SOURCE_TEMPLATE)


def previous_check_ins(mip, limit=MIP_CHECK_IN_PREVIOUS_LIMIT):
    """The latest check-ins saved in the MIP's chat for this MIP, newest first."""
    rows = (_check_in_rows(mip)
            .order_by('-created_at', '-id')
            .values('created_at', 'message', 'other_params')[:limit])
    return [
        PreviousCheckIn(timezone.localtime(row['created_at']).date(),
                        row['other_params'][EXTRA_CONTENT_KEY][MIP_CHECK_IN_KEY], row['message'] or '')
        for row in rows
    ]


def recent_conversation(mip, limit=MIP_CHECK_IN_CONVERSATION_LIMIT):
    """The latest messages of the MIP's chat since the MIP was created, oldest first, as (speaker, English text)."""
    rows = list(
        CompanyChat.objects
        .filter(session=mip.chat_session.session, created_at__gte=mip.created_at)
        .order_by('-created_at', '-id')
        .values('receiver', 'message', 'translated_message')[:limit]
    )
    rows.reverse()
    lines = []
    for message in format_message_as_per_openai_format(rows):
        text = _cut(' '.join(str(message.get('content') or '').split()), MIP_CHECK_IN_MESSAGE_CHARS)
        if text:
            lines.append((_SPEAKERS.get(message.get('role'), 'Saathi'), text))
    return lines


def build_writer_input(mip, rule, *, today, reference, chips, previous, asked_before, conversation,
                       made_report_before):
    """The writer bot's user message (sections named in its prompt)."""
    details = _details(mip)
    lines = [f'TODAY: {_day(today)} ({today.strftime("%A")})', '', 'CHECK-IN',
             f'- code: {rule.code}',
             f'- purpose: {rule.name}',
             f'- reference wording: {reference}',
             '- chips: ' + (', '.join(f'"{chip}"' for chip in chips) if chips else 'none'),
             f'- already asked for this MIP: {_times(asked_before)}',
             '', 'MIP',
             f'- title: {mip.title}',
             f'- status: {_STATUS_TEXT.get(mip.status, mip.status)}']
    created = timezone.localtime(mip.created_at).date()
    lines.append(f'- plan made on: {_day(created)} ({_relative(created, today)})')
    if details is not None:
        lines.append(f'- duration: {details.duration_days} days')
    if mip.start_date:
        lines.append(f'- start date: {_day(mip.start_date)} ({_relative(mip.start_date, today)})')
        plan_day = (today - mip.start_date).days + 1
        if details is not None and 1 <= plan_day <= details.duration_days:
            lines.append(f'- today is day {plan_day} of {details.duration_days} of the plan')
    else:
        lines.append('- start date: not given yet')
    if mip.planned_end_date:
        lines.append(f'- planned end date: {_day(mip.planned_end_date)} ({_relative(mip.planned_end_date, today)})')
    reported = getattr(mip, 'completion_reported_on', None)   # added with the completion tools (BE-07)
    if reported:
        lines.append(f'- said it was complete on: {_day(reported)} ({_relative(reported, today)})')
    if mip.end_date:
        lines.append(f'- completed on: {_day(mip.end_date)}')
    lines += _step_lines(details)
    lines.append(f'- has made a celebratory report for another MIP before: {"yes" if made_report_before else "no"}')

    lines += ['', 'PREVIOUS CHECK-INS (newest first)']
    lines += [f'- {_day(p.on)}: "{p.text}"' for p in previous] or ['(none)']
    lines += ['', 'RECENT CONVERSATION (oldest first)']
    lines += [f'{speaker}: {text}' for speaker, text in conversation] or ['(none)']
    return '\n'.join(lines)


# ── internals ────────────────────────────────────────────────────────────────

def _write(mip, rule, today, template, chips, previous):
    """(text, None) from the writer bot, or (None, reason) when the template must be used."""
    bot = _writer_bot(mip)
    if bot is None:
        return None, 'no check-in writer bot'
    if previous is None:
        previous = previous_check_ins(mip)
        asked_before = _check_in_rows(mip).filter(
            **{f'other_params__{EXTRA_CONTENT_KEY}__{MIP_CHECK_IN_KEY}': rule.code}).count()
    else:
        previous = list(previous)
        asked_before = sum(1 for p in previous if p.code == rule.code)
    user_input = build_writer_input(
        mip, rule, today=today, reference=template, chips=chips, previous=previous, asked_before=asked_before,
        conversation=recent_conversation(mip), made_report_before=_made_report_before(mip),
    )
    tools, tool_choice = _tools(bot)
    provider, model = get_effective_provider_model(bot)
    details = _details(mip)
    session_id = mip.chat_session.session
    response = call_llm_gateway(
        messages=[{'role': LLM_ROLE_SYSTEM, 'content': bot.context or ''},
                  {'role': LLM_ROLE_USER, 'content': user_input}],
        provider=provider,
        model=model,
        params=build_gateway_params(bot),
        tools=tools,
        tool_choice=tool_choice,
        metadata=build_call_metadata(session_id, bot, MIP_CHECK_IN_CALL_KIND,
                                     language=getattr(details, 'language', None)),
    )
    if not response:
        return None, 'no response from the LLM gateway'
    track_session_usage(session_id, response, MIP_CHECK_IN_CALL_KIND)

    text = _written_message(response)
    problem = _message_problem(text)
    if problem:
        return None, problem
    if _normalised(text) in {_normalised(p.text) for p in previous}:
        logger.warning('[mip] check-in %s for MIP %s repeats an earlier check-in word for word', rule.code, mip.pk)
    return text, None


def _writer_bot(mip):
    """The check-in writer bot named by the chat bot's other_params.mip, in the same company; None if unset."""
    chat_bot = mip.chat_session.company_bot
    if chat_bot is None:
        return None
    mip_params = (chat_bot.other_params or {}).get(MIP_OTHER_PARAMS_KEY)
    route = mip_params.get(MIP_CHECK_IN_BOT_ROUTE_KEY) if isinstance(mip_params, dict) else None
    if not route:
        return None
    bot = CompanyBot.objects.filter(company_id=chat_bot.company_id, route=route).order_by('id').first()
    if bot is None:
        logger.warning('[mip] check-in writer bot %r not found for company %s', route, chat_bot.company_id)
    return bot


def _tools(bot):
    """(tools, tool_choice) from the bot's tool_context, as the title task reads it."""
    tools = bot.tool_context
    if tools and isinstance(tools, str):
        tools = json_repair.repair_json(tools, return_objects=True)
    if isinstance(tools, dict):
        return tools.get('tools') or tools.get('tool') or None, tools.get('tool_choice', 'auto')
    if isinstance(tools, list) and tools:
        return tools, 'auto'
    return None, None


def _written_message(response):
    """The message argument of the write_check_in tool call, stripped; None without that call."""
    choices = response.get('choices') or [{}]
    tool_calls = ((choices[0] or {}).get('message') or {}).get('tool_calls') or []
    call = next((tc for tc in tool_calls if (tc.get('function') or {}).get('name') == MIP_CHECK_IN_TOOL), None)
    if call is None:
        return None
    raw = call['function'].get('arguments') or '{}'
    arguments = json.loads(raw) if isinstance(raw, str) else raw
    message = arguments.get(MIP_CHECK_IN_TOOL_MESSAGE) if isinstance(arguments, dict) else None
    return ' '.join(message.split()) if isinstance(message, str) else None


def _message_problem(text):
    """Why a written message can't be sent, or None."""
    if not text:
        return 'no write_check_in message'
    if len(text) > MIP_CHECK_IN_MAX_CHARS:
        return f'message too long ({len(text)} characters)'
    if '{' in text or '}' in text:
        return 'message has a placeholder left'
    return None


def _check_in_rows(mip):
    """Saved check-in messages about this MIP in its chat."""
    return CompanyChat.objects.filter(**{
        'session': mip.chat_session.session,
        f'other_params__{EXTRA_CONTENT_KEY}__has_key': MIP_CHECK_IN_KEY,
        f'other_params__{EXTRA_CONTENT_KEY}__{MIP_IDS_KEY}__contains': [mip.pk],
    })


def _made_report_before(mip):
    """Whether the user has a generated celebratory report for another MIP."""
    return (MipStory.objects
            .filter(mip__user_id=mip.user_id, status=MipStoryStatus.GENERATED)
            .exclude(mip=mip)
            .exists())


def _details(mip):
    try:
        return mip.details
    except ObjectDoesNotExist:
        return None


def _step_lines(details):
    steps = details.action_steps if details is not None else None
    if not isinstance(steps, list) or not steps:
        return []
    steps = [s for s in steps if isinstance(s, dict)]
    done = sum(1 for s in steps if s.get(MIP_STEP_STATUS) == MIP_STEP_STATUS_COMPLETED)
    lines = [f'- action steps: {done} of {len(steps)} done']
    for number, step in enumerate(steps[:MIP_CHECK_IN_STEPS_LIMIT], 1):
        mark = 'done' if step.get(MIP_STEP_STATUS) == MIP_STEP_STATUS_COMPLETED else 'not done yet'
        action = _cut(' '.join(str(step.get(MIP_STEP_ACTION) or '').split()), MIP_CHECK_IN_STEP_CHARS)
        week = step.get(MIP_STEP_WEEK)
        lines.append(f'  {number}. [{mark}] {action}' + (f' ({week})' if week else ''))
    return lines


def _day(value):
    return f'{value.day} {value.strftime("%B %Y")}'


def _relative(value, today):
    days = (today - value).days
    if days == 0:
        return 'today'
    if days == 1:
        return 'yesterday'
    if days == -1:
        return 'tomorrow'
    return f'{days} days ago' if days > 0 else f'in {-days} days'


def _times(count):
    if count == 0:
        return 'never'
    return '1 time' if count == 1 else f'{count} times'


def _cut(text, limit):
    return text if len(text) <= limit else text[:limit - 1].rstrip() + '…'


def _normalised(text):
    return ' '.join((text or '').casefold().split())
