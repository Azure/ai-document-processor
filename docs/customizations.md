# Customizations

Set these options in the azd environment and run `azd provision`, or change them
on an existing app with `scripts/configurePipeline.py`. See
[pipeline options](pipelineConfiguration.md) for all settings.

## Multimodal model input

```sh
azd env set AOAI_MULTI_MODAL true
azd provision
```

PDF pages and supported images are converted to PNG and sent directly to the
model instead of first extracting text with Document Intelligence. Audio still
uses Speech.

## Azure AI Vision

`AI_VISION_ENABLED` is not supported. Leave it `false`. When it is `true`,
documents not handled by multimodal mode end with an unsupported-configuration
status. Use Document Intelligence (the default) or multimodal mode.

## Prompts and review rules

See [prompt configuration](promptConfiguration.md). To change the extraction
steps themselves, edit `pipeline/function_app.py` and `pipeline/activities/`; see
the [README](../README.md#update-the-pipeline-for-a-customers-specific-use-case).
