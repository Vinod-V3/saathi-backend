"""
Constants for the chatbot app.

New code defines its constants here and imports them from this module; it
does not hardcode them or define them again elsewhere. Values that already
have a home are used from there instead of being copied here: model choices
in chatbot/models/enums.py (MipStatus, ChatStatus, VoiceType, ...) and
provider slugs in chatbot/constants/provider_slugs.py. The scripts under
chatbot/scripts/ keep their own constants.

This module imports nothing from chatbot or Django, so any module (models
and shikshalokam_mohini/settings.py included) can import it without a
circular import.
"""
import re

# ── logging ──────────────────────────────────────────────────────────────────
LOGGER_NAME = 'django'

# ── chat session ownership ───────────────────────────────────────────────────
# A chat (ChatSession) may only be used by the profile that owns it; see
# chatbot/services/session_ownership.py. The WebSocket answers a foreign session ID
# with this system event (message text: chatbot/constants/messages.py) and closes the socket.
WS_EVENT_SESSION_FORBIDDEN = 'session_forbidden'
# A client may only open the main bot of an active flow (chatbot/services/chat_bot_access.py).
# The WebSocket answers any other bot_route with this system event and closes the socket.
WS_EVENT_BOT_NOT_AVAILABLE = 'bot_not_available'
# ChatSession fields that decide whose chat it is; set at creation, never changed by a REST update.
CHAT_SESSION_OWNER_FIELDS = ('session', 'profile', 'user_id', 'company_bot')

# ── chat messages ────────────────────────────────────────────────────────────
INITIATED_BY_AI = 'AI'               # save_in_company_db(initiated_by=...) for a bot message
FINISH_REASON_STOP = 'stop'          # finish_reason of a complete bot message
DEFAULT_LANGUAGE_CODE = 'en'         # chat language when none is known

# ── LLM chat message roles ───────────────────────────────────────────────────
LLM_ROLE_ASSISTANT = 'assistant'     # role of a bot turn in the messages sent to the LLM gateway
LLM_ROLE_USER = 'user'               # role of a user turn
LLM_ROLE_SYSTEM = 'system'           # role of the system prompt

# Keys of a bot message's extra_content (read by saathi-frontend).
EXTRA_CONTENT_KEY = 'extra_content'  # CompanyChat.other_params key that holds the extra_content
QUICK_REPLY_CHIPS_KEY = 'quick_reply_chips'
MIP_IDS_KEY = 'mip_ids'
MIP_INDICATOR_KEY = 'mip_indicator'  # the chat's MIP tag in the sidebar: {session, tag}
MIP_INDICATOR_SESSION_KEY = 'session'
MIP_INDICATOR_TAG_KEY = 'tag'  # one of the MIP_TAG_* values below, or None (no tag)

# The chat's MIP tag in the sidebar (GET /api/chatsession/ mip_tag, and mip_indicator.tag).
# Which MIP state shows which tag: services/mip/indicator.py mip_tag().
MIP_TAG_GENERATED = 'GENERATED'
MIP_TAG_IN_PROGRESS = 'IN_PROGRESS'
MIP_TAG_COMPLETED = 'COMPLETED'
MIP_TAG_STORY_GENERATED = 'STORY_GENERATED'
# Queryset annotations behind mip_tag: the chat's latest MIP, its status and its story's status.
MIP_LATEST_ID_ANNOTATION = 'latest_mip_id'
MIP_LATEST_STATUS_ANNOTATION = 'latest_mip_status'
MIP_LATEST_STORY_STATUS_ANNOTATION = 'latest_mip_story_status'

# ── respond_to_user follow-up (base_response_handler) ───────────────────────
# CompanyBot.other_params flag: every reply of this bot must end with respond_to_user (chips). A reply that
# ends in text only then gets one follow-up call that asks for the chips. Set for /saathi-bot by
# chatbot/scripts/bot_setup/saathi_bot.py OTHER_PARAMS.
REQUIRE_RESPOND_TO_USER_PARAM = 'require_respond_to_user'
RESPOND_TO_USER_TOOL_NAME = 'respond_to_user'
# The follow-up call's last message (sent to the model, never shown to the user).
CHIPS_FOLLOW_UP_INSTRUCTION = (
    'Your reply above has been sent to the user. Now call respond_to_user with the chips for that reply. '
    'Do not write any more text and do not call any other tool.'
)

# ── Web search tool (base_response_handler) ─────────────────────────────────
# The gateway runs web search as a server tool; the backend never executes it. These are the names the model
# sees for it: Anthropic's own tool, and OpenRouter's openrouter:web_search with a non-native engine (e.g. exa).
# With OpenRouter's native or auto engine the name the model sees is not known, so notes stay generic.
WEB_SEARCH_TOOL_NAME = 'web_search'
OPENROUTER_WEB_SEARCH_TOOL_NAME = 'openrouter_web_search'
WEB_SEARCH_ENGINES_UNKNOWN_NAME = ('native', 'auto')
# search_knowledge_base calls of one model response that are run (more are dropped).
MAX_PARALLEL_KB_CALLS = 3

