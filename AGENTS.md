# RenormTerm Agent Instructions

## Lightweight Architecture and Simplicity

RenormTerm is a lightweight, composable development environment. Prefer simple, maintainable implementations over feature accumulation and unnecessary infrastructure.

### Architecture

- Reuse existing mechanisms before introducing new ones.
- Prefer direct implementations over speculative abstractions, generic frameworks, or unnecessary extension points.
- Maintain a single authoritative source for each configuration, provider decision, and runtime state.
- Avoid redundant state variables, caches, validation paths, and synchronization mechanisms.
- Prefer removing obsolete functionality over preserving unnecessary backward compatibility.
- Do not introduce new configuration options or modes without a concrete user requirement.

### Runtime Efficiency

- Keep startup and interactive operations responsive.
- Perform expensive work only when needed, and reuse valid results where appropriate.
- Avoid unnecessary subprocesses, background services, polling, filesystem scans, and repeated dependency probes.
- Keep UI rendering separate from expensive operations.
- Allocate resources on demand and release them when no longer needed.
- Prefer existing platform and dependency capabilities over custom infrastructure when they satisfy the requirements.

### Dependencies

- Keep mandatory dependencies to a minimum.
- Make dependencies optional when their absence does not prevent core functionality.
- Reuse compatible external software through the Shared provider.
- Keep Private dependencies pinned and reproducible.
- Never install, update, remove, or modify user-managed Shared software.
- Prefer current stable dependency baselines over maintaining unnecessary compatibility branches for older versions.

### Change Discipline

- Consider whether a proposed change can simplify or remove existing code instead of adding another mechanism.
- Fix confirmed root causes rather than relying solely on retries, timeouts, or defensive workarounds.
- Retain defensive protections where they provide meaningful reliability.
- Remove obsolete code, configuration fields, documentation, and tests when retiring a feature.
- Keep temporary migration and compatibility mechanisms explicitly scoped, and remove them once their purpose is fulfilled.
- Reject incompatible historical data formats without modifying them; do not reintroduce implicit or unsupported legacy-format migration.
- Avoid unrelated refactoring and feature expansion.

### Safety and Correctness

Simplicity must not come at the expense of correctness, security, data integrity, or recoverability.

Preserve necessary ownership verification, transactional operations, rollback, unsaved-buffer protection, process identity checks, resource isolation, and meaningful validation.

Evaluate complexity by its actual maintenance and runtime cost, not source line count alone.

## Package Management Architecture

This architecture is the primary reference for all package-management implementation, refactoring, debugging, and code review.

### Core model

- **Configuration:** Records user intent only: Feature On/Off, language component preferences, and dependency Private/Shared preferences.
- **Catalog:** The single authoritative definition of static dependency relationships.
- **Installation discovery:** Observes actual Private and Shared installations independently of feature configuration and provider preference.
- **Validation:** Establishes installation-specific integrity and behavioral compatibility evidence.
- **Resolver:** The single authoritative provider-selection mechanism.
- **Feature availability:** A derived result of configuration, Catalog requirements, dependency resolution/validation, and applied execution binding activation.
- **Transactions:** Safely apply changes, maintain execution targets, and handle rollback and recovery.

### Provider resolution

- Each tool has one configured provider: Private or Shared, derived from the static default and explicit configuration overrides.
- Only the configured provider is eligible. Shared preference uses only a compatible Shared installation; Private preference uses only a compatible Private installation. There is no automatic cross-provider fallback.
- Shared candidates retain PATH precedence so an incompatible leading Shared installation is not bypassed.
- If the configured provider has no usable installation, there is no usable resolved target; a compatible alternative provider does not satisfy resolution.
- First-install Auto planning is a provisioning decision only: it may choose a compatible Shared installation when available, otherwise provision Private when supported. It is not runtime resolution and never authorizes cross-provider fallback.
- Configured provider, validated resolved target (installation), and applied execution binding/target must remain semantically distinct.
- A compatible configured provider without an appropriate execution binding requires explicit activation through a reviewed operation. Startup never rewrites an execution binding; a binding from another provider is a mismatch.
- Private installations are managed by RenormTerm.
- Shared installations are externally managed. RenormTerm discovers and validates them but never installs, updates, removes, or modifies them.
- Unverified installations never authorize execution.

### Feature semantics

- Off → Off.
- On with all required dependencies usable and bound → Available.
- On with unsatisfied dependencies → Unavailable, with a concrete reason.
- On with necessary validation genuinely incomplete → Not checked.

Feature configuration and package management are independent.

- Turning a feature or component On or Off must not implicitly install or remove packages or change provider preferences.
- Missing dependencies for an enabled optional feature are a legitimate configuration state.
- Static dependency relationships do not change when features are toggled.
- Currently required dependencies are derived from configuration and Catalog, not from installed packages or historical target selections.
- Presets remain configuration and explicit initial provisioning conveniences; they are not ongoing package requirements or activation controls.
- Mason remains an installation backend, not an independent provider-selection system.

### Implementation and review principles

Before implementing a fix or reviewing package-management changes, evaluate whether the implementation conforms to the core model above.

Review in this order:

1. Architectural consistency.
2. Uniqueness of authoritative data and decision paths.
3. Implementation simplicity.
4. Separation of responsibilities.
5. Correctness, safety, and recovery.
6. Individual behavior and UI presentation.

Manager, CLI, Doctor, runtime feature gates, and maintenance operations must consume authoritative dependency relationships and resolution results rather than independently redefining them.

Prefer eliminating the architectural cause of recurring bugs over adding local fixes.

- Derive state rather than storing redundant state.
- Consolidate duplicated decisions and remove superseded implementations.
- Move misplaced responsibilities rather than duplicating them.
- Avoid unnecessary caches, state machines, abstraction layers, special cases, and compatibility branches.
- Do not retain obsolete implementations solely to support unreleased development versions.
- Preserve necessary validation, transaction safety, activity guards, and recovery guarantees.
- Do not sacrifice correctness or safety merely to reduce line count.
- Substantial new complexity must have a concrete justification.

Passing tests and corrected UI labels alone do not demonstrate architectural consistency.

The intended outcome is the smallest coherent implementation of the accepted model, not an accumulation of patches that happen to produce correct visible behavior.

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

- Treat installed Application artifacts as read-only; tests and debugging must not create additional files inside them.
- Run direct Python imports from an installed artifact with `python -B` or `PYTHONDONTWRITEBYTECODE=1` so generated `__pycache__` does not prevent automatic cleanup of old versions.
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

### Bundled artifacts

Whenever the bundled Zellij popup WASM is rebuilt:

- Update the current `renorm-popup.wasm` SHA-256 in `config/zellij/popup/THIRD_PARTY_NOTICES.txt`.
- Build and verify a local release artifact before reporting completion:
  - `python3 -B scripts/package_release.py build --local --output-dir <dir>`
  - `python3 -B scripts/package_release.py verify <archive>`
- Do not report completion with a stale WASM notice checksum.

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
