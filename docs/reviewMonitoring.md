# Review telemetry

Review events are JSON in `AppTraces.Message`, with case ID, event, status, actor,
creation time and update time. Approval events include `corrected_fields` with
names only. The Cosmos record remains the complete business history; sampled
telemetry can omit events. These queries target a workspace-based Application
Insights instance. Apply an app/time filter when a workspace serves several apps.

Current waiting cases and their age, using the latest observed status:

```kusto
AppTraces
| extend e=parse_json(Message)
| where isnotempty(tostring(e.case_id))
| summarize arg_max(TimeGenerated, *) by case_id=tostring(e.case_id)
| where tostring(e.status) == "awaiting_review"
| project case_id, age_hours=datetime_diff('hour', now(), todatetime(e.created))
```

Cases needing attention:

```kusto
AppTraces
| extend e=parse_json(Message)
| where isnotempty(tostring(e.case_id))
| summarize arg_max(TimeGenerated, *) by case_id=tostring(e.case_id)
| where tostring(e.status) == "needs_attention"
| project case_id, TimeGenerated
```

Decisions per day, deduplicated by case, actor and event time:

```kusto
AppTraces
| extend e=parse_json(Message)
| where tostring(e.event) in ("approved", "rejected")
| distinct case_id=tostring(e.case_id), actor=tostring(e.actor), event_time=todatetime(e.utc), event=tostring(e.event)
| summarize decisions=count() by bin(event_time, 1d), event
```

Time from case creation to a decision:

```kusto
AppTraces
| extend e=parse_json(Message)
| where tostring(e.event) in ("approved", "rejected")
| summarize arg_max(TimeGenerated, *) by case_id=tostring(e.case_id)
| project case_id, minutes=datetime_diff('minute', todatetime(e.utc), todatetime(e.created))
```

Expiry share among observed terminal cases:

```kusto
AppTraces
| extend e=parse_json(Message)
| where isnotempty(tostring(e.case_id))
| summarize arg_max(TimeGenerated, *) by case_id=tostring(e.case_id)
| where tostring(e.status) in ("completed", "rejected", "cancelled", "expired")
| summarize terminal=count(), expired=countif(tostring(e.status) == "expired")
| extend expiry_share=iff(terminal == 0, real(null), todouble(expired)/terminal)
```

Correction rate per field among observed approved cases:

```kusto
let decisions = AppTraces
| extend e=parse_json(Message)
| where tostring(e.event) == "approved"
| summarize arg_max(TimeGenerated, *) by case_id=tostring(e.case_id);
let total = toscalar(decisions | count);
decisions
| mv-expand field=e.corrected_fields to typeof(string)
| summarize corrected_cases=dcount(case_id) by field
| extend reviewed_cases=total, correction_rate=iff(total == 0, real(null), todouble(corrected_cases)/total)
```

Alert on any latest status of `needs_attention`, and on waiting age beyond the
team's operating target. Missing rows may mean sampling or no qualifying events;
they do not prove a healthy queue. Compare with the paged open-cases command.
For cleanup backlog, filter `parse_json(Message).event == "history_cleanup"` and
inspect `deferred_first_page` and `batch_limit_reached`.
