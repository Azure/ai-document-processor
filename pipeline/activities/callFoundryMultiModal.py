import azure.durable_functions as df

from pipelineUtils.prompts import load_prompts
from pipelineUtils.blob_functions import get_blob_content, write_to_blob
from pipelineUtils.azure_openai import run_prompt
import base64
import json
import fitz # PyMuPDF
import logging

from pipelineUtils.prompts import load_prompts
from pipelineUtils.blob_functions import get_blob_content, write_to_blob
from pipelineUtils.azure_openai import run_prompt

name = "callAoaiMultiModal"
bp = df.Blueprint()
IMAGE_TYPES = {'pdf', 'png', 'jpg', 'jpeg', 'tiff', 'bmp'}

def convert_to_base64_images(blob_input: dict):
    """Convert PDF pages or PNG image to base64-encoded images."""
    blob_name = blob_input.get("name")
    container = blob_input.get('container')
    blob_name = blob_name.removeprefix(container + '/')
    blob_content = get_blob_content(
        container_name=container,
        blob_path=blob_name,
        etag=blob_input.get('source_etag')
    )

    if blob_name.lower().endswith('.pdf'):
        # Process PDF: Convert each page to base64-encoded image
        try:

            base64_images = []
            with fitz.open(stream=blob_content, filetype='pdf') as doc:
                for page in doc:
                    # Render page to a pixmap (image)
                    pix = page.get_pixmap()
                    # Convert pixmap to PNG bytes
                    img_bytes = pix.tobytes("png")
                    # Encode to base64
                    b64 = base64.b64encode(img_bytes).decode("utf-8")
                    base64_images.append(b64)

        except Exception as e:
            logging.error(f"[Silver] PDF trimming or encoding failed: {e}")
            raise

    elif blob_name.lower().endswith('.png'):
        
        # Process PNG: Directly encode the image to base64
        try:
            b64 = base64.b64encode(blob_content).decode("utf-8")
            base64_images = [b64]

        except Exception as e:
            logging.error(f"[Silver] PNG encoding failed: {e}")
            raise
    elif blob_name.lower().rsplit('.', 1)[-1] in IMAGE_TYPES:
        with fitz.open(stream=blob_content, filetype=blob_name.rsplit('.', 1)[-1]) as doc:
            base64_images = [base64.b64encode(page.get_pixmap().tobytes("png")).decode("utf-8") for page in doc]
    else:
        raise ValueError(f"Unsupported multimodal file type: {blob_name.rsplit('.', 1)[-1]}")
    return base64_images

@bp.function_name(name)
@bp.activity_trigger(input_name="blob_input")
def run(blob_input: dict):
    # Parse args
    blob_name = blob_input.get("name")
    container = blob_input.get('container')
    instance_id = blob_input.get('instance_id', '')

    base64_images = convert_to_base64_images(blob_input)

    prompt_json = load_prompts(blob_input.get('prompt_file'), fallback=bool(blob_input.get('prompt_file')))

    system_prompt = prompt_json['system_prompt']

    full_user_prompt = (
        f"{prompt_json['user_prompt']}\n\n"
    )
    response_content = run_prompt(instance_id, system_prompt, full_user_prompt, base64_images=base64_images, response_schema=prompt_json.get('response_schema'))

    if response_content.startswith('```json') and response_content.endswith('```'):
        response_content = response_content.strip('`')
        response_content = response_content.replace('json', '', 1).strip()
    return response_content