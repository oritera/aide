# HITL Bridge (Human-In-The-Loop) via Connector Manager

This page documents how the **HITL (Human-In-The-Loop) bridge** works when enabled through the **full Connector Manager** runtime (Issue #120). The HITL bridge is the mechanism that pauses an autonomous run at well-defined “approval points”, asks a human for a decision, and then resumes execution according to that decision.

> Scope: This is about **connector → connector manager → HITL bridge → runtime** flow (not ad-hoc prompting in a single script).

---

## Overview

In an Intent-Claw style runtime, connectors can produce *proposed actions* (e.g., “send email”, “deploy change”, “run tool”, “write file”, “submit ticket”). When HITL is enabled, those proposals are routed to a **HumanInputBridge** that obtains an explicit human decision before the proposal is executed.

At a high level:

- **Connector** produces a proposal (action + context).
- **Connector Manager** mediates lifecycle, routing, and policy.
- **HumanInputBridge** presents the proposal to a human (UI/CLI/webhook/etc.) and blocks awaiting a response.
- The runtime continues with one of three outcomes: **approve**, **reject**, or **modify**.

## HumanInputBridge

`HumanInputBridge` is the boundary object between the automated runtime and whatever human channel you use (terminal prompt, web UI, Slack bot, ticketing system, etc.).

### Role and responsibilities

- **Normalize** proposals into a canonical “approval request” format.
- **Send** the approval request to a human-facing channel.
- **Wait** for a decision (with timeouts and cancellation support).
- **Return** a structured outcome back to the Connector Manager so it can continue deterministically.
- **Prevent deadlocks** by ensuring there is always a way to surface prompts and a way to unblock.

### Typical interface (conceptual)

Exact method names may vary by implementation, but a bridge generally exposes:

- `request_approval(request) -> ApprovalOutcome`
  - Inputs: proposed action, rationale, risk metadata, and any artifacts needed for a human decision.
  - Output: one of the three outcomes described below.

- `close()` / `shutdown()`
  - Ensures pending waits are released during teardown.

### Integration with Connector Manager

When running under the **full Connector Manager**, connectors do not call the human channel directly.

Instead:

1. The connector returns (or emits) a **proposed operation**.
2. The Connector Manager checks policy (e.g., “HITL required for write operations”).
3. If HITL is required, the Connector Manager calls `HumanInputBridge.request_approval(...)`.
4. The Connector Manager then:
   - executes the original action (approve),
   - skips/marks failed (reject), or
   - executes a revised action (modify).

This keeps HITL behavior consistent across connectors and ensures auditing, retries, and timeouts are centrally managed.

---

## Approval outcomes

The HITL bridge must return a decision in a **structured** form. The runtime recognizes three outcomes:

### 1) Approve

**Meaning:** The human accepts the proposed action as-is.

**Runtime behavior:**

- Connector Manager records the approval (for audit).
- The proposed action is executed exactly as proposed.
- Execution resumes normally.

### 2) Reject

**Meaning:** The human denies the proposed action.

**Runtime behavior (typical):**

- Connector Manager records the rejection.
- The action is not executed.
- The runtime either:
  - continues with a safe fallback path, or
  - raises a controlled error to the workflow (depending on policy).

### 3) Modify

**Meaning:** The human wants the action to proceed, but with changes.

**Runtime behavior:**

- Connector Manager records the modification request.
- The bridge returns a *replacement* action or patched parameters.
- The Connector Manager validates the modified action against policy and schemas.
- The modified action is executed.

**Important:** “Modify” should be treated as a **new proposal** produced by a human. It should still be validated and logged, and may still be subject to additional guardrails.

---

## Deadlock prevention

A HITL system can deadlock when the runtime is waiting for a human response but the human channel cannot be reached or the runtime cannot deliver the request.

`HumanInputBridge` (together with the Connector Manager) should include explicit deadlock prevention mechanisms:

1. **Single-flight / correlation IDs**
   - Each approval request has a unique ID.
   - Responses must reference that ID.
   - Prevents “lost approvals” and avoids unblocking the wrong wait.

2. **Timeouts + default policy**
   - Requests have an explicit timeout.
   - On timeout, the Connector Manager applies a policy-defined default (commonly “reject”).

3. **Cancellation / shutdown unblocking**
   - If the run is cancelled or the process is shutting down, pending approval waits must be released.
   - The bridge should return a deterministic outcome (e.g., reject/cancelled).

4. **Out-of-band delivery guarantees**
   - The bridge should fail fast if it cannot deliver the approval request.
   - A “delivery failure” must not leave the runtime waiting forever.

5. **Re-entrancy guard**
   - If the human channel itself relies on connectors (e.g., sending a Slack message via a connector), ensure those connector calls do **not** recursively require HITL again.
   - Common approach: mark internal HITL transport operations as “system” operations exempt from HITL.

---

## Connector → HITL runtime flow

Below is the end-to-end sequence when using the **full Connector Manager**.

```mermaid
sequenceDiagram
    autonumber
    participant C as Connector
    participant CM as Connector Manager
    participant HB as HumanInputBridge
    participant H as Human
    participant RT as Runtime/Executor

    C->>CM: propose(action, context)
    CM->>CM: evaluate policy (HITL required?)

    alt HITL not required
        CM->>RT: execute(action)
        RT-->>CM: result
        CM-->>C: result
    else HITL required
        CM->>HB: request_approval(request)
        HB->>H: present approval prompt
        H-->>HB: decision (approve/reject/modify)
        HB-->>CM: ApprovalOutcome

        alt approve
            CM->>RT: execute(original action)
            RT-->>CM: result
        else reject
            CM->>CM: record rejection
            CM-->>C: rejected (or controlled error)
        else modify
            CM->>CM: validate modified action
            CM->>RT: execute(modified action)
            RT-->>CM: result
        end

        CM-->>C: final status/result
    end
```

---

## Implementation notes (recommended)

- **Log everything:** request payload (redacted as needed), decision, timestamps, and executor result.
- **Be explicit about schemas:** approval requests and modified actions should be schema-validated.
- **Keep the bridge dumb:** business policy belongs in the Connector Manager; the bridge focuses on human I/O and determinism.

---

## Related

- Issue #120: HITL bridge docs via full connector manager
