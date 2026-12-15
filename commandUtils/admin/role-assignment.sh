# Git Bash on Windows rewrites arguments that start with '/', such as /subscriptions/...
# resource IDs. This variable turns that off and has no effect elsewhere.
export MSYS_NO_PATHCONV=1
az cosmosdb sql role assignment create \
  --account-name ${account_name} \
  --resource-group ${resource_group_name} \
  --role-definition-id ${role_definition_id} \
  --principal-id ${principal_id} \
  --scope ${scope}