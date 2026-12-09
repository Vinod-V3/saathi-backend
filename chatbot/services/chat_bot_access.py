"""
Which bots a chat client may open.

A bot route comes from the client (the WebSocket authenticate frame, the public bot
catalog), so it is never proof that the bot is meant for chat. Only the main bot of an
active Flow (Flow.bot) is. Helper bots that the backend calls itself (the title bot, the
MIP summary bot, the MIP check-in writer, state-machine pre/post-process bots) are linked
as Flow.title_bot / Flow.story_bot or from another bot's other_params, never as Flow.bot,
so they are left out.

Used by the WebSocket authenticate (consumers/async_consumer.py) and the public bot
catalog (views/drf_views.py).
"""
from django.db.models import Exists, OuterRef

from chatbot.models.company_models import CompanyBot, Flow


def chat_bots():
    """CompanyBots that are the main bot of at least one active Flow (one row per bot)."""
    return CompanyBot.objects.filter(
        Exists(Flow.objects.filter(bot=OuterRef('pk'), active=True))
    )