# ── Source disclosure lines (base_response_handler) ─────────────────────────
# CompanyBot.other_params key, set for /saathi-bot by chatbot/scripts/bot_setup/saathi_bot.py OTHER_PARAMS:
# {"internet_line": str, "general_line": str, "new_plan_line": str, "once_per_chat": bool,
#  "search_before_general_line": bool}
SOURCE_DISCLOSURE_PARAM = 'source_disclosure'
SOURCE_DISCLOSURE_INTERNET_LINE = 'internet_line'
SOURCE_DISCLOSURE_GENERAL_LINE = 'general_line'
SOURCE_DISCLOSURE_NEW_PLAN_LINE = 'new_plan_line'                # a new plan starts here: earlier lines don't count
SOURCE_DISCLOSURE_ONCE_PER_CHAT = 'once_per_chat'                # drop a line already shown earlier in the plan
SOURCE_DISCLOSURE_SEARCH_FIRST = 'search_before_general_line'    # general line with no search → one retry
# The retry's message to the model after a draft that used the general line without searching (never shown to
# the user).
WEB_SEARCH_RETRY_INSTRUCTION = (
    'This reply was not sent to the user. It says the content is based on general good practice, but web search '
    'is available in this turn and you did not call it. Call the web search tool now, then write the full reply '
    'again, following the Source Attribution Rules: use the internet line if you use its results, or the general '
    'good practice line only if it returned nothing useful. Do not mention this check.'
)

# ── MIP: download_file tool arguments ────────────────────────────────────────
# The tool schema is in chatbot/scripts/bot_setup/saathi_bot.py (TOOL_CONTEXT).
MIP_ARG_TITLE = 'title'
MIP_ARG_GOAL = 'goal'
MIP_ARG_OBJECTIVE = 'objective'
MIP_ARG_DURATION = 'duration'
MIP_ARG_ACTION_PLAN = 'action_plan'
MIP_ARG_SUCCESS_INDICATORS = 'success_indicators'
# Arguments only a MIP download carries (a knowledge download carries none of them).
MIP_FIELDS = (MIP_ARG_GOAL, MIP_ARG_OBJECTIVE, MIP_ARG_DURATION, MIP_ARG_ACTION_PLAN, MIP_ARG_SUCCESS_INDICATORS)

# One action step, in the tool's action_plan and in MipDetails.action_steps.
MIP_STEP_ACTION = 'action'
MIP_STEP_WEEK = 'week'
MIP_STEP_STATUS = 'status'
MIP_STEP_STATUS_PENDING = 'PENDING'
MIP_STEP_STATUS_COMPLETED = 'COMPLETED'   # a done step (update_mip_progress, BE-07)

# MipDetails.files keys.
MIP_FILE_PDF = 'pdf'
MIP_FILE_DOCX = 'docx'

# CompanyBot.other_params['mip'] (set by chatbot/scripts/bot_setup/saathi_bot.py OTHER_PARAMS).
MIP_OTHER_PARAMS_KEY = 'mip'
MIP_MAX_PER_CHAT_KEY = 'max_per_chat'

MIP_HISTORY_REASON_CREATED = 'MIP generated'            # simple_history change reason
MIP_HISTORY_REASON_ADMIN_EDITED = 'Edited in admin'      # change reason of a superuser's admin edit
MIP_HISTORY_REASON_ADMIN_ADDED = 'Added in admin'        # change reason of a check-in rule added in admin
MIP_HISTORY_REASON_FILES_SAVED = 'plan files saved'        # creation.save_mip_files, in the download that created the MIP
MIP_HISTORY_REASON_PLAN_FILES = 'plan downloaded again'    # creation.save_mip_files, a later download of the chat's MIP
MIP_READY_MESSAGE = 'Your plan is ready to download.'   # download message of a complete MIP

# Plan length (MipDetails.duration_days).
MIP_DURATION_DAYS_MIN = 1
MIP_DURATION_DAYS_MAX = 32767        # PositiveSmallIntegerField upper bound
DAYS_PER_WEEK = 7
DAYS_PER_MONTH = 30
DURATION_UNIT_WEEK_PREFIX = 'w'      # "week", "wk", "w"
DURATION_UNIT_MONTH_PREFIX = 'mo'    # "month", "mo"
MIP_DURATION_RE = re.compile(r'(\d+)\s*-?\s*(days?|d|weeks?|wks?|w|months?|mo)\b', re.IGNORECASE)
# Text allowed between the parts of a compound duration ("5 weeks and 5 days", "1 month, 2 weeks").
MIP_DURATION_JOIN_RE = re.compile(r'[\s,]*(?:(?:and|plus|&|\+)\s*)?', re.IGNORECASE)
# A joiner that states a sum outright ("1 week plus 10 days", "10 days + 1 week"): the next part is always added.
MIP_DURATION_PLUS_JOIN_RE = re.compile(r'[\s,]*(?:plus|\+)\s*', re.IGNORECASE)
MIP_BARE_NUMBER_RE = re.compile(r'^\s*(\d+)\s*$')
MIP_NUMBER_RE = re.compile(r'\d+')
# A plan label at the start of a MIP title ("Improvement Plan — ", "Micro-Improvement Plan: ", "MIP for "),
# removed before the title is saved; the rest is "[challenge], [school or organisation]".
MIP_TITLE_LABEL_RE = re.compile(
    r'^\s*(?:(?:micro[\s-]*)?improvement\s+plan|mip)(?:\s*[—–:|-]\s*|\s+(?:for|on)\s+|\s*$)',
    re.IGNORECASE,
)

