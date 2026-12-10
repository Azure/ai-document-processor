from openai import AzureOpenAI
import logging
from pipelineUtils.content_logging import content_logging_enabled
from azure.identity import get_bearer_token_provider
from pipelineUtils.db import save_chat_message
from configuration import Configuration

config = Configuration()

OPENAI_API_BASE = config.get_value("OPENAI_API_BASE")
OPENAI_MODEL = config.get_value("OPENAI_MODEL")
OPENAI_API_VERSION = config.get_value("OPENAI_API_VERSION")


def _save_chat_history(pipeline_id, role, content, usage=None):
    try:
        save_chat_message(pipeline_id, role, content, usage)
    except Exception:
        # Conversation history is diagnostic, not the review system of record.
        logging.warning("Chat history write failed for case %s (role %s)", pipeline_id, role)


def run_prompt(pipeline_id, system_prompt, user_prompt, base64_images=None, response_schema=None):
    token_provider = get_bearer_token_provider(  
        config.credential,  
        "https://cognitiveservices.azure.com/.default"  
    )  

    
    openai_client = AzureOpenAI(
        azure_ad_token_provider=token_provider,
        api_version = OPENAI_API_VERSION,
        azure_endpoint =OPENAI_API_BASE,
        timeout=120
    )

    if content_logging_enabled():
        logging.info(f"User Prompt: {user_prompt}")
    if content_logging_enabled():
        logging.info(f"System Prompt: {system_prompt}")

    _save_chat_history(pipeline_id, "system", system_prompt)
    _save_chat_history(pipeline_id, "user", user_prompt)

    content = user_prompt
    if base64_images:
        content = [{"type": "text", "text": user_prompt}] + [
            {"type": "image_url", "image_url": {"url": "data:image/png;base64," + image}}
            for image in base64_images]

    options = {}
    if response_schema:
        options['response_format'] = {'type': 'json_schema', 'json_schema': {
            'name': 'extracted_document', 'strict': True, 'schema': response_schema}}

    try:
        response = openai_client.chat.completions.create(
            model=OPENAI_MODEL,
            messages=[{ "role": "system", "content": system_prompt},
                {"role":"user","content":content}], **options)
        assistant_msg = response.choices[0].message.content
        if assistant_msg is None:
            raise ValueError("The model returned no text output")
        usage = {
            "prompt_tokens":   response.usage.prompt_tokens,
            "completion_tokens": response.usage.completion_tokens,
            "total_tokens":    response.usage.total_tokens,
            "model":           response.model
        }

        # 2) log the assistant’s response + usage
        _save_chat_history(pipeline_id, "assistant", assistant_msg, usage)
        return assistant_msg
    
    except Exception as e:
        logging.error(f"Error calling OpenAI API: {e}")
        raise  # Re-raise to allow Durable Functions to retry


