from chatbot.models import ChatStatus, CompanyChat, CompanyBotTypeChoices, LLMProvider, Voice, VoiceType
from chatbot.constants.constants import (
    EXTRA_CONTENT_KEY, FINISH_REASON_STOP, INITIATED_BY_AI, MIP_HISTORY_REASON_FILES_SAVED,
    MIP_HISTORY_REASON_PLAN_FILES, MIP_IDS_KEY, MIP_READY_MESSAGE, MIP_RULE_ASK_START_DATE,
)
from chatbot.constants.messages import MSG_MIP_DOWNLOAD_UNAVAILABLE
from chatbot.models.company_models import CompanyStateMachine
from chatbot.services.response_handlers.base_response_handler import BaseResponseHandler, channel_layer
from asgiref.sync import async_to_sync
from chatbot.utils.shiksha_chaupal.date_utils import handle_date_prompt
from chatbot.celery_tasks.common_chat_tasks import save_in_company_db
from chatbot.celery_tasks.handle_message import send_bot_message, translate_and_send_message, translate_bot_message
from chatbot.utils.audio_provider_utils import text_translate_provider
from functools import lru_cache
import logging
import json
import os
import re
from json_repair import repair_json

logger = logging.getLogger('django')

_elevate_profile_value_pattern = os.getenv('ELEVATE_PROFILE_VALUE_REGEX')
try:
    ELEVATE_PROFILE_VALUE_REGEX = re.compile(_elevate_profile_value_pattern) if _elevate_profile_value_pattern else None
except re.error as e:
    logger.error('[onboarding_profile] invalid ELEVATE_PROFILE_VALUE_REGEX — validation disabled: %s', e)
    ELEVATE_PROFILE_VALUE_REGEX = None


def _translate_saved_text(message, language, voice_provider):
    response = text_translate_provider(
        voice_provider=voice_provider, message_body=message,
        target_language=language, source_language='en',
    )
    content = response.get('content') if isinstance(response, dict) else None
    if (not isinstance(response, dict) or response.get('status') != 200
            or not isinstance(content, str) or not content.strip()):
        raise ValueError('Saved message translation failed')
    return content


@lru_cache(maxsize=128)
def _translate_handoff_placeholder(language, voice_provider):
    """Cache successful fixed text only, per language and Voice configuration."""
    return _translate_saved_text('Understood.', language, voice_provider)


