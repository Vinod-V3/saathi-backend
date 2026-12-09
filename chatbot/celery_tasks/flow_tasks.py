from celery import shared_task

from chatbot.services.core.bot_service_factory import BotServiceFactory
from chatbot.services.core.orchestrator import ChatOrchestrator
import logging

logger = logging.getLogger('django')


@shared_task
def get_flow_response(channel_name, session_id, profile_id, route, bot_type, bot_route, access_token=None,
                      ums_profile=None, company_bot_id=None):
    """`company_bot_id`: the bot the WebSocket authenticate checked (None only in tasks queued
    by an older consumer, which fall back to the lookup by `bot_route`)."""
    logger.info('[get_flow_response] bot_type=%s bot_route=%s company_bot_id=%s', bot_type, bot_route, company_bot_id)
    bot_strategy = BotServiceFactory.create_bot_service(
        bot_type=bot_type, route=bot_route
    )
    orchestrator = ChatOrchestrator(bot_strategy=bot_strategy)
    return orchestrator.process_chat_request(
        channel_name=channel_name, session_id=session_id, profile_id=profile_id,
        language=route, access_token=access_token, ums_profile=ums_profile,
        company_bot_id=company_bot_id
    )
