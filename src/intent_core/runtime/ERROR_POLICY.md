# Error Handling Policy

## Three-Layer Exception Hierarchy
- **ErrorException**: Recoverable system errors (tool_execution, context_management, ai_invocation, resource_limit)
- **RaiseException**: Controlled exits (path_exhausted, early_exit, strategy_adjustment)
- **PanicException**: Unrecoverable failures (apg_definition_error, runtime_internal_error, security_violation, critical_resource_failure)

## Handling Rules by Context

| Context | Pattern | Action |
|---------|---------|--------|
| Node execution | except Exception | Convert → ErrorException.from_exception() |
| Tool execution | except Exception | Convert → ErrorException(TOOL_EXECUTION) + log.warning |
| AI invocation | except Exception | Convert → ErrorException(AI_INVOCATION) + propagate |
| HTTP boundary | except Exception | log.error + HTTP error response (KEEP AS-IS) |
| Network/cleanup | except Exception: pass | KEEP AS-IS + add # suppress: cleanup comment |
| Data parse fallback | except Exception | log.debug + return default (add logging if missing) |
| Scheduler/cron | except Exception | log.error + continue (KEEP AS-IS) |

## Rules
1. NEVER use bare `except:` (without Exception)
2. NEVER `except Exception: pass` without a comment explaining why
3. In runtime code: always convert to ErrorException via `from_exception()`
4. At HTTP boundaries: catch and return appropriate HTTP errors
5. For cleanup/disconnect: suppress is OK but document with comment