class CommonResponseHandler(BaseResponseHandler):
    """Common Response handler for bot"""

    def check_early_return(self, chat_session, **kwargs):
        """Check for EVENT state early return"""
        company_bot = kwargs['company_bot']

        try:
            state_machine = CompanyStateMachine.objects.filter(
                company_bot=company_bot, step=chat_session.current_step
            ).first()
            if state_machine and state_machine.name == 'EVENT_DATE':
                print("Here inside")
                return self._handle_event_state(chat_session=chat_session, state_machine=state_machine, **kwargs)
        except Exception as e:
            print("Error: ", e)
            logger.error(f"Error in check_early_return: {e}")

        return None

    def _handle_event_state(self, chat_session, state_machine, **kwargs):
        """Handle EVENT state with date prompt"""
        intro_mssg = kwargs.get('intro_mssg')
        profile = kwargs.get('profile')
        other_info = kwargs.get('other_info')
        channel_name = kwargs['channel_name']
        language = kwargs['language']
        company_bot = kwargs['company_bot']
        session_id = kwargs['session_id']
        profile_id = kwargs['profile_id']
        print("Before date fun")
        company_chats = CompanyChat.objects.filter(session=session_id).order_by('created_at')
        bot_question = handle_date_prompt(
            intro_mssg=intro_mssg,
            profile=profile,
            company_chats=company_chats,
            other_info=other_info
        )
        print("DATE RES: ", bot_question)
        is_vernacular_error = False
        if bot_question is None:
            bot_question, is_vernacular_error = self.get_error_message(company_bot, language)

        if bot_question == '':
            return {
                "toolUseId": "tooluse_auto_advance",
                "name": "get_state_information",
                "input": {
                    "next_state_name": 'AUTO',
                    "reason": "Date parsed successfully"
                }
            }
        else:
            translated_message = self.translate_message(
                message=bot_question, channel_name=channel_name, step_number=chat_session.current_step,
                language=language, company_bot=company_bot, is_bot_vernacular_message=is_vernacular_error
            )

            stage = state_machine.name if state_machine else None

            self.save_message(
                session_id=session_id, profile_id=profile_id, message=bot_question, chunks=None,
                status=ChatStatus.IN_PROGRESS, translated_message=translated_message, stage=stage,
                bot_history_id=kwargs.get('bot_history_id'),
            )

            return bot_question

    def get_messages_for_llm(self, **kwargs):
        """Use temp_messages if available, otherwise original messages"""
        temp_messages = kwargs.get('temp_messages')
        messages = kwargs.get('messages')
        return temp_messages if temp_messages else messages

    def _send_db_question(self, bot_question, chat_session, chunks, **kwargs):
        """Send bot question from database for NON_LLM operations"""
        company_bot = kwargs['company_bot']
        session_id = kwargs['session_id']
        channel_name = kwargs['channel_name']
        language = kwargs['language']
        profile_id = kwargs['profile_id']

        modified_bot_question = kwargs.get('modified_bot_question')
        if modified_bot_question:
            bot_question = modified_bot_question
            logger.info(f"Using modified bot_question from preprocessing: {bot_question[:100]}")

        try:
            state_machine = CompanyStateMachine.objects.get(
                company_bot=company_bot, step=chat_session.current_step
            )
        except CompanyStateMachine.DoesNotExist:
            logger.error(f"State machine not found for step {chat_session.current_step}")
            err_msg, _ = self.get_error_message(company_bot, language)
            return err_msg
        
        chat_status = self.get_chat_status(
            state_machine=state_machine, company_bot=company_bot
        )
        
        # Translate and send to WebSocket
        translated_message = self.translate_message(
            message=bot_question,
            channel_name=channel_name,
            step_number=chat_session.current_step,
            language=language,
            company_bot=company_bot
        )
        
        # Save to database with metadata indicating this is a NON_LLM question from DB
        self.save_message(
            session_id=session_id,
            profile_id=profile_id,
            message=bot_question,
            chunks=chunks,
            status=chat_status,
            translated_message=translated_message,
            stage=state_machine.name,
            other_params={
                'message_type': 'question',
                'operation_type': 'non_llm',
                'source': 'database'
            },
            bot_history_id=kwargs.get('bot_history_id'),
        )
        
        logger.info(f"Sent NON_LLM bot question from DB for state: {state_machine.name}")
        return bot_question


    def is_function_call(self, response):
        """Override to handle empty responses as function calls"""
        if super().is_function_call(response):
            return True

        # JSON response tools (e.g. process_user_input) are not state machine calls
        if isinstance(response, dict) and 'function_call' in response:
            fc_name = response['function_call'].get('name', '')
            if fc_name and fc_name != 'get_state_information':
                return False

        # Check for OpenAI Responses API function call format
        if isinstance(response, dict):
            if response.get('finish_reason') == 'function_call' and 'function_call' in response:
                print("DEBUG: Detected OpenAI Responses API function call format")
                logger.info("Detected OpenAI Responses API function call format")
                return True
            
            if response.get('should_function_call', False):
                print("DEBUG: should_function_call is True, treating as function call")
                logger.info("should_function_call flag is True, treating as function call")
                return True

        try:
            extracted_response, _, meta = self._extract_response_and_reason(response)
            if meta:
                flag = meta.get("should_function_call")
                if isinstance(flag, str):
                    flag = flag.strip().lower() in ("true", "yes", "1")
                if flag is True:
                    print("DEBUG: should_function_call detected via meta in is_function_call")
                    logger.info("should_function_call detected via meta in is_function_call")
                    return True
            if extracted_response == '':
                print(
                    "DEBUG: Empty response detected in is_function_call, treating as function call for postprocessing")
                return True
        except Exception as e:
            print(f"DEBUG: Error in is_function_call extraction: {e}")
            logger.error(f"Error in is_function_call extraction: {e}")

        return False

    def _analyze_response(self, response):
        """
        Analyze response to determine if it's a function call and extract content.
        """
        is_actual_function_call = self.is_function_call(response=response)

        if is_actual_function_call:
            return True, None, None

        extracted_response, reason_text, meta = self._extract_response_and_reason(response)

        if meta:
            flag = meta.get("should_function_call")
            if isinstance(flag, str):
                flag = flag.strip().lower() in ("true", "yes", "1")
            if flag is True:
                print("DEBUG: should_function_call detected via meta in _analyze_response")
                logger.info("should_function_call detected via meta in _analyze_response")
                return True, None, None

        if extracted_response == '':
            print("DEBUG: Empty response detected after extraction, treating as function call for state transition")
            return True, extracted_response, reason_text

        return False, extracted_response, reason_text

    def analyze_response_for_postprocessing(self, response):
        """Override to handle empty responses as function calls for postprocessing"""
        is_function_call, _, _ = self._analyze_response(response)
        return is_function_call

    def process_response(self, response, chat_session, chunks, streaming_completed=False, **kwargs):
        """Process a common response. A short reply is sent as it is: no word-count retry (T07)."""

        # Route non-state-machine function calls to the appropriate handler.
        _freeflow_action_tools = {'download_file'}
        _json_message_tools = {'process_user_input', 'respond_to_user'}
        _profile_tools = {'submit_user_context'}
        if isinstance(response, dict) and 'function_call' in response:
            fc_name = response.get('function_call', {}).get('name', '')
            if fc_name in _freeflow_action_tools:
                return self._handle_freeflow_function_call(response, chat_session, chunks, **kwargs)
            elif fc_name in _json_message_tools:
                return self._handle_json_tool_response(response, chat_session, chunks, **kwargs)
            elif fc_name in _profile_tools:
                return self._handle_profile_tool_response(response, chat_session, chunks, **kwargs)

        skip_llm_call = kwargs.get('skip_llm', False)
        send_bot_question = kwargs.get('send_bot_question', False)
        print(f"DEBUG: skip_llm_call: {skip_llm_call}")

        # Handle NON_LLM operation type - send bot_question directly from database
        if send_bot_question and skip_llm_call:
            bot_question = kwargs.get('bot_question_from_db')
            if bot_question:
                return self._send_db_question(
                    bot_question=bot_question,
                    chat_session=chat_session,
                    chunks=chunks,
                    **kwargs
                )

        current_step = chat_session.current_step

        if skip_llm_call:
            is_function_call = True
            expected_output_response = None
            reason_text = None
            print("DEBUG: Skipping LLM call, treating as function call")
        else:
            is_function_call, expected_output_response, reason_text = self._analyze_response(response)
            print(f"DEBUG: Analysis result - is_function_call: {is_function_call}")
            print(f"DEBUG: expected_output_response: '{expected_output_response}'")
            print(f"DEBUG: reason_text: '{reason_text}'")

        company_bot = kwargs['company_bot']

        forward_kwargs = kwargs.copy()

        forward_kwargs['messages'] = self.get_messages_for_llm(**kwargs)
        forward_kwargs['skip_next_stage'] = kwargs.get('skip_next_stage', False)
        forward_kwargs['target_stage'] = kwargs.get('target_stage', False)
        forward_kwargs['skip_next_stage_preprocessing'] = kwargs.get('skip_next_stage_preprocessing', False)

        # Handle function calls for STATE_MACHINE bots
        if is_function_call and company_bot and company_bot.bot_type == CompanyBotTypeChoices.STATE_MACHINE:
            print("DEBUG: Processing as STATE_MACHINE function call")
            return self._handle_function_call(
                response=response, chat_session=chat_session, chunks=chunks, **forward_kwargs
            )
        # Handle function calls for FREE_FLOW bots (like download_file)
        elif is_function_call and isinstance(response, dict) and 'function_call' in response:
            print("DEBUG: Processing as FREE_FLOW function call")
            logger.info(f"FREE_FLOW function call detected: {response}")
            return self._handle_freeflow_function_call(
                response=response, 
                chat_session=chat_session, 
                chunks=chunks, 
                **kwargs
            )
        else:
            print("DEBUG: Processing as regular response")
            final_response = expected_output_response if (
                    expected_output_response is not None and expected_output_response != "") else response
            return self._handle_regular_response(
                response=final_response, chat_session=chat_session, chunks=chunks, current_step=current_step,
                streaming_completed=streaming_completed, reason=reason_text, **kwargs
            )

    def _extract_response_and_reason(self, response):
        """Extract both response and reason from the response"""
        logger.info(f"DEBUG: Extracting response and reason from response type: {type(response)}")
        logger.info(f"DEBUG: Response content preview: {str(response)[:200]}...")

        try:
            if isinstance(response, str):
                logger.info("DEBUG: Response is string")

                stripped = response.strip()
                if not (stripped.startswith('{') and stripped.endswith('}')):
                    if ('"response"' in stripped or '"reason"' in stripped) and ':' in stripped:
                        logger.info("DEBUG: String looks like JSON without outer braces, adding them")
                        response = '{' + stripped + '}'
                        logger.info(f"DEBUG: Fixed JSON string: {response[:200]}...")

                if not (response.strip().startswith('{') and response.strip().endswith('}')):
                    logger.info("DEBUG: String doesn't look like JSON, treating as plain text response")
                    return response, None, None

                logger.info("DEBUG: String looks like JSON, attempting parsing")
                try:
                    parsed_response = json.loads(response)
                    logger.info("DEBUG: Successfully parsed JSON from string")
                except json.JSONDecodeError:
                    try:
                        repaired_json = repair_json(response)
                        parsed_response = json.loads(repaired_json)
                        logger.info("DEBUG: Successfully repaired and parsed JSON")
                    except Exception as repair_error:
                        logger.info(f"DEBUG: JSON repair failed: {repair_error}")
                        return response, None, None

                response = parsed_response

            if isinstance(response, dict):
                logger.info("DEBUG: Processing dict response")
                logger.info(f"DEBUG: Dict keys: {list(response.keys())}")

                response_copy = response.copy()
                extracted_data = None

                if 'toolUseId' in response_copy and 'input' in response_copy:
                    logger.info("DEBUG: Found direct tool use format (toolUseId + input)")
                    extracted_data = response_copy.get('input')

                elif 'name' in response_copy and 'parameters' in response_copy:
                    logger.info("DEBUG: Found simple function call format (name + parameters)")
                    extracted_data = response_copy.get('parameters')

                elif 'parameters' in response_copy:
                    logger.info("DEBUG: Found parameters format")
                    extracted_data = response_copy.get('parameters')

                elif 'input' in response_copy:
                    logger.info("DEBUG: Found input format")
                    extracted_data = response_copy.get('input')

                elif 'output' in response_copy and 'message' in response_copy['output']:
                    logger.info("DEBUG: Found Bedrock nested response format")
                    content = response_copy['output']['message'].get('content', [])
                    for item in content:
                        if 'toolUse' in item:
                            extracted_data = item['toolUse'].get('input', {})
                            break

                elif 'function_call' in response_copy:
                    logger.info("DEBUG: Found OpenAI function_call format")
                    arguments = response_copy['function_call'].get('arguments', {})
                    if isinstance(arguments, str):
                        try:
                            extracted_data = json.loads(arguments)
                        except json.JSONDecodeError:
                            try:
                                repaired_arguments = repair_json(arguments)
                                extracted_data = json.loads(repaired_arguments)
                            except Exception:
                                extracted_data = None
                    else:
                        extracted_data = arguments

                elif 'tool_calls' in response_copy:
                    logger.info("DEBUG: Found OpenAI tool_calls format")
                    tool_calls = response_copy['tool_calls']
                    if tool_calls and len(tool_calls) > 0:
                        tool_call = tool_calls[0]
                        if 'function' in tool_call:
                            arguments = tool_call['function'].get('arguments', {})
                            if isinstance(arguments, str):
                                try:
                                    extracted_data = json.loads(arguments)
                                except json.JSONDecodeError:
                                    try:
                                        repaired_arguments = repair_json(arguments)
                                        extracted_data = json.loads(repaired_arguments)
                                    except Exception:
                                        extracted_data = None
                            else:
                                extracted_data = arguments
                else:
                    logger.info("DEBUG: Checking if response/reason are directly in dict")
                    if 'response' in response_copy or 'reason' in response_copy:
                        extracted_data = response_copy

                logger.info(f"DEBUG: Extracted data type: {type(extracted_data)}")
                if extracted_data:
                    logger.info(
                        f"DEBUG: Extracted data keys: {list(extracted_data.keys()) if isinstance(extracted_data, dict) else 'Not a dict'}")

                meta = extracted_data.copy() if isinstance(extracted_data, dict) else None
                if extracted_data and isinstance(extracted_data, dict):
                    if len(extracted_data) == 0:
                        print(
                            f"DEBUG: Empty extracted_data detected from LLM (input/parameters) - treating as function call")
                        logger.info(
                            f"Empty extracted_data detected from LLM (input/parameters) - treating as function call: {response}")
                        return '', ('LLM returned empty input/parameters - treating as function call to '
                                    'proceed to next state'), meta

                    response_text = extracted_data.get('response', '')
                    reason_text = extracted_data.get('reason', '')
                    logger.info(
                        f"DEBUG: Final extraction - response: '{response_text[:100]}...', "
                        f"reason: '{reason_text[:100]}...'")
                    return response_text, reason_text, meta

                elif extracted_data and isinstance(extracted_data, str):
                    logger.info("DEBUG: Extracted data is string, trying to parse as JSON")
                    try:
                        parsed_data = json.loads(extracted_data)
                    except json.JSONDecodeError:
                        try:
                            repaired_data = repair_json(extracted_data)
                            parsed_data = json.loads(repaired_data)
                            logger.info("DEBUG: Successfully repaired string data")
                        except Exception as e:
                            logger.info(f"DEBUG: Failed to parse string data: {e}")
                            return extracted_data, None, meta

                    if isinstance(parsed_data, dict):
                        response_text = parsed_data.get('response', '')
                        reason_text = parsed_data.get('reason', '')
                        logger.info(
                            f"DEBUG: Parsed string data - response: '{response_text[:100]}...', reason: "
                            f"'{reason_text[:100]}...'")
                        meta = parsed_data.copy()
                        return response_text, reason_text, meta

                logger.info("DEBUG: No specific format matched, checking original dict for response/reason")
                response_text = response_copy.get('response', '')
                reason_text = response_copy.get('reason', '')
                if response_text or reason_text:
                    logger.info(
                        f"DEBUG: Found in original dict - response: '{response_text[:100]}...', reason: "
                        f"'{reason_text[:100]}...'"
                    )
                    return response_text, reason_text, meta

        except Exception as e:
            logger.info(f"DEBUG: Error extracting response and reason: {e}")
            logger.error(f"Error extracting response and reason: {e}")

        logger.info("DEBUG: Fallback - returning original response as string")
        final_response = str(response) if not isinstance(response, str) else response
        return final_response, None, None

    def _extract_expected_output(self, response):
        """Extract expected_output from function call response if it exists and is not empty"""
        print(f"DEBUG: Extracting expected_output from response type: {type(response)}")
        print(f"DEBUG: Response content: {response}")

        def _extract_and_return(expected_output, format_name):
            """Helper to extract and return expected_output if not empty"""
            print(f"DEBUG: Expected output from {format_name}: '{expected_output}'")
            return expected_output if expected_output else None

        def _parse_json_string(json_str):
            """Helper to safely parse JSON string"""
            try:
                import json
                return json.loads(json_str)
            except json.JSONDecodeError:
                return None

        try:
            if isinstance(response, dict):
                if 'name' in response and 'parameters' in response:
                    print("DEBUG: Found simple function call format (NEW)")
                    expected_output = response['parameters'].get('expected_output', '')
                    return _extract_and_return(expected_output, "simple function call")

                elif 'toolUseId' in response and 'input' in response:
                    print("DEBUG: Found direct tool use format (OLD)")
                    expected_output = response['input'].get('expected_output', '')
                    return _extract_and_return(expected_output, "direct tool use")

                elif 'output' in response and 'message' in response['output']:
                    print("DEBUG: Found Bedrock response format")
                    content = response['output']['message'].get('content', [])
                    for item in content:
                        if 'toolUse' in item:
                            expected_output = item['toolUse'].get('input', {}).get('expected_output', '')
                            return _extract_and_return(expected_output, "Bedrock format")

                elif 'function_call' in response or 'tool_calls' in response:
                    print("DEBUG: Found OpenAI-style function call format")

                    if 'tool_calls' in response:
                        for tool_call in response['tool_calls']:
                            if 'function' in tool_call:
                                arguments = tool_call['function'].get('arguments', {})
                                if isinstance(arguments, str):
                                    arguments = _parse_json_string(arguments)
                                if arguments:
                                    expected_output = arguments.get('expected_output', '')
                                    return _extract_and_return(expected_output, "OpenAI tool_calls")

                    elif 'function_call' in response:
                        arguments = response['function_call'].get('arguments', {})
                        if isinstance(arguments, str):
                            arguments = _parse_json_string(arguments)
                        if arguments:
                            expected_output = arguments.get('expected_output', '')
                            return _extract_and_return(expected_output, "OpenAI function_call")

            elif isinstance(response, str):
                print("DEBUG: Found string response, trying to parse JSON")
                if 'get_state_information' in response:
                    import re
                    json_match = re.search(r'\{.*\}', response, re.DOTALL)
                    if json_match:
                        parsed = _parse_json_string(json_match.group())
                        if parsed:
                            expected_output = parsed.get('expected_output', '')
                            return _extract_and_return(expected_output, "string parsing")

        except Exception as e:
            print(f"DEBUG: Error extracting expected_output: {e}")
            logger.error(f"Error extracting expected_output: {e}")

        print("DEBUG: No expected_output found, returning None")
        return None

    def _handle_function_call(self, response, chat_session, chunks, **kwargs):
        """Handle function call for guided guest"""

        company_bot = kwargs['company_bot']
        session_id = kwargs['session_id']
        channel_name = kwargs['channel_name']
        language = kwargs['language']
        profile_id = kwargs['profile_id']
        skip_next_stage = kwargs.get('skip_next_stage', False)
        skip_next_stage_preprocessing = kwargs.get('skip_next_stage_preprocessing', False)
        target_stage = kwargs.get('target_stage')
        modified_bot_question = kwargs.get('modified_bot_question')
        if skip_next_stage:
            if target_stage and isinstance(target_stage, int):
                if skip_next_stage_preprocessing:
                    chat_session.current_step = target_stage + 1
                    logger.info(
                        f"Skipping target stage {target_stage} due to preprocessing, moving to {target_stage + 1}")
                else:
                    chat_session.current_step = target_stage
            else:
                chat_session.current_step += 2

        elif skip_next_stage_preprocessing:
            chat_session.current_step += 2
            logger.info(f"Skipping next stage {chat_session.current_step - 1} due to preprocessing")

        else:
            chat_session.current_step += 1

        total_steps = CompanyStateMachine.objects.filter(
            company_bot=company_bot
        ).count()

        if chat_session.current_step >= total_steps:
            chat_session.session_status = ChatStatus.COMPLETED
        chat_session.save()

        state_machine = CompanyStateMachine.objects.filter(
            company_bot=company_bot, step=chat_session.current_step
        ).first()
        if not state_machine:
            return None

        if modified_bot_question:
            bot_question = modified_bot_question
            logger.info(f"Using modified bot_question from preprocessing: {bot_question[:100]}")
        else:
            bot_question = state_machine.bot_question

        # Check if this is a NON_LLM state - if so, just use bot_question from DB
        is_non_llm = False
        if hasattr(state_machine, 'operation_type'):
            from chatbot.models.enums import OperationTypeChoices
            if state_machine.operation_type == OperationTypeChoices.NON_LLM:
                is_non_llm = True
                logger.info(f"State {state_machine.name} is NON_LLM, using bot_question from DB")

        chat_status = self.get_chat_status(state_machine=state_machine, company_bot=company_bot)

        print("sending bot_question: ", bot_question)
        translated_message = self.translate_message(
            message=bot_question, channel_name=channel_name, step_number=chat_session.current_step,
            language=language, company_bot=company_bot
        )

        other_params = {'function_call_response': response}
        if is_non_llm:
            other_params.update({
                'message_type': 'question',
                'operation_type': 'non_llm',
                'source': 'database'
            })
        print(f"DEBUG: Saving function call response in other_params: {response}")
        stage = state_machine.name if state_machine else None
        self.save_message(
            session_id=session_id, profile_id=profile_id, message=bot_question, chunks=chunks,
            status=chat_status, translated_message=translated_message, stage=stage,
            other_params=other_params, bot_history_id=kwargs.get('bot_history_id'),
        )

        return response

    def _handle_regular_response(self, response, chat_session, company_bot,
                                 session_id, channel_name, language, profile_id,
                                 chunks, current_step, reason=None,
                                 streaming_completed=False, **kwargs):
        """Handle regular response for guided guest"""
        state_machine = CompanyStateMachine.objects.filter(
            company_bot=company_bot, step=chat_session.current_step
        ).first()
        extra_content = None

        print("[_handle_regular_response] Response: ", response)

        response, extra_content = self._handle_response_extra_content(
            response=response, company_bot=company_bot
        )

        llm_extra_content = kwargs.get('llm_extra_content')
        if llm_extra_content:
            if extra_content:
                extra_content.update(llm_extra_content)
            else:
                extra_content = llm_extra_content

        if streaming_completed:
            print("Streaming already completed - skipping duplicate processing")
            logger.info("Streaming already completed - skipping duplicate processing")
            return None

        translated_message = self.translate_message(
            message=response, channel_name=channel_name, step_number=current_step,
            language=language, company_bot=company_bot, extra_content=extra_content,
            is_bot_vernacular_message=kwargs.get('is_bot_vernacular_message', False),
        )

        other_params = {}
        if reason:
            other_params['reason'] = reason
            print(f"DEBUG: Adding reason to other_params: {reason}")

        if extra_content:
            public_extra = {k: v for k, v in extra_content.items() if not k.startswith('_')}
            if public_extra:
                other_params['extra_content'] = public_extra

        stage = state_machine.name if state_machine else None
        if response and str(response).strip():
            message_to_save = response
        elif extra_content and extra_content.get("query") and str(extra_content.get("query")).strip():
            message_to_save = extra_content["query"]
        else:
            message_to_save = "Understood."

        if message_to_save != response and translated_message is None and language != 'en':
            try:
                voice_provider = Voice.objects.filter(
                    company_bot=company_bot, type=VoiceType.TextToText, language=language,
                ).first()
                if voice_provider:
                    if message_to_save == 'Understood.':
                        translated_message = _translate_handoff_placeholder(language, voice_provider)
                    else:
                        translated_message = _translate_saved_text(message_to_save, language, voice_provider)
            except Exception:
                logger.warning('Saved hand-off translation failed; keeping original text')

        self.save_message(
            session_id=session_id, profile_id=profile_id, message=message_to_save, chunks=chunks,
            status=ChatStatus.IN_PROGRESS, translated_message=translated_message, stage=stage,
            other_params=other_params if other_params else None, bot_history_id=kwargs.get('bot_history_id'),
        )

        return response

    def _handle_response_extra_content(self, response, company_bot):
        extra_content = None
        if company_bot.bot_type == CompanyBotTypeChoices.SIMPLE:
            if response and isinstance(response, dict):
                extracted_data = response.pop("parameters", response.pop("input", None))
                if extracted_data and isinstance(extracted_data, dict):
                    response.clear()
                    response.update(extracted_data)

        print("Updated response post clean: ", response)
        logger.info(f"Updated response post clean: {response}")
        if response and isinstance(response, dict):
            query = response.get("query", "")

            extra_content = {
                "query": query,
                "should_move_forward": response.get("should_move_forward", 'no'),
                "validation": response.get("validation", "")
            }
            import json_repair
            tag_context = company_bot.tag_context
            if tag_context:
                tag_context = json_repair.repair_json(tag_context, return_objects=True)

            message = response.get("message") or response.get("response", "")
            validation = response.get("validation")

            if response.get("should_move_forward") == 'yes':
                message = ''
            elif tag_context and validation:
                message = tag_context.get(validation, message)

            quick_reply_chips = response.get("quick_reply_chips")
            if quick_reply_chips is not None:
                extra_content["quick_reply_chips"] = quick_reply_chips

            response = message

        return response, extra_content

    def _handle_json_tool_response(self, response, chat_session, chunks, **kwargs):
        """Handle tool calls where the arguments ARE the response (e.g. process_user_input)."""
        arguments = response['function_call'].get('arguments', {})
        if isinstance(arguments, str):
            try:
                arguments = json.loads(arguments)
            except json.JSONDecodeError:
                arguments = repair_json(arguments, return_objects=True)

        # Persist finalized_sources from respond_to_user so the orchestrator can inject them into the next prompt
        finalized_sources = arguments.get('finalized_sources')
        if finalized_sources is not None:
            other_params = chat_session.other_params or {}
            other_params['finalized_sources'] = finalized_sources
            chat_session.other_params = other_params
            chat_session.save(update_fields=['other_params'])

        return self._handle_regular_response(
            response=arguments,
            chat_session=chat_session,
            chunks=chunks,
            current_step=chat_session.current_step,
            **kwargs
        )

    def _handle_profile_tool_response(self, response, chat_session, chunks, **kwargs):
        """Handle submit_user_context — mark onboarding complete, push context to Elevate, inject into extra_content."""
        arguments = response['function_call'].get('arguments', {})
        logger.info(
            '[onboarding_profile] step=1 tool_call received session=%s raw_arguments_type=%s raw_arguments=%s',
            kwargs.get('session_id'), type(arguments).__name__, arguments
        )
        if isinstance(arguments, str):
            try:
                arguments = json.loads(arguments)
            except json.JSONDecodeError:
                logger.error('[onboarding_profile] step=1 arguments not valid JSON — repairing raw=%r', arguments)
                arguments = repair_json(arguments, return_objects=True)

        profile_id = kwargs.get('profile_id')
        logger.info(
            '[onboarding_profile] step=2 parsed arguments=%s profile_id=%s access_token_present=%s channel_name=%s',
            arguments, profile_id, bool(kwargs.get('access_token')), kwargs.get('channel_name')
        )
        if not profile_id:
            logger.error('[onboarding_profile] step=2 no profile_id in kwargs — skipping save and Elevate update')
        if profile_id:
            self._save_submitted_user_context(
                profile_id, arguments,
                access_token=kwargs.get('access_token'),
                channel_name=kwargs.get('channel_name'),
            )

        llm_extra_content = kwargs.get('llm_extra_content') or {}
        llm_extra_content['profile'] = arguments
        llm_extra_content['profile_extracted'] = True
        kwargs['llm_extra_content'] = llm_extra_content

        return self._handle_regular_response(
            response='',
            chat_session=chat_session,
            chunks=chunks,
            current_step=chat_session.current_step,
            **kwargs
        )

    def _save_submitted_user_context(self, profile_id, arguments, access_token=None, channel_name=None):
        """Mark onboarding complete locally; push submitted context to Elevate (source of truth for profile data).
        Also prioritize these freshly-submitted values into the live session's in-memory ums_profile immediately —
        this happens rarely (once per onboarding), so there's no need to wait for a reconnect/re-fetch from Elevate."""
        from chatbot.models.profile_models import Profile
        try:
            if not isinstance(arguments, dict):
                logger.error('[onboarding_profile] step=3 arguments is %s, not dict — value=%r',
                             type(arguments).__name__, arguments)
                arguments = {}

            cleaned_arguments = {}
            for field in ('name', 'role', 'school_name', 'district', 'state'):
                value = arguments.get(field)
                if value is None:
                    continue
                value = str(value)
                cleaned = value
                if ELEVATE_PROFILE_VALUE_REGEX is not None:
                    cleaned = ''.join(c for c in value if ELEVATE_PROFILE_VALUE_REGEX.match(c))
                    cleaned = ' '.join(cleaned.split())
                if cleaned != value:
                    logger.info('[onboarding_profile] step=3 cleaned field=%s %r -> %r', field, value, cleaned)
                if cleaned:
                    cleaned_arguments[field] = cleaned
                else:
                    logger.error('[onboarding_profile] step=3 dropping field=%s — no valid characters in %r', field, value)
            arguments = cleaned_arguments

            profile = Profile.objects.filter(id=profile_id).first()
            if not profile:
                logger.error('[onboarding_profile] step=3 profile not found for id=%s', profile_id)
                return

            if channel_name:
                field_map = {
                    'name': 'name',
                    'role': 'designation',
                    'school_name': 'org_associated',
                    'district': 'district',
                    'state': 'state',
                }
                ums_profile_updates = {
                    ums_field: arguments[field]
                    for field, ums_field in field_map.items()
                    if arguments.get(field) is not None
                }
                if ums_profile_updates:
                    async_to_sync(channel_layer.send)(channel_name, {
                        "type": "profile_update",
                        "ums_profile_updates": ums_profile_updates,
                    })
                    logger.info('[onboarding_profile] step=3 pushed live ums_profile update=%s', ums_profile_updates)

            if not access_token:
                logger.error('[onboarding_profile] step=4 no access_token — Elevate update skipped for profile id=%s',profile_id)
                return

            if arguments:
                logger.info('[onboarding_profile] step=4 calling update_elevate_profile profile_id=%s', profile_id)
                from chatbot.utils.elevate.profile_utils import update_elevate_profile
                result = update_elevate_profile(
                    access_token=access_token,
                    name=arguments.get('name'),
                    role=arguments.get('role'),
                    school_name=arguments.get('school_name'),
                    district=arguments.get('district'),
                    state=arguments.get('state'),
                )
                if isinstance(result, dict) and result.get('error'):
                    logger.error('[onboarding_profile] step=5 Elevate update FAILED profile_id=%s result=%s',
                                 profile_id, result)
                    return
                logger.info('[onboarding_profile] step=5 Elevate update done profile_id=%s result=%s',
                            profile_id, result)
            else:
                logger.info('[onboarding_profile] step=4 no valid fields to send — Elevate update skipped')

            other_params = profile.other_params or {}
            other_params['is_onboarding_completed'] = True
            profile.other_params = other_params
            profile.save(update_fields=['other_params'])
            logger.info('[onboarding_profile] step=6 marked is_onboarding_completed=True locally for profile id=%s', profile_id)

        except Exception as e:
            logger.error('[onboarding_profile] failed to save profile context: %s', e, exc_info=True)

    def _translate_download_arguments(self, arguments: dict, language: str, company_bot) -> dict:
        if language == 'en':
            return arguments

        voice_provider = Voice.objects.filter(
            company_bot=company_bot, type=VoiceType.TextToText, language=language
        ).first()
        if not voice_provider:
            logger.info('[_translate_download_arguments] no TextToText voice provider for language=%s — skipping translation', language)
            return arguments

        def _translate(text, context=''):
            try:
                resp = text_translate_provider(
                    voice_provider=voice_provider, message_body=text,
                    target_language=language, source_language='en'
                )
                if resp.get('status') == 200:
                    return resp.get('content') or text
                logger.error(
                    '[_translate_download_arguments] translation failed%s status=%s — falling back to original',
                    f' ({context})' if context else '', resp.get('status')
                )
            except Exception as e:
                logger.error(
                    '[_translate_download_arguments] translation exception%s: %s — falling back to original',
                    f' ({context})' if context else '', e, exc_info=True
                )
            return text

        SKIP_KEYS = {'filename'}
        translated = {}

        for key, value in arguments.items():
            if key in SKIP_KEYS:
                translated[key] = value
            elif isinstance(value, str):
                translated[key] = _translate(value, context=key)
            elif isinstance(value, list):
                translated_list = []
                for i, item in enumerate(value):
                    if isinstance(item, str):
                        translated_list.append(_translate(item, context=f'{key}[{i}]'))
                    elif isinstance(item, dict):
                        translated_item = {}
                        for k, v in item.items():
                            if isinstance(v, str):
                                translated_item[k] = _translate(v, context=f'{key}[{i}].{k}')
                            else:
                                translated_item[k] = v
                        translated_list.append(translated_item)
                    else:
                        translated_list.append(item)
                translated[key] = translated_list
            elif isinstance(value, (int, float)):
                translated[key] = value
            else:
                translated[key] = value

        return translated

    def _save_mip_if_complete(self, *, arguments, chat_session, company_bot, profile_id, flow_name,
                              session_id, language):
        """
        Save the MIP for a complete plan download (BE-03a) and work out the start-date question.
        Called before the plan's files are rendered, so the MIP never depends on them; the
        caller adds the rendered files with creation.save_mip_files.

        Returns None when no MIP was created or found (knowledge download, partial plan, or a
        chat the profile doesn't own), else a MipFollowup(mip, question=(message, chips) or None,
        extra={...}, created). In a chat already at its MIP limit, the download is that chat's MIP
        downloaded again (creation.redownload_mip): created=False and no question, so its new
        files go on the same MIP and the start-date question is not asked again.
        """
        from chatbot.models.company_models import Flow
        from chatbot.services.mip.creation import (
            MipFollowup, build_mip_content, create_mip_from_download, get_start_date_question, is_mip_download,
            redownload_mip,
        )
        from chatbot.services.mip.indicator import mip_indicator_extra, mip_tag

        if not is_mip_download(arguments):
            return None
        content, reason = build_mip_content(arguments)
        if content is None:
            logger.info('[mip] plan not complete (%s); MIP not saved', reason)
            return None

        mip = create_mip_from_download(
            chat_session=chat_session, profile_id=profile_id, company_bot=company_bot,
            content=content, language=language,
        )
        if mip is None:
            mip = redownload_mip(chat_session=chat_session, profile_id=profile_id, company_bot=company_bot)
            if mip is None:
                return None
            logger.info('[mip] plan of MIP %s downloaded again; its new files are saved on it', mip.pk)
            return MipFollowup(
                mip=mip,
                question=None,
                extra={MIP_IDS_KEY: [mip.pk], **mip_indicator_extra(session_id, mip_tag(mip.status))},
                created=False,
            )

        flow = Flow.objects.filter(flow_route=flow_name).first() if flow_name else None
        question = get_start_date_question(flow, mip.title)
        if question is None:
            logger.error('[mip] no active ASK_START_DATE rule for flow %r; MIP %s created without the '
                         'start-date question (run the sync_saathi_bot script)', flow_name, mip.pk)
        return MipFollowup(
            mip=mip,
            question=question,
            extra={
                MIP_IDS_KEY: [mip.pk],
                **mip_indicator_extra(session_id, mip_tag(mip.status)),
            },
        )

    def _send_mip_start_date_question(self, mip_followup, *, chat_session, company_bot, session_id,
                                      channel_name, language, profile_id):
        """
        Save, then send, the start-date question as its own bot message, after the download message.

        Nothing asks the start-date question again later, so it is saved before the live send: the chat
        shows saved messages when it is opened, so a failed send still leaves the question, its MIP and
        its indicator in the chat. Translating, saving and sending each fail on their own, without
        stopping the next step.
        """
        from chatbot.services.mip.check_in_messages import check_in_extra_content

        message, chips = mip_followup.question
        mip_pk = mip_followup.mip.pk
        # Saved as an ASK_START_DATE check-in, so the later asks see it (check_in_messages.previous_check_ins).
        extra_content = {**check_in_extra_content(mip_followup.mip, MIP_RULE_ASK_START_DATE, chips),
                         **mip_followup.extra}

        translated_message = None
        try:
            translated_message, extra_content = translate_bot_message(message, language, company_bot, extra_content)
        except Exception:
            logger.exception('[mip] translating the start-date question for MIP %s failed; '
                             'saving and sending it in English', mip_pk)

        try:
            save_in_company_db(
                session_id=session_id,
                profile_id=profile_id,
                initiated_by=INITIATED_BY_AI,
                message=message,
                chunks=None,
                status=ChatStatus.IN_PROGRESS,
                translated_message=translated_message,
                stage=None,
                other_params={EXTRA_CONTENT_KEY: extra_content},
            )
        except Exception:
            logger.exception('[mip] saving the start-date question for MIP %s failed', mip_pk)

        try:
            send_bot_message(channel_name, translated_message or message, FINISH_REASON_STOP,
                             chat_session.current_step, extra_content)
        except Exception:
            logger.exception('[mip] sending the start-date question for MIP %s failed; '
                             'the chat shows the saved question when it is opened again', mip_pk)

    def _handle_freeflow_function_call(self, response, chat_session, chunks, **kwargs):
        """Handle function calls for FREE_FLOW bots (like download_file)"""
        
        # Extract required parameters from kwargs
        company_bot = kwargs['company_bot']
        session_id = kwargs['session_id']
        channel_name = kwargs['channel_name']
        language = kwargs['language']
        profile_id = kwargs['profile_id']
        
        logger.info(f"Processing FREE_FLOW function call for session {session_id}")
        print(f"DEBUG: _handle_freeflow_function_call called with response: {response}")
        
        function_call_data = response.get('function_call', {})
        function_name = function_call_data.get('name')
        arguments_str = function_call_data.get('arguments', '{}')
        
        # Parse arguments if it's a string
        if isinstance(arguments_str, str):
            try:
                arguments = json.loads(arguments_str)
            except:
                import json_repair
                arguments = json_repair.repair_json(arguments_str, return_objects=True)
        else:
            arguments = arguments_str
        
        logger.info(f"Function: {function_name}, Arguments: {arguments}")
        print(f"DEBUG: Function: {function_name}, Arguments: {arguments}")
        
        # Handle download_file function
        if function_name == 'download_file':
            from chatbot.models.chat_models import ChatSession as _ChatSession
            from chatbot.services.mip.creation import save_mip_files
            from chatbot.utils.media_preview.media_creation import render_template_to_pdf, render_docx_from_template
            # create_docx_from_args (hardcoded python-docx generation, no admin template) is kept
            # in media_creation.py for reference but intentionally no longer used here - DOCX now
            # always renders through a MediaTemplate(type=DOCX), no fallback to the old logic.
            # from chatbot.utils.media_preview.media_creation import create_docx_from_args

            filename = arguments.get('filename', 'download')

            # flow_name stored as session_type during WebSocket authenticate
            _session = _ChatSession.objects.filter(session=session_id).first()
            flow_name = _session.session_type if _session else None

            # Use finalized_sources accumulated by respond_to_user across the session
            finalized_sources = (chat_session.other_params or {}).get('finalized_sources') or []

            logger.info(f'[download_file] flow_name={flow_name!r} filename={filename!r} sources={len(finalized_sources)}')

            # Keep the LLM's English arguments: the MIP record is saved from these
            # (the translated copy below only renders the user's PDF/DOCX).
            original_arguments = dict(arguments) if isinstance(arguments, dict) else {}

            # Save the MIP now, when the user clicked Download, before the files are translated and
            # rendered: the MIP must not depend on its files (Gotenberg down, upload failed). The
            # rendered files are added to it below. A failure here must never stop the user getting
            # their files.
            mip_followup = None
            try:
                mip_followup = self._save_mip_if_complete(
                    arguments=original_arguments, chat_session=chat_session, company_bot=company_bot,
                    profile_id=profile_id, flow_name=flow_name, session_id=session_id, language=language,
                )
            except Exception:
                logger.exception('[download_file] saving the MIP failed; sending the download as usual')

            # Translate LLM-generated content fields to the user's language
            arguments = self._translate_download_arguments(arguments, language, company_bot)

            filename_base = os.path.splitext(filename)[0]
            translated_filename = filename_base
            if language != 'en':
                try:
                    filename_voice_provider = Voice.objects.filter(
                        company_bot=company_bot, type=VoiceType.TextToText, language=language
                    ).first()
                    if filename_voice_provider:
                        filename_translation_response = text_translate_provider(
                            voice_provider=filename_voice_provider, message_body=filename_base,
                            target_language=language, source_language='en'
                        )
                        if filename_translation_response.get('status') == 200:
                            translated_filename = filename_translation_response.get('content') or filename_base
                        else:
                            logger.error('[download_file] filename translation failed status=%s — using original', filename_translation_response.get('status'))
                except Exception as e:
                    logger.error('[download_file] filename translation exception: %s — using original', e)

            pdf_result = render_template_to_pdf(
                flow_name=flow_name,
                arguments=arguments,
                company_bot_id=company_bot.id,
                session_id=session_id,
                sources=finalized_sources,
                language=language,
                display_filename=translated_filename,
            )
            docx_result = render_docx_from_template(
                flow_name=flow_name,
                arguments=arguments,
                company_bot_id=company_bot.id,
                session_id=session_id,
                sources=finalized_sources,
                language=language,
                display_filename=translated_filename,
            )

            pdf_url = pdf_result.get('media_url') if pdf_result.get('success') else None
            docx_url = docx_result.get('media_url') if docx_result.get('success') else None

            if not pdf_url:
                logger.error(f'[download_file] PDF failed: {pdf_result.get("error")}')
            if not docx_url:
                logger.error(f'[download_file] DOCX failed: {docx_result.get("error")}')

            if not pdf_url and not docx_url:
                logger.error('[download_file] Both failed — retrying once')
                pdf_result = render_template_to_pdf(
                    flow_name=flow_name, arguments=arguments,
                    company_bot_id=company_bot.id, session_id=session_id, sources=finalized_sources,
                    language=language, display_filename=translated_filename,
                )
                docx_result = render_docx_from_template(
                    flow_name=flow_name, arguments=arguments,
                    company_bot_id=company_bot.id, session_id=session_id, sources=finalized_sources,
                    language=language, display_filename=translated_filename,
                )
                pdf_url = pdf_result.get('media_url') if pdf_result.get('success') else None
                docx_url = docx_result.get('media_url') if docx_result.get('success') else None
                logger.info(f'[download_file] retry result — pdf_url={pdf_url} docx_url={docx_url}')

            logger.info(f'[download_file] pdf_url={pdf_url} docx_url={docx_url}')

            # Add the rendered files to the MIP. A file that failed stays missing on a new MIP, and
            # keeps its earlier link on a MIP downloaded again. The user is not told which file is
            # missing (see the message below); a later download adds it.
            if mip_followup:
                try:
                    save_mip_files(
                        mip_id=mip_followup.mip.pk, pdf_url=pdf_url, docx_url=docx_url,
                        reason=(MIP_HISTORY_REASON_FILES_SAVED if mip_followup.created
                                else MIP_HISTORY_REASON_PLAN_FILES),
                    )
                except Exception:
                    logger.exception('[download_file] saving the files of MIP %s failed', mip_followup.mip.pk)
                if not (pdf_url and docx_url):
                    logger.warning('[download_file] MIP %s is saved without all its files (pdf=%s, docx=%s); '
                                   'a later download adds them', mip_followup.mip.pk, bool(pdf_url), bool(docx_url))

            _raw_filename = pdf_result.get('file_name') or docx_result.get('file_name')
            display_filename = translated_filename if _raw_filename else None

            download = {}
            if pdf_url:
                download['pdf_url'] = pdf_url
            if docx_url:
                download['docx_url'] = docx_url
            if display_filename:
                download['file_name'] = display_filename

            if mip_followup:
                # A MIP download (new MIP or the chat's MIP downloaded again) gets the fixed confirmation
                # with whatever files rendered, without saying which one failed; with no file at all, a
                # "try again later" message. Either way the MIP is saved, and a new MIP's start-date
                # question follows as its own message.
                bot_message = MIP_READY_MESSAGE if (pdf_url or docx_url) else MSG_MIP_DOWNLOAD_UNAVAILABLE
                # The MIP and the chat's MIP tag go on the message too, so they don't depend on the
                # files or on the start-date question being delivered.
                extra_content_to_send = {'download': download} if download else {}
                extra_content_to_send.update(mip_followup.extra)
            elif not download:
                bot_message, _ = self.get_error_message(company_bot, language)
                extra_content_to_send = {}
            else:
                bot_message = arguments.get('bot_message', f"Your file '{filename}' is ready to download.")
                extra_content_to_send = {'download': download}

            preamble_already_sent = (kwargs.get('llm_extra_content') or {}).get('_text_streamed_to_ws', False)
            if preamble_already_sent:
                # Text was already streamed token-by-token; send URLs as stop chunk without repeating text
                self._send_chunk(channel_name, '', finish_reason='stop',
                                 extra_content=extra_content_to_send if extra_content_to_send else None)
                translated_message = bot_message
            else:
                translated_message = translate_and_send_message(
                    accumulated_message=bot_message,
                    current_channel_name=channel_name,
                    current_step_number=chat_session.current_step,
                    finish_reason='stop',
                    route=language,
                    company_bot=company_bot,
                    extra_content=extra_content_to_send if extra_content_to_send else None,
                )

            save_in_company_db(
                session_id=session_id,
                profile_id=profile_id,
                initiated_by='AI',
                message=bot_message,
                chunks=chunks,
                status=ChatStatus.IN_PROGRESS,
                translated_message=translated_message,
                stage=None,
                other_params={'extra_content': extra_content_to_send} if extra_content_to_send else None,
                bot_history_id=kwargs.get('bot_history_id'),
            )

            if mip_followup and mip_followup.question:
                self._send_mip_start_date_question(
                    mip_followup, chat_session=chat_session, company_bot=company_bot, session_id=session_id,
                    channel_name=channel_name, language=language, profile_id=profile_id,
                )

            return bot_message
        else:
            logger.error('[_handle_freeflow_function_call] unknown function: %s', function_name)
            err_msg, _ = self.get_error_message(company_bot, language)
            return err_msg
