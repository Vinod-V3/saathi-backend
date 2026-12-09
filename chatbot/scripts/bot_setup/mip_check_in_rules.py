"""
MIP check-in rules for the `saathi` flow (MipCheckInRule rows). This is the
single source of truth. chatbot/scripts/bot_setup/sync_saathi_bot.py writes
every field of every rule below on each run:
- rows are matched by flow + code;
- rows not listed here are reported, never deleted.

Each rule is one kind of question Saathi asks about a MIP. message_template
is English and may use only {title}, {start_date} and {end_date}. It is the
reference wording: the text actually sent is written by the check-in writer
bot (mip_check_in_bot.py, chatbot/services/mip/check_in_messages.py) from the
MIP's progress, the earlier check-ins and the chat, so a repeated question is
never sent word for word twice. The template is also the fallback when the
writer can't be used. Chips come from the rule; the text and chips are
translated to the user's language when sent. Date questions have no chips: the
user types the date.

Priority only matters when two rules are due for the same MIP on the same day
(lower first, at most one ask per MIP per day): start date 10, midpoint and end
20, weekly progress 25, completion date 30, report 40. Progress is 25 so a
weekly progress date that lands on the midpoint or end day is skipped for that
check-in, not moved.

Design: Plans/SAATHI_1.5.0_MIP_Tracking_README.md section 4.6; copy from
stories 2103, 2104 and 2118; cadence from the product check-in table (7 Dec).

Read today: ASK_START_DATE (chatbot/services/mip/creation.py, its first ask
right after a MIP is created, as the fixed template). The check-in engine
(BE-04/05/07, not built yet) sends the later asks and the other rules through
check_in_messages.compose_check_in. Engine rules beyond the schedule fields:
- WEEKLY_CHECK_IN (completion follow-up): TIMELINE_ENDED is the planned end
  date of a MIP that isn't completed, whatever the user answered at the end
  check-in; first ask 3 days later.
- ASK_END_DATE: first asked in the chat when the user says the MIP is done
  (by the bot); the re-asks start the day after the planned end date, or the
  day after the claim when that is later or there is no planned end date.

RETIRED_CODES are rules this file no longer manages: sync_saathi_bot.py sets
an existing row inactive (never deletes it) and never creates one.

1.5.0 UPDATE NOTES
------------------
1. New: the 8 default rules and STORY_BOT_ROUTE (Flow.story_bot).
2. Moved to chatbot/scripts/bot_setup/.
   - STORY_BOT_ROUTE was removed: the flow's story bot is now part of the
     flow spec (saathi_bot.py: FLOW['story_bot_route']).
   - FLOW_ROUTE must equal saathi_bot.FLOW['flow_route'] (the script checks
     this).
3. Cadence after the Plans/messages.md review (25 Nov 2026). No rule removed.
   The repeating questions no longer stop after fixed days or a number of
   asks: they repeat until the user answers or opts out.
   - REASK_START_DATE: daily (was days 1, 2, 9, 16, max 4). Stops when a
     start date is saved, tracking is declined, or the MIP is completed,
     paused or closed.
   - WEEKLY_CHECK_IN: weekly (was days 7, 14, max 2). Starts when the user
     says it is still in progress after the timeline ended; stops when it is
     completed or the user can't complete it (closed).
   - ASK_END_DATE: daily (was days 1, 2, 9, 16, max 4). Only when the user
     said done but skipped the completion-date question. Stops when a date is
     saved or the user won't give one. Dates that can't be read after 2
     tries in the chat complete the MIP without a date, and this is not asked.
   - REPORT_REMINDER: daily (was days 0, 1, 2, 9, 16, max 5). The first ask
     is the report offer sent right after completion. Stops on Share now,
     on decline, or when the report is generated.
   - REPORT_CONTINUE: daily (was days 1, 2, 9, 16, max 4). Once a Mitra
     session exists and the user left before the report was generated.
     Stops when the report is generated or the user doesn't want it.
   EVERY_N_DAYS here counts from the trigger day (first ask on day N) and
   ends on the rule's stop event, not at the plan end; only START_DATE_SET
   rules stop at the plan end. At most one ask per MIP per day.
4. Product check-in table (7 Dec) and contextual wording.
   - Templates are the reference wording and fallback; the check-in writer bot
     writes the sent text. Fallbacks say "your MIP on {title}".
   - ASK_START_DATE asks daily until a start date is given; REASK_START_DATE
     is retired (RETIRED_CODES).
   - New PROGRESS_CHECK_IN: weekly from the start date to the planned end.
   - WEEKLY_CHECK_IN is now the completion follow-up: every 3 days after the
     planned end until completed or closed.
   - REPORT_REMINDER and REPORT_CONTINUE: weekly (were daily).
   - No chips on date questions; midpoint and end copy and chips from
     Plans/messages.md.
"""

