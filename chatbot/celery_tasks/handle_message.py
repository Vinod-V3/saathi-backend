from asgiref.sync import async_to_sync
from channels.layers import get_channel_layer
from chatbot.models import RouteLanguageChoices, Voice, VoiceType
from chatbot.utils.audio_provider_utils import text_translate_provider
import logging


channel_layer = get_channel_layer()
logger = logging.getLogger('django')


def _translate_chips(extra_content, voice_provider, route):
    if not extra_content or not voice_provider:
        return extra_content
    chips = extra_content.get('quick_reply_chips')
    if not chips:
        return extra_content
    translated = []
    for chip in chips:
        if not isinstance(chip, str):
            translated.append(chip)
            continue
        try:
            resp = text_translate_provider(
                voice_provider=voice_provider, message_body=chip,
                target_language=route, source_language='en'
            )
            if resp.get('status') == 200:
                translated.append(resp.get('content') or chip)
            else:
                logger.error('[_translate_chips] chip translation failed status=%s — using original', resp.get('status'))
                translated.append(chip)
        except Exception as e:
            logger.error('[_translate_chips] chip translation exception: %s — using original', e)
            translated.append(chip)
    extra_content['quick_reply_chips'] = translated
    return extra_content


def _needs_translation(route, accumulated_message):
    return route != 'en' and accumulated_message and accumulated_message != ''


def translate_bot_message(accumulated_message, route, company_bot, extra_content=None,
                          is_bot_vernacular_message=False):
    """
    The translated text of a bot message and its extra_content with the quick-reply chips translated.
    Returns (None, extra_content) when there is nothing to translate (English or an empty message).
    Split from translate_and_send_message so a caller can save the translated message before sending it.
    """
    if not _needs_translation(route, accumulated_message):
        return None, extra_content

    logger.info("target_language_code: %s", route)

    if is_bot_vernacular_message:
        # Message is already in the target language — skip translation entirely.
        translated_messages = accumulated_message
        voice_provider = None
    else:
        voice_provider = Voice.objects.filter(
            company_bot=company_bot, type=VoiceType.TextToText, language=route
        ).first()

        response = text_translate_provider(
            voice_provider=voice_provider, message_body=accumulated_message, target_language=route,
            source_language='en'
        )
        if response.get('status') == 200:
            translated_messages = response.get('content')
        else:
            translated_messages = accumulated_message

    return translated_messages, _translate_chips(extra_content, voice_provider, route)


def send_bot_message(current_channel_name, message, finish_reason, current_step_number, extra_content=None):
    """Send a bot message, as it is, to the chat's WebSocket channel."""
    async_to_sync(channel_layer.send)(
        current_channel_name,
        {
            "type": "chat.message",
            "text": {
                "msg": message,
                "source": "bot",
                "finish_reason": finish_reason,
                "step": current_step_number,
                "extra_content": extra_content
            },
        },
    )


def translate_and_send_message(
        accumulated_message, current_channel_name, current_step_number, finish_reason, route, company_bot,
        extra_content=None, is_bot_vernacular_message=False
):

    if _needs_translation(route, accumulated_message):
        translated_messages, extra_content = translate_bot_message(
            accumulated_message, route, company_bot, extra_content, is_bot_vernacular_message
        )
        send_bot_message(current_channel_name, translated_messages, finish_reason, current_step_number, extra_content)
        logger.info(f"Translated message: %s", translated_messages)
        return translated_messages
    else:
        logger.info(f"Sending  accumulated_message: %s", accumulated_message)
        send_bot_message(current_channel_name, accumulated_message, finish_reason, current_step_number, extra_content)
        return None

def get_language_code_from_route(route):
    route = route.strip()
    for choice in RouteLanguageChoices:
        if choice.value == route:
            return choice.value
    return RouteLanguageChoices.ENGLISH.value
