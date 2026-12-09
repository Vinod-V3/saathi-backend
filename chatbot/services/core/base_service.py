from chatbot.models import CompanyChat, Profile, CompanyBot, ChatSession, BotVernacular
from chatbot.services.session_ownership import is_session_owner
import logging

logger = logging.getLogger('django')


class BaseChatService:
    """Common service for shared database operations and utilities"""

    @staticmethod
    def get_session_data(session_id, profile_id, bot_route, company_bot_id=None):
        """
        Retrieve common session data. When the chat belongs to another profile, returns
        forbidden=True with no chat and no chat history.

        `company_bot_id` is the bot the WebSocket authenticate checked for this chat. It is used
        as is: a route is unique per company only, and Elevate profiles have no company, so
        looking the route up again can match another company's bot. The lookup by `bot_route`
        is only for tasks queued without it.
        """
        chat_session = ChatSession.objects.filter(session=session_id).first()
        profile = Profile.objects.filter(id=profile_id).first()

        if company_bot_id:
            company_bot = CompanyBot.objects.get(pk=company_bot_id)
        elif profile and profile.company_id:
            company_bot = CompanyBot.objects.get(company=profile.company, route=bot_route)
        else:
            company_bot = CompanyBot.objects.get(route=bot_route)

        if chat_session and not is_session_owner(chat_session, profile):
            logger.warning('[get_session_data] profile %s does not own chat %s (owner profile %s); refused',
                           profile_id, session_id, chat_session.profile_id)
            return {
                'forbidden': True,
                'company_chats': CompanyChat.objects.none(),
                'chat_session': None,
                'profile': profile,
                'company_bot': company_bot
            }

        return {
            'forbidden': False,
            'company_chats': CompanyChat.objects.filter(session=session_id).order_by('created_at'),
            'chat_session': chat_session,
            'profile': profile,
            'company_bot': company_bot
        }

    @staticmethod
    def get_bot_vernacular_and_intro(company_bot, profile):
        """Handle bot vernacular and intro message logic"""
        bot_vernacular = BotVernacular.objects.filter(company_bot=company_bot).first()
        intro_mssg = None

        if bot_vernacular:
            if profile and profile.first_name:
                intro_mssg = bot_vernacular.introductory_message
                # Insert first name into intro message
                first_word = intro_mssg.split(" ")[0]
                remaining_message = " ".join(intro_mssg.split(" ")[1:])
                intro_mssg = f"{first_word} {profile.first_name}, {remaining_message}"
            else:
                intro_mssg = getattr(bot_vernacular, 'alt_introductory_message',
                                     bot_vernacular.introductory_message)

        return bot_vernacular, intro_mssg

    @staticmethod
    def get_user_profile_info(profile):
        """Extract user profile information"""
        if not profile or not profile.first_name:
            return None

        profile_addresses = profile.profile_address.all().first()
        address_components = [
            profile_addresses.district if profile_addresses and profile_addresses.district else "",
            profile_addresses.block if profile_addresses and profile_addresses.block else "",
            profile_addresses.state if profile_addresses and profile_addresses.state else ""
        ]
        address_string = ", ".join(filter(None, address_components))

        return {
            "first_name": profile.first_name,
            "user_location": address_string
        }
