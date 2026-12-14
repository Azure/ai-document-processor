# Prompt configuration

The pipeline reads its prompts from `prompts.yaml` in the `prompts` container of
the data storage account. The repository's starting point is
[`data/prompts.yaml`](../data/prompts.yaml): `system_prompt`, `user_prompt` and an
optional `response_schema` for structured output. The shipped prompt extracts
invoice fields.

The postprovision hook uploads `data/prompts.yaml` (and the human review rules,
`data/review.yaml`) only when the container does not already have that file, so
running `azd provision` again never overwrites your prompts. To change the prompt
on an installed pipeline, edit the file and upload it yourself:

```sh
az storage blob upload --auth-mode login --account-name "$(azd env get-value AZURE_STORAGE_ACCOUNT)" \
  --container-name prompts --name prompts.yaml --file data/prompts.yaml --overwrite
```

New documents use the new prompt. On a private installation, run the upload from
a machine in the virtual network. Update `review.yaml` the same way; waiting review
cases keep the rules they started with (see [human review](humanReview.md#rules-file)).

`PROMPT_FILE=COSMOS` is not supported; keep the prompt in the `prompts` container.
