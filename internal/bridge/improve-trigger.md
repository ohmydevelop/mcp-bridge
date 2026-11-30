---
name: improve-trigger
description: Use recorded trigger executions to propose a better Python handler and check its independent replay decision.
---

Receive a bridge.builtin trigger.run.completed notification at the maintenance webhook. Read its trigger_id and run_id with get_trigger. Inspect the pinned handler with bridge_get_tool. Use the recorded inputs, calls, result and metric to identify a concrete improvement. If there is no evidence for a change, leave the handler in place.

Keep the run(args, ctx) contract, notify/skip decision, required business fields and declared dependencies. Save a candidate with bridge_save_tool using the current definition revision. The trigger stays pinned while the Bridge checks recorded and independent inputs. Inspect get_trigger for the review decision and the new pinned revision. Leave the trigger's holdout, scoring policy and revision selection to its owner and the verifier.

In manual review mode a passing candidate has decision pending_approval. Report the review_id, compared revisions, passed samples and cost to the owner. The owner uses review_trigger_candidate to approve or reject the review. A validation worker labels proposed inputs with its independent business adapter and submits them to review_trigger_suite. The candidate author supplies only the input.