FLOW_ROUTE = 'saathi'

_PROGRESS_CHIPS = ["I'm still working on it", "I've completed it", 'I need help']
# Rules no longer in RULES; sync_saathi_bot.py deactivates their existing rows.
RETIRED_CODES = ['REASK_START_DATE']


def _rule(code, name, trigger, schedule_type, *, day_offsets=None, every_n_days=None,
          percent_of_timeline=None, max_asks=None, priority, message_template,
          quick_reply_chips=(), is_active=True):
    return {
        'code': code,
        'name': name,
        'trigger': trigger,
        'schedule_type': schedule_type,
        'day_offsets': day_offsets,
        'every_n_days': every_n_days,
        'percent_of_timeline': percent_of_timeline,
        'max_asks': max_asks,
        'priority': priority,
        'message_template': message_template,
        'quick_reply_chips': list(quick_reply_chips),
        'is_active': is_active,
    }


RULES = [
    _rule(
        'ASK_START_DATE', 'Start date question and daily reminder', 'MIP_CREATED', 'EVERY_N_DAYS',
        every_n_days=1, max_asks=None, priority=10,
        message_template='When would you like to start working on this MIP?',
    ),
    _rule(
        'PROGRESS_CHECK_IN', 'Progress check-in', 'START_DATE_SET', 'EVERY_N_DAYS',
        every_n_days=7, max_asks=None, priority=25,
        message_template='How is your MIP on {title} going? Are you still working on it?',
        quick_reply_chips=_PROGRESS_CHIPS,
    ),
    _rule(
        'MIDPOINT_CHECK_IN', 'Midpoint check-in', 'START_DATE_SET', 'PERCENT_OF_TIMELINE',
        percent_of_timeline=50, max_asks=1, priority=20,
        message_template="You're around the middle of your MIP on {title}. How is it going so far? "
                         'Is anything getting in the way?',
        quick_reply_chips=['Going well', "I'm facing challenges", "I've completed it"],
    ),
    _rule(
        'END_CHECK_IN', 'End date check-in', 'START_DATE_SET', 'PERCENT_OF_TIMELINE',
        percent_of_timeline=100, max_asks=1, priority=20,
        message_template='Your MIP on {title} has reached its planned end date. Have you completed it?',
        quick_reply_chips=["Yes, I've completed it", 'Not yet'],
    ),
    _rule(
        'WEEKLY_CHECK_IN', 'Completion follow-up', 'TIMELINE_ENDED', 'EVERY_N_DAYS',
        every_n_days=3, max_asks=None, priority=20,
        message_template='Your MIP on {title} has passed its planned end date. Have you completed it, '
                         'or are you still working on it?',
        quick_reply_chips=_PROGRESS_CHIPS,
    ),
    _rule(
        'ASK_END_DATE', 'Completion date', 'COMPLETION_CLAIMED', 'EVERY_N_DAYS',
        every_n_days=1, max_asks=None, priority=30,
        message_template='You mentioned you completed your MIP on {title}. On which date did you complete it? '
                         'An approximate date is fine.',
    ),
    _rule(
        'REPORT_REMINDER', 'Report follow-up', 'MIP_COMPLETED', 'EVERY_N_DAYS',
        every_n_days=7, max_asks=None, priority=40,
        message_template="You've completed your MIP on {title}! Would you like to create a "
                         'celebratory report of your MIP journey?',
        quick_reply_chips=['Share now', 'Later'],
    ),
    _rule(
        'REPORT_CONTINUE', 'Report follow-up (left midway)', 'STORY_LEFT', 'EVERY_N_DAYS',
        every_n_days=7, max_asks=None, priority=40,
        message_template='You started creating your celebratory report for your MIP on {title}. '
                         'Would you like to continue?',
        quick_reply_chips=['Continue', 'Later'],
    ),
]
