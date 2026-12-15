# Decision integrity and research pipeline implementation

0.5. Preserve typed decisions, reconcile historical labels non-destructively, validate critic output and policy identifiers. Fail closed for missing evidence.
1. Capture dated inputs and calculate valuation and scenarios centrally. Explicitly separate live, historical and replay data.
2. Bound role prompts and context, keep debate order, scope rules by role.
3. Validate decisions before review. Persist an auditable bundle for every entry point, excluding credentials.
4. Score by horizon, record price paths, and separate repeated observations in performance reports.
5. Put the decision and warnings first and print debates chronologically. Share dated economic data.
6. Measure node costs. Parallelism must isolate tool conversations, preserve joins and cancellation, and remain reversible.

## Adversarial review before graph changes

Shared messages would contaminate tool calls across concurrent analysts. Isolate each branch in a private graph and emit only its report and metrics. A join must await all selected branches, including subsets. Preserve serial default for compatibility and test both modes. Never bypass research, risk or critic. Preserve state through streaming, checkpoints and provider fallback. Reject ambiguous ratings, invalid arithmetic and untrusted path components. Check historical feeds for forward leakage. Test migration on a copy and refuse stale replacements.