# ── MIP check-in rules (MipCheckInRule) ──────────────────────────────────────
# Rows are set up by chatbot/scripts/bot_setup/mip_check_in_rules.py.
MIP_RULE_ASK_START_DATE = 'ASK_START_DATE'
# Placeholders a rule's message_template may use.
MIP_RULE_PLACEHOLDER_TITLE = 'title'
MIP_RULE_PLACEHOLDER_START_DATE = 'start_date'
MIP_RULE_PLACEHOLDER_END_DATE = 'end_date'

# ── MIP check-in messages (chatbot/services/mip/check_in_messages.py) ────────
# extra_content key of a saved check-in message: the rule code it asked (e.g. ASK_START_DATE).
MIP_CHECK_IN_KEY = 'check_in'
# CompanyBot.other_params.mip key: route of the bot that writes the check-in messages.
MIP_CHECK_IN_BOT_ROUTE_KEY = 'check_in_bot_route'
# The writer bot's tool and its argument (chatbot/scripts/bot_setup/mip_check_in_bot.py).
MIP_CHECK_IN_TOOL = 'write_check_in'
MIP_CHECK_IN_TOOL_MESSAGE = 'message'
MIP_CHECK_IN_CALL_KIND = 'mip_check_in'   # gateway metadata call_kind and usage log label
# Where a sent check-in's text came from.
MIP_CHECK_IN_SOURCE_WRITER = 'writer'
MIP_CHECK_IN_SOURCE_TEMPLATE = 'template'
MIP_CHECK_IN_MAX_CHARS = 400              # a longer writer message falls back to the rule template
MIP_CHECK_IN_PREVIOUS_LIMIT = 5           # earlier check-ins of the MIP shown to the writer
MIP_CHECK_IN_CONVERSATION_LIMIT = 12      # latest chat messages shown to the writer
MIP_CHECK_IN_MESSAGE_CHARS = 500          # each chat message is cut to this length
MIP_CHECK_IN_STEPS_LIMIT = 10             # action steps listed for the writer
MIP_CHECK_IN_STEP_CHARS = 200             # each action step is cut to this length

# ── MIP admin (chatbot/admin/mip_admin.py, chatbot/filter/mip_filters.py) ────
MIP_ADMIN_EXPORT_FILENAME = 'mips.xlsx'
ADMIN_DATE_RANGE_FILTER_TEMPLATE = 'admin/filters/date_range_filter.html'
ADMIN_TEXT_INPUT_FILTER_TEMPLATE = 'admin/filters/text_input_filter.html'
# A stored file URL is shown as a link only when it starts with one of these.
ADMIN_SAFE_LINK_PREFIXES = ('http://', 'https://')
# Keys inside each MipStory.captured_elements item ({"text", "source", "original_text"?}).
MIP_STORY_ELEMENT_TEXT = 'text'
MIP_STORY_ELEMENT_SOURCE = 'source'
# Query parameters of the MIP list filters (ID boxes, company).
MIP_FILTER_PARAM_MIP_ID = 'mip_id'
MIP_FILTER_PARAM_USER_ID = 'user_id'
MIP_FILTER_PARAM_SESSION_ID = 'session_id'
MIP_FILTER_PARAM_EXTERNAL_SESSION_ID = 'external_session_id'
MIP_FILTER_PARAM_COMPANY = 'company'

# ── Admin created-date dropdown (chatbot/filter/custom_date_from_filter.py) ──
# Option values of the dropdown; the script in chatbot/templates/admin/filter.html acts on them.
ADMIN_DATE_OPTION_CLEAR = 'created_at'
ADMIN_DATE_OPTION_TODAY = 'today'
ADMIN_DATE_OPTION_YESTERDAY = 'yesterday'
ADMIN_DATE_OPTION_LAST_WEEK = 'last_week'
ADMIN_DATE_OPTION_LAST_7_DAYS = 'last_seven_days'
ADMIN_DATE_OPTION_LAST_30_DAYS = 'last_thirty_days'
ADMIN_DATE_OPTION_LAST_MONTH = 'last_month'
ADMIN_DATE_OPTION_SPECIFIC_DATES = 'select_date'
ADMIN_DATE_OPTION_ON_DATE = 'on_date'
