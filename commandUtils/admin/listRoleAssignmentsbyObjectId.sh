# Git Bash on Windows rewrites arguments that start with '/', such as /subscriptions/...
# resource IDs. This variable turns that off and has no effect elsewhere.
export MSYS_NO_PATHCONV=1
az role assignment list \
  --assignee ${principal_id} \
  --scope ${resource_id} \
  --query "[].{Role:roleDefinitionName, Scope:scope}" \
  -o table
