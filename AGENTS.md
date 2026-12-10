# RenormTerm Agent Instructions

## Testing and Validation Discipline

### Test planning

Before implementation, report a concise test plan to the user:

- Relevant baseline checks.
- Focused tests to run during development.
- Regression tests to run after implementation.
- Final acceptance suites and target platforms.
- Tests that will not be rerun, with justification when relevant.

Update the plan explicitly if the implementation scope or validation requirements change.

### Test execution

- Prefer the smallest relevant test or reproduction during debugging.
- Do not use full acceptance suites as iterative debugging tools.
- Prefer bounded parallel execution of independent tests when their environments and resources are isolated.
- Preserve individual exit codes, logs, timeouts, and cleanup guarantees when running tests in parallel.
- Run performance benchmarks sequentially to avoid resource contention.
- Preserve meaningful assertions. Never weaken, skip, or mask failures merely to obtain a passing result.
- Distinguish product defects, historical defects, test-harness defects, and environmental failures.
- Fix confirmed defects relevant to the task, including historical ones. Do not silently expand the task into a general audit.

### Test resource lifecycle

- Reuse persistent toolchains, installed compilation targets, and dependency caches. Isolate test environments and build outputs without unnecessarily duplicating reusable dependencies.
- Register cleanup handlers before starting test-owned processes or allocating temporary resources.
- Use bounded timeouts for potentially hanging tests and subprocesses, and ensure timeout handling triggers cleanup.
- Reliably clean up test-owned processes, tmux/Zellij sessions, sockets, and disposable test directories on success, failure, timeout, and interruption.
- Scope cleanup to resources owned by the current test run. Protect real user workspaces, persistent resources, and concurrent tests.
- Preserve useful failure diagnostics when necessary and report their locations.
- Verify cleanup behavior, including failure and timeout paths, when modifying test infrastructure.
- Do not automatically purge historical test resources whose ownership or active status is uncertain.

### Full acceptance limits

- Run full acceptance only after implementation and focused regression testing are complete.
- Default to one full acceptance run per required platform.
- If it fails, identify the failure and validate the fix with a focused reproduction before rerunning the full suite.
- A second full run requires an explicit, user-visible justification.
- A third or subsequent full run on the same platform requires explicit user approval.
- Do not invalidate previous passing results merely because comments, documentation, diagnostic output, metadata, or unrelated code changed.
- Select revalidation based on the actual impact of subsequent changes, not simply whether files changed.

### Progress reporting

Before starting a long-running test, report:

- Test command and purpose.
- Whether it is a focused test or full acceptance run.
- Current run number, if repeated.
- Why another run is necessary.

During prolonged validation, periodically report completed checks, current activity, confirmed failures, and remaining work. Do not wait until the final report to disclose repeated failures or substantial delays.

### Completion and stopping

Once the agreed implementation and validation requirements are satisfied:

- Run the final relevant checks and `git diff --check`.
- Report test results, confirmed root causes, remaining limitations, and any deviations from the original test plan.
- Stop.

Do not initiate additional broad reviews, speculative investigations, redundant acceptance runs, or unrelated refactoring without user approval.

## Execution Efficiency

- Prefer parallel tool calls and bounded parallel execution for independent tasks, including repository inspection, read-only analysis, tests, and dependency probes.
- Avoid unnecessary sequential tool calls when operations can safely execute concurrently.
- Respect task dependencies, shared state, exclusive resources, and available system capacity.
- Do not introduce subagents or additional orchestration infrastructure solely to parallelize simple operations.

---

Explicit task-specific user instructions take precedence over this default workflow.
